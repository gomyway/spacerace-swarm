"""Autopilot: coordinates launches, returns, stow/deploy policy and task switching from free data, every poll.

    python3 scripts/autopilot.py --once          # one decision, printed
    python3 scripts/autopilot.py                 # loop; writes data/autopilot/{policy.json,decisions.jsonl}
    python3 scripts/autopilot.py --auto-paid     # may RUN approved paid commands (still refused while HOLD is on)

It decides; it does not duplicate the operators that already exist:
- Stow/deploy ($0) stays with scripts/guard_v2.py, the single operator. The autopilot publishes the price-capped risk
  ceiling per node in data/autopilot/policy.json (allowed risk = min(45 %, break-even risk at today's price)) and says
  whether each node should be stowed or may deploy.
- Launches (paid) and returns are chosen from profit_watch.appraisals(): the best positive-NEV option that passes every
  gate below. It becomes a proposal unless HOLD is off, --auto-paid is given, AND data/autopilot/approvals.json grants
  that command with a spend cap: the team's standing approval, written by a human. Then it runs the existing,
  preflighted script (tender_mission.py / fly.py), which refuses again under HOLD.
Gates for any paid step: NEV appraisal > MIN_EDGE; cash after spend >= CASH_FLOOR; spend <= MAX_SPEND_FRAC of cash;
NEV drawdown from its peak < DRAWDOWN_STOP (else "defend": no new spend, stow everything exposed); node inside the
window now (risk <= allowed, debris <= 4 t); one paid step per COOLDOWN ticks.
Free reads only (profit_watch.FREE); never posts to the game itself.
"""
import argparse
import json
import os
import subprocess
import sys
import time

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, 'scripts'))
import profit_watch as pw  # noqa: E402

CASH_FLOOR = 1_500_000
MAX_SPEND_FRAC = 0.30
DRAWDOWN_STOP = 0.10          # NEV 10 % below its peak -> defend
MIN_EDGE = 25_000             # appraisal must beat model noise
COOLDOWN = 120                # ticks between paid steps (one mission in flight at a time)
POLL_S = 10.0
OUT = os.path.join(ROOT, 'data', 'autopilot')
# Live commands per step, run in order only under a standing approval (each script re-checks HOLD and preflight).
# fly.py sends unless --dry; tender_mission.py needs --execute --ok. Never fly.py status (metered).
MISSIONS = {
    'tender': [['python3', 'scripts/tender_mission.py', '--execute', '--ok']],
    'beamed_energy': [['python3', 'scripts/fly.py', 'build', '--kit', 'beam', '--lifter', 'zerog-lifter-1', '--tag', 'ap1'],
                      ['python3', 'scripts/fly.py', 'launch', '--kit', 'beam', '--lifter', 'zerog-lifter-1', '--tag', 'ap1']],
    'zero_g_manufacturing': None,   # docs/ZEROG.md: unknowns U1-U5 open; proposal only
    'orbital_compute': None,        # saturated; proposal only if it ever appraises positive
}


def decide(snap, hist, assets, state):
    """Pure: returns (policy, decision) from one free snapshot. state carries peak NEV and the last paid tick."""
    tick = snap['tick']
    nev = snap['whoami'].get('net_economic_value', 0.0)
    cash = snap['whoami'].get('cash_usd', 0.0)
    state['peak'] = max(state.get('peak', nev), nev)
    drawdown = 1.0 - nev / state['peak'] if state['peak'] else 0.0
    mode = 'defend' if drawdown >= DRAWDOWN_STOP else 'normal'

    nodes = {}
    for c in pw.risk_ceilings(snap, hist):
        n = nodes.setdefault(c['node'], {'risk_now': c['risk_now'], 'debris_t': snap['nodes'].get(c['node'], {}).get('orbital_debris_t')})
        cap = c['max_risk_tender'] if c['node'] in tenders_at(assets) else c['max_risk']
        allowed = 0.0 if cap is None else min(pw.WINDOW_RISK, cap)
        n.setdefault('allowed_risk', {})[c['resource']] = allowed
    for nid, n in nodes.items():
        best = max(n['allowed_risk'].values())
        risk = 100.0 if n['risk_now'] is None else n['risk_now']   # not `or`: 0.0 is a real reading
        debris = 1e9 if n['debris_t'] is None else n['debris_t']
        n['window_open'] = risk <= best and debris <= pw.WINDOW_DEBRIS
        n['stance'] = 'stow' if mode == 'defend' or not n['window_open'] else 'may_deploy'
    policy = {'tick': tick, 'mode': mode, 'drawdown': round(drawdown, 3), 'nodes': nodes}

    blocked = []
    choice = None
    for o in pw.appraisals(snap, hist, assets):
        if not o['feasible'] or o['nev_delta_usd'] is None:
            continue
        why = []
        if o['nev_delta_usd'] <= MIN_EDGE:
            why.append(f"NEV edge {o['nev_delta_usd']:+,} <= {MIN_EDGE:,}")
        if cash - o['cash_usd'] < CASH_FLOOR:
            why.append(f"cash after ${cash - o['cash_usd']:,.0f} < floor")
        if o['cash_usd'] > MAX_SPEND_FRAC * cash:
            why.append(f"spend > {MAX_SPEND_FRAC:.0%} of cash")
        if mode == 'defend':
            why.append(f'drawdown {drawdown:.0%} >= {DRAWDOWN_STOP:.0%}')
        node = o['name'].split(' to ')[-1].split(' ')[0]
        if not nodes.get(node, {}).get('window_open', False):
            why.append(f'{node} outside its window')
        if tick - state.get('last_paid', -10 ** 9) < COOLDOWN:
            why.append('cooldown')
        if 'needs a tender launch first' in o['name']:
            why.append('tender first')
            if not why[:-1]:
                choice = choice or dict(o, step='tender', mission=MISSIONS['tender'])
        if not why:
            res = o['name'].split(' to ')[0]
            choice = choice or dict(o, step=res, mission=MISSIONS.get(res))
        blocked.append({'name': o['name'], 'nev': o['nev_delta_usd'], 'why': why})
    decision = {'tick': tick, 'mode': mode, 'action': 'hold' if not choice else 'propose',
                'choice': choice, 'top_blocked': blocked[:5]}
    return policy, decision


def tenders_at(assets):
    return {a.get('node_id') for a in assets if 'tender' in str(a.get('label', '')).lower()
            and not str(a.get('node_id', '')).startswith('earth')}


def approved(step, cost, path=os.path.join(OUT, 'approvals.json')):
    """Standing approval written by a human: {"tender": {"max_usd": 300000, "by": "Leo", "until_tick": 9000}}."""
    try:
        with open(path) as f:
            g = json.load(f).get(step)
    except (OSError, ValueError):
        return False
    return bool(g) and cost <= g.get('max_usd', 0)


def act(decision, state, auto_paid):
    import spacerace
    c = decision.get('choice')
    if not c or not c.get('mission'):
        return 'proposal only'
    if spacerace.HOLD or not auto_paid or not approved(c['step'], c['cash_usd']):
        return 'proposal (HOLD on, no --auto-paid, or no standing approval)'
    state['last_paid'] = decision['tick']  # set before running: a crash mid-mission must not retry it next poll
    for cmd in c['mission']:
        r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=900)
        if r.returncode != 0:
            return f'stopped: {" ".join(cmd)} -> exit {r.returncode}: {r.stderr[-300:]}'
    return 'ran ' + ' && '.join(' '.join(cmd) for cmd in c['mission'])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--once', action='store_true')
    ap.add_argument('--auto-paid', action='store_true')
    a = ap.parse_args()
    from spacerace.client import Client
    client, hist, state = Client(), pw.History(), {}
    os.makedirs(OUT, exist_ok=True)
    while True:
        try:
            snap = pw.snapshot(client)
            hist.add(snap)
            assets = pw.assets_from_stream(client)
            policy, decision = decide(snap, hist, assets, state)
            decision['result'] = act(decision, state, a.auto_paid)
            if a.once:
                print(json.dumps(policy, indent=1))
                print(json.dumps(decision, indent=1, default=str))
                return
            with open(os.path.join(OUT, 'policy.json.tmp'), 'w') as f:
                json.dump(policy, f, indent=1)
            os.replace(os.path.join(OUT, 'policy.json.tmp'), os.path.join(OUT, 'policy.json'))
            with open(os.path.join(OUT, 'decisions.jsonl'), 'a') as f:
                f.write(json.dumps(decision, default=str) + '\n')
        except Exception as e:  # keep coordinating through server hiccups
            print('[autopilot]', repr(e), file=sys.stderr, flush=True)
            if a.once:
                raise
        time.sleep(POLL_S)


if __name__ == '__main__':
    main()
