"""Tender mission: fly the repair tender kit to leo_return as one gated sequence. Dry run by default.

    python3 scripts/tender_mission.py                         # print every step and batch; no network, nothing sent
    python3 scripts/tender_mission.py --preflight             # also run the live preflight gate (free reads)
    python3 scripts/tender_mission.py --execute --ok          # fly it. Refuses while spacerace.HOLD is on.

Plan (issue #5, Leo 21:15Z): the beam satellite takes zerog-lifter-1; the tender (kit-38659 = tender-kit-2, bp-37900)
follows on a SECOND lifter with 1.6 t structural_parts + 0.6 t avionics, to leo_return, az 46.36, ascent gnc-37243,
site program compute_site_v2 on the lifter. Steps, each one batch, each gated on its action receipts from the free
company stream, each with a deterministic idempotency key (a rerun never double-sends):

  gate      scripts/preflight.py PASS for --kit tender (Alan's window: median risk, debris, quiet ticks; stands; cash)
  build     only with --build-lifter: build the lifter and buy its fuel (PAID, about $291k)
  fuelbind  refuel the lifter, bind the ascent program and the site program
  launch    launch_transit with the kit and the cargo; a WEATHER scrub waits and retries, never weather_override
  arrive    wait until the lifter shows at the destination in the telemetry pulse (free stream)
  stow      repack the spent lifter into a stowed kit (NEV keeps its ~$220k, a kit cannot shatter into debris);
            only if the repack is refused, scrap it (a lifter left in orbit can wreck, then shatter into debris)
  handoff   print the guard_v2 command. The tender STAYS STOWED: deploying it, and redeploying satellite #2 from
            kit-38028, is guard_v2's job behind --allow-deploy and Leo's OK (Alan's condition 2). This script never
            sends deploy_kit.

It stops at the first failed receipt, HTTP error or timeout and says which step; progress is kept in
data/tender_mission.json so a rerun resumes after the last confirmed step. Receipts carry no idempotency key, so a
step takes the next receipts on the stream: do not run other actions on the company while a step is waiting.
"""
import argparse
import json
import os
import sys
import time

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from spacerace.control import idempotency_key  # noqa: E402

HOME_PAD, LIFTER_BP = 'earth_woomera', 'bp_starter_lifter_mk1'
ASCENT = 'gnc-37243'
from fly import AZIMUTH_BY_DEST  # noqa: E402  one table for every mission (leo_return 46.36, leo_freeflyer 90.0)
FUEL = {'lox': 414.0, 'lch4': 90.2, 'lh2': 15.7}          # tank cap 520 t; 522 t is refused
CARGO = {'structural_parts': 1.6, 'avionics': 0.6}         # already bought, at Woomera
STATE = os.path.join(ROOT, 'data', 'tender_mission.json')
SCRUB_TRIES, SCRUB_WAIT_S = 8, 12.0


class Stop(Exception):
    """The mission stops here; the message names the step and the reason."""


def azimuth_for(dest):
    if dest not in AZIMUTH_BY_DEST:
        raise Stop(f'no launch azimuth for {dest!r} (fly.AZIMUTH_BY_DEST); nothing sent')
    return AZIMUTH_BY_DEST[dest]


def plan(a):
    """The batches, in order. Pure: the dry run prints exactly what --execute would send."""
    steps = []
    if a.build_lifter:
        steps.append(('build', [
            {'kind': 'build_assembly', 'blueprint_id': LIFTER_BP, 'node_id': HOME_PAD, 'label': a.lifter}]
            + [{'kind': 'spot_trade', 'node_id': 'earth', 'commodity': c, 'delta_tonnes': t} for c, t in FUEL.items()]
            + [{'kind': 'spot_trade', 'node_id': 'earth', 'commodity': 'lox', 'delta_tonnes': 3.0}]))   # top-off reserve
    steps.append(('fuelbind', [
        {'kind': 'refuel_assembly', 'assembly_id': a.lifter,
         'lox_tonnes': FUEL['lox'], 'lch4_tonnes': FUEL['lch4'], 'lh2_tonnes': FUEL['lh2']},
        {'kind': 'bind_flight_software', 'assembly_id': a.lifter, 'phase': 'ascent', 'program_id': ASCENT},
        {'kind': 'bind_site_autonomy', 'assembly_id': a.lifter, 'program_id': getattr(a, 'site_id', None) or a.site}]))
    steps.append(('launch', [
        {'kind': 'launch_transit', 'assembly_id': a.lifter, 'destination_node': a.dest, 'launch_azimuth_deg': azimuth_for(a.dest),
         'kits': [a.kit], 'cargo': dict(CARGO), 'weather_override': False}]))
    if getattr(a, 'stow', False):   # only once its kit is off it: what a repack or scrap does to kits aboard is unverified
        steps.append(('stow', [{'kind': 'repack_assembly', 'assembly_id': a.lifter}]))
    return steps


class Link:
    """The server, for --execute: one POST path and the free stream. Tests replace it with a scripted fake."""

    def __init__(self):
        from spacerace.client import Client
        self.client = Client()

    def seq(self):
        status, body = self.client.request('GET', '/v1/company/whoami')
        if status != 200:
            raise Stop(f'whoami: HTTP {status}')
        return body.get('stream_latest_seq', 0)

    def post(self, body):
        return self.client.post_actions(body)

    def packets(self, after_seq):
        status, body = self.client.get_stream(after_seq, 1000)
        if status != 200:
            raise Stop(f'stream: HTTP {status}')
        return body.get('packets') or []


def act(link, step, key, actions, timeout_s=90.0, poll_s=2.5, sleep=time.sleep, say=print):
    """POST one batch, then wait on the free stream for one receipt per action. Returns the receipts."""
    after = link.seq()
    say(f'-> {step}: {len(actions)} action(s), key {key}')
    status, body = link.post({'idempotency_key': key, 'actions': actions})
    if status != 200:
        raise Stop(f'{step}: POST refused, HTTP {status}')
    got, waited = [], 0.0
    while len(got) < len(actions):
        got = [p['data'] for p in link.packets(after) if p.get('kind') == 'action_receipt'][:len(actions)]
        if len(got) >= len(actions):
            break
        if waited >= timeout_s:
            raise Stop(f'{step}: {len(got)} of {len(actions)} receipts after {timeout_s:.0f} s'
                       + (' (the server had already queued this key: check the stream)' if (body or {}).get('deduplicated') else ''))
        sleep(poll_s)
        waited += poll_s
    for r in got:
        say(f"   {'ok ' if r.get('ok') else 'ERR'} {r.get('summary')}")
    return got


def wait_arrival(link, lifter, dest, timeout_s=600.0, poll_s=2.5, sleep=time.sleep, say=print):
    after, waited = max(0, link.seq() - 64), 0.0
    while True:
        pulses = [p for p in link.packets(after) if p.get('kind') == 'telemetry_pulse']
        for x in (pulses[-1]['data'].get('assemblies') or []) if pulses else []:
            if lifter in (x.get('label'), x.get('assembly_id')) and x.get('node_id') == dest and not x.get('in_transit'):
                say(f'   {lifter} arrived at {dest} (tick {pulses[-1].get("tick")})')
                return
        if waited >= timeout_s:
            raise Stop(f'arrive: {lifter} not at {dest} after {timeout_s:.0f} s; rerun to keep waiting')
        sleep(poll_s)
        waited += poll_s


def fly(a, link, gate, state=None, save=lambda s: None, sleep=time.sleep, say=print):
    """Run the mission. `gate()` -> bool is the preflight; `state` is the resume record {'done': [...], 'tries': {...}}."""
    state = state if state is not None else {'done': [], 'tries': {}}
    if 'launch' not in state['done'] and not gate():
        raise Stop('gate: preflight FAILED, nothing sent (docs/LESSONS.md)')
    for step, actions in plan(a):
        if step in state['done']:
            say(f'== {step}: already confirmed, skipping')
            continue
        if step == 'stow':
            wait_arrival(link, a.lifter, a.dest, sleep=sleep, say=say)
        for _ in range(SCRUB_TRIES):
            attempt = state['tries'].get(step, 0)
            receipts = act(link, step, idempotency_key(a.mission, step, attempt), actions, sleep=sleep, say=say)
            bad = [r for r in receipts if not r.get('ok')]
            if not bad:
                break
            if step == 'launch' and 'WEATHER' in str(bad[0].get('summary')).upper():
                state['tries'][step] = attempt + 1          # a new attempt gets a new key
                save(state)
                say(f'   weather scrub: holding {SCRUB_WAIT_S:.0f} s (never weather_override)')
                sleep(SCRUB_WAIT_S)
                continue
            if step == 'stow':                              # repack refused: scrap, so it can never become debris
                say(f"   repack refused ({bad[0].get('summary')}); scrapping {a.lifter} instead")
                scrap = [{'kind': 'scrap_assembly', 'assembly_id': a.lifter}]
                if [r for r in act(link, 'scrap', idempotency_key(a.mission, 'scrap', 0), scrap, sleep=sleep, say=say) if not r.get('ok')]:
                    raise Stop(f'stow: repack and scrap both refused; {a.lifter} is idle in orbit: stow or scrap it by hand')
                break
            raise Stop(f"{step}: failed receipt: {bad[0].get('summary')}")
        else:
            raise Stop(f'launch: still scrubbed after {SCRUB_TRIES} tries; rerun later')
        state['done'].append(step)
        save(state)
    say('== handoff: the tender is a stowed kit at ' + a.dest + '. Deploys go through the guard, with Leo\'s OK:')
    say(f'   python3 scripts/guard_v2.py --operator <name> --allow-deploy --tender-parts-t {CARGO["structural_parts"]} '
        f'--kit {a.kit}:{a.dest}:{getattr(a, "site_id", None) or a.site}:1.0:tender-kit-2 '
        f'--kit kit-38028:leo_return:{getattr(a, "site_id", None) or a.site}:0.87:compute-lt2')
    if not getattr(a, 'stow', False):
        say(f'   {a.lifter} is NOT stowed: once the tender kit is deployed off it, rerun with --stow (repack, scrap if refused)')
    return state


def main(argv=None, link=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--execute', action='store_true', help='send the batches (needs --ok; refuses while HOLD)')
    p.add_argument('--ok', action='store_true', help='Leo has approved this launch on issue #5')
    p.add_argument('--preflight', action='store_true', help='dry run: also run the live preflight gate (free reads)')
    p.add_argument('--lifter', default='lifter-2', help='label of the lifter (zerog-lifter-1 is the beam satellite\'s)')
    p.add_argument('--build-lifter', action='store_true', help='PAID: build the lifter and buy its fuel first')
    p.add_argument('--kit', default='kit-38659', help='tender-kit-2 (bp-37900)')
    p.add_argument('--dest', default='leo_return')
    p.add_argument('--site', default='compute_site_v2')
    p.add_argument('--site-id', default='edge-41631', help='the edge-* id upload_site_autonomy returned for --site (edge-41631 = compute_site_v2 at c9b9953, uploaded tick 4120): the server binds by id, not by name')
    p.add_argument('--stow', action='store_true', help='also repack the spent lifter (scrap if refused); only after its kit is deployed off it')
    p.add_argument('--mission', default='tender-2', help='names the idempotency keys and the resume record')
    a = p.parse_args(argv)
    import spacerace

    def gate():
        import preflight
        return preflight.run('tender', a.dest, a.site, reads=preflight.RISK_READS)

    if not a.execute:
        print(f'DRY RUN (nothing is sent). HOLD is {"ON" if spacerace.HOLD else "off"}.')
        print('gate      preflight --kit tender --dest', a.dest, '--site', a.site)
        for step, actions in plan(a):
            if step == 'stow':
                print(f'arrive    wait for {a.lifter} at {a.dest} in the telemetry pulse')
            print(f'{step:9s} key {idempotency_key(a.mission, step, 0)}')
            for x in actions:
                print('          ' + json.dumps(x, sort_keys=True))
        print('handoff   tender stays stowed; guard_v2 --allow-deploy deploys it (Leo\'s OK)')
        if a.preflight:
            gate()
        return 0
    if not a.ok:
        sys.exit('--execute needs --ok: post the preflight PASS on issue #5 and get Leo\'s OK first')
    if spacerace.HOLD:
        sys.exit('HOLD (Leo, issue #5): no spending and no launches. Nothing sent. Only Leo lifts spacerace.HOLD.')
    if not (a.site_id or '').startswith('edge-'):
        sys.exit('--execute needs --site-id edge-*: upload_site_autonomy the --site program ($0) and pass the id it returns. Nothing sent.')
    path = STATE if a.mission == 'tender-2' else os.path.join(os.path.dirname(STATE), f'{a.mission}.json')
    state = json.load(open(path)) if os.path.exists(path) else {'done': [], 'tries': {}}

    def save(s):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w') as f:
            json.dump(s, f)

    try:
        fly(a, link or Link(), gate, state, save)
    except Stop as e:
        sys.exit(f'STOPPED at {e}')
    return 0


if __name__ == '__main__':
    main()
