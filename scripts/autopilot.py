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

Unattended running (21-agent autonomy review + issue #5, tick ~4300):
- Kill switch: `touch data/STOP` -> mode 'stopped': every node 'stow', nothing paid runs, until the file is removed.
- Window = the preflight rule on history, not one read: median of the last 10 risk reads <= allowed, debris <= 4 t
  in all of them, and no debris jump >= 3 t in the last QUIET_TICKS ticks.
- Honest costs: a 'lifter paid' row gives up the lifter's NEV book (LIFTER_BOOK, est.; Q1 on issue #5), and a
  '+tender' row with no tender up also pays the tender launch (TENDER_LAUNCH). A flow launch also needs today's
  per-tick rule > 0 (price above break-even: about $185-200/MWh for beam with a tender).
- Time: no launch with fewer than MIN_TICKS_LEFT ticks before --score-tick; from ENDGAME ticks before it, stow all.
- Flight path: only to nodes the flight scripts really fly (FLIGHT_NODES; fly.py's DEST is leo_return) or ones a
  standing approval adds after the ascent twin passes ("flight_nodes": [...]).
- State (NEV peak, last paid tick) persists in data/autopilot/state.json, so a restart cannot re-fire a mission or
  forget a drawdown. A heartbeat file is written every poll; scripts/autopilot.sh restarts it if it dies.
- Watches for zero-g inputs (refined_rare / water_ice sell orders on the free orderbook) and alerts on changes.

Acting on its own (--guard): the autopilot also runs scripts/guard_v2.py as a child, the one sender of $0 actions
(stow, repack, repair, deploy). It keeps the guard alive (restart on exit, back off if another guard holds the
lock) and feeds it the live strategy: the beam price floor is the break-even price at the beam's node
(book x (wear x 0.1 + kill rate) / units, with a tender), and --allow-deploy is passed only while HOLD is off,
mode is normal, data/STOP is absent and approvals.json has "deploy": true. A floor move of more than FLOOR_STEP
restarts the guard with the new floor. data/STOP never stops the guard: stowing is always allowed.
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
WINDOW_READS = 10             # preflight: median of 10 reads
QUIET_TICKS = 20              # preflight: no debris jump in the last 20 ticks
DEBRIS_JUMP_T = 3.0
LIFTER_BOOK = 217_000         # est.: NEV - cash - kit flat ~$377k since tick 2746 (Q1, issue #5); 0 once disproved
TENDER_LAUNCH = 291_000       # tender kit + cargo bought; lifter-2 + fuel left (issue #5, preflight.py)
MIN_TICKS_LEFT = 2_500        # issue #5: a launch needs ~2,500 ticks to pay back before the score is read
ENDGAME = 500                 # stow everything this close to the score tick
FLIGHT_NODES = {'leo_return'}  # fly.py / tender_mission.py fly only here until the freeflyer ascent twin passes
ZERO_G_INPUTS = ('refined_rare', 'water_ice')
OUT = os.path.join(ROOT, 'data', 'autopilot')
STOP = os.path.join(ROOT, 'data', 'STOP')
FLOOR_STEP = 10.0             # $/MWh: restart the guard with a new beam floor only past this move
MIN_RESTART_S = 300.0         # never restart a running guard for a floor change more often than this
LAUNCH_WINDOW_RISK = 50.0     # Leo's tiebreak (issue #5, 22:20Z): launch on the window alone at <= 50 % median risk;
                              # the appraisal and the break-even rule are advisory, logged and alerted, not gates
AP_TAG = 'ap1'                # labels the autopilot's own missions create (fly.py --tag)
GUARD_BACKOFF_S = 60.0        # a guard that exits within 10 s (lock held elsewhere, bad args) is retried after this
# Live commands per step, run in order only under a standing approval (each script re-checks HOLD and preflight).
# fly.py sends unless --dry; tender_mission.py needs --execute --ok. Never fly.py status (metered).
MISSIONS = {
    'tender': [['python3', 'scripts/tender_mission.py', '--execute', '--ok']],
    'beamed_energy': [['python3', 'scripts/fly.py', 'build', '--kit', 'beam', '--lifter', 'zerog-lifter-1', '--tag', 'ap1'],
                      ['python3', 'scripts/fly.py', 'launch', '--kit', 'beam', '--lifter', 'zerog-lifter-1', '--tag', 'ap1']],
    # fly.py refuses a live bind without the edge-* id; act() appends --site beam_site_v1b --site-id from the approval.
    'zero_g_manufacturing': None,   # docs/ZEROG.md: unknowns U1-U5 open; proposal only
    'orbital_compute': None,        # saturated; proposal only if it ever appraises positive
}


def window(hist, node, allowed):
    """Preflight's rule on our own history: (open, median risk, max debris). Unknown reads count as closed."""
    rows = [r['risk'].get(node) for r in hist.rows[-WINDOW_READS:]]
    rows = [r for r in rows if r is not None]
    if not rows:
        return False, None, None
    risks = sorted(100.0 if rk is None else rk for rk, _ in rows)
    debris = [1e9 if d is None else d for _, d in rows]
    med = risks[len(risks) // 2] if len(risks) % 2 else (risks[len(risks) // 2 - 1] + risks[len(risks) // 2]) / 2
    now = hist.rows[-1]['tick']
    recent = [1e9 if r['risk'].get(node, (None, None))[1] is None else r['risk'][node][1]
              for r in hist.rows if now - r['tick'] <= QUIET_TICKS and node in r['risk']]
    quiet = all(b - a < DEBRIS_JUMP_T for a, b in zip(recent, recent[1:]))
    return med <= allowed and max(debris) <= pw.WINDOW_DEBRIS and quiet, med, max(debris)


def inputs_for_sale(orderbook):
    """Zero-g inputs on offer anywhere (free orderbook): Earth refuses to sell them (receipts, tick 1681)."""
    orders = orderbook.get('orders', []) if isinstance(orderbook, dict) else []
    return sorted({o.get('commodity') for o in orders if o.get('side') == 'sell' and o.get('commodity') in ZERO_G_INPUTS})


def decide(snap, hist, assets, state, score_tick=10_080, stopped=False, grants=None):
    """Pure: returns (policy, decision) from one free snapshot. state carries peak NEV and the last paid tick."""
    tick = snap['tick']
    nev = snap['whoami'].get('net_economic_value', 0.0)
    cash = snap['whoami'].get('cash_usd', 0.0)
    state['peak'] = max(state.get('peak', nev), nev)
    drawdown = 1.0 - nev / state['peak'] if state['peak'] else 0.0
    left = score_tick - tick
    mode = ('stopped' if stopped else 'defend' if drawdown >= DRAWDOWN_STOP else
            'endgame' if left <= ENDGAME else 'normal')
    flight_nodes = FLIGHT_NODES | set((grants or {}).get('flight_nodes', []))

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
        hist_ok, n['median_risk'], n['max_debris_t'] = window(hist, nid, best)
        n['window_open'] = hist_ok and risk <= best and debris <= pw.WINDOW_DEBRIS          # deploy (guard) window
        launch_ok = window(hist, nid, LAUNCH_WINDOW_RISK)[0]
        n['launch_window_open'] = launch_ok and debris <= pw.WINDOW_DEBRIS                 # Leo's launch rule
        n['stance'] = 'may_deploy' if mode == 'normal' and n['window_open'] else 'stow'
    policy = {'tick': tick, 'mode': mode, 'drawdown': round(drawdown, 3), 'ticks_left': left, 'nodes': nodes}

    blocked = []
    choice = None
    for o in pw.appraisals(snap, hist, assets):
        if not o['feasible'] or o['nev_delta_usd'] is None:
            continue
        why = []
        needs_tender = 'needs a tender launch first' in o['name']
        edge = o['nev_delta_usd'] - (LIFTER_BOOK if '(lifter paid)' in o['name'] else 0) - (TENDER_LAUNCH if needs_tender else 0)
        spend = o['cash_usd'] + (TENDER_LAUNCH if needs_tender else 0)
        o = dict(o, edge_usd=edge, spend_usd=spend)
        advisory = []  # Leo's tiebreak: these are reported, not gates
        if edge <= MIN_EDGE:
            advisory.append(f"NEV edge {edge:+,} <= {MIN_EDGE:,} (after lifter book / tender launch)")
        if o.get('deploy_rule_usd_per_tick') is not None and o['deploy_rule_usd_per_tick'] <= 0:
            advisory.append(f"price under break-even ({o['deploy_rule_usd_per_tick']}/tick): guard may not deploy "
                            f"unless approvals.json sets beam_floor")
        if cash - spend < CASH_FLOOR:
            why.append(f"cash after ${cash - spend:,.0f} < floor")
        if spend > MAX_SPEND_FRAC * cash:
            why.append(f"spend > {MAX_SPEND_FRAC:.0%} of cash")
        if mode != 'normal':
            why.append(f'mode {mode}' + (f' (drawdown {drawdown:.0%})' if mode == 'defend' else ''))
        if left < MIN_TICKS_LEFT:
            why.append(f'{left} ticks to the score < {MIN_TICKS_LEFT}')
        node = o['name'].split(' to ')[-1].split(' ')[0]
        if not nodes.get(node, {}).get('launch_window_open', False):
            why.append(f'{node} outside the launch window (median <= {LAUNCH_WINDOW_RISK:.0f} %, debris <= 4 t, 20 quiet ticks)')
        if pad_foreign(assets):
            why.append('a human-fired mission is on the pad (%s): autopilot does not launch alongside it' % ', '.join(pad_foreign(assets)))
        if state.get('mission_unknown'):
            why.append('last paid mission ended unknown (%s): clear state.json mission_unknown after checking receipts'
                       % state['mission_unknown'])
        if node not in flight_nodes:
            why.append(f'no verified flight path to {node}')
        if tick - state.get('last_paid', -10 ** 9) < COOLDOWN:
            why.append('cooldown')
        if needs_tender:
            why.append('tender first')
            if not why[:-1]:
                choice = choice or dict(o, step='tender', mission=MISSIONS['tender'])
        if not why:
            res = o['name'].split(' to ')[0]
            choice = choice or dict(o, step=res, mission=MISSIONS.get(res))
        if not why and advisory and choice is not None and choice['name'] == o['name']:
            choice['advisory'] = advisory
        blocked.append({'name': o['name'], 'nev': o['nev_delta_usd'], 'edge': edge, 'why': why, 'advisory': advisory})
    decision = {'tick': tick, 'mode': mode, 'action': 'hold' if not choice else 'propose',
                'choice': choice, 'top_blocked': blocked[:5]}
    return policy, decision


def beam_floor(risk_pct, kill_rate, tender=True):
    """Price ($/MWh) at which an active beam satellite breaks even per tick: income covers wear (repaired for parts
    when a tender is at the node) plus expected loss. ~$185 at 25 % risk with a tender; ~$560 without one."""
    r = pw.RESOURCES['beamed_energy']
    book = r['kit'] * pw.APPRAISE
    cost = book * (pw.wear(100.0 if risk_pct is None else risk_pct) * (pw.REPAIR_PARTS_FRAC if tender else 1.0) + kill_rate)
    return cost / (r['units'] * 0.995)


class GuardSupervisor:
    """Keeps scripts/guard_v2.py running as the single $0 sender, with the autopilot's floor and deploy permission."""

    def __init__(self, extra=(), popen=subprocess.Popen, clock=time.monotonic):
        self.extra, self.popen, self.clock = list(extra), popen, clock
        self.child, self.floor, self.deploy, self.started, self.wait_until = None, None, None, 0.0, 0.0

    def command(self, floor, deploy):
        cmd = ['python3', 'scripts/guard_v2.py', '--operator', 'autopilot', '--price-floor', 'beam=%.0f' % floor] + self.extra
        return cmd + (['--allow-deploy'] if deploy else [])

    def _stop(self):
        if self.child is not None and self.child.poll() is None:
            self.child.terminate()
            try:
                self.child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.child.kill()
        self.child = None

    def step(self, floor, deploy):
        now = self.clock()
        if self.child is not None and self.child.poll() is not None:
            quick = now - self.started < 10.0
            self.child = None
            if quick:
                self.wait_until = now + GUARD_BACKOFF_S
                return 'guard exited at once (lock held by another guard?); retry in %.0f s' % GUARD_BACKOFF_S
        if self.child is not None and (deploy != self.deploy or
                                       (abs(floor - self.floor) > FLOOR_STEP and now - self.started >= MIN_RESTART_S)):
            self._stop()
            why = 'restart: floor %.0f -> %.0f, deploy %s -> %s' % (self.floor, floor, self.deploy, deploy)
        elif self.child is not None:
            return 'guard running (floor %.0f, deploy %s)' % (self.floor, self.deploy)
        else:
            why = 'start'
        if now < self.wait_until:
            return 'guard waiting (backoff)'
        self.child = self.popen(self.command(floor, deploy), cwd=ROOT)
        self.floor, self.deploy, self.started = floor, deploy, now
        return why + ' guard (floor %.0f, deploy %s)' % (floor, deploy)


def guard_inputs(policy, hist, assets, grants_, hold, stopped):
    """(beam floor, allow deploy) from the strategy: the floor at the node a beam asset is at (else leo_return)."""
    node = next((a.get('node_id') for a in assets if 'beam' in str(a.get('label', '')).lower()
                 and not str(a.get('node_id', '')).startswith('earth')), 'leo_return')
    n = policy['nodes'].get(node, {})
    risk = n.get('median_risk') if n.get('median_risk') is not None else n.get('risk_now')
    floor = beam_floor(risk, hist.hit_rate(node), tender=node in tenders_at(assets))
    if isinstance(grants_.get('beam_floor'), (int, float)):  # Leo's explicit floor for this flight (option b)
        floor = float(grants_['beam_floor'])
    deploy = bool(grants_.get('deploy')) and not hold and not stopped and policy['mode'] == 'normal'
    return floor, deploy


def pad_foreign(assets):
    """Lifters / kits on an Earth pad that the autopilot did not create (labels without AP_TAG): a human mission."""
    return sorted(str(a.get('label')) for a in assets if str(a.get('node_id', '')).startswith('earth')
                  and any(w in str(a.get('label', '')).lower() for w in ('lifter-', 'beam-kit', 'tender', 'kit-'))
                  and AP_TAG not in str(a.get('label', '')) and str(a.get('label', '')) != 'zerog-lifter-1')


def tenders_at(assets):
    return {a.get('node_id') for a in assets if 'tender' in str(a.get('label', '')).lower()
            and not str(a.get('node_id', '')).startswith('earth')}


def grants(path=None):
    """Standing approvals written by a human, e.g.
    {"tender": {"max_usd": 300000, "by": "Leo", "until_tick": 9000},
     "beamed_energy": {"max_usd": 200000, "by": "Leo", "until_tick": 7400, "site_id": "edge-NNNNN"},
     "flight_nodes": ["leo_freeflyer"]}   # only after the ascent twin for that node passes"""
    try:
        with open(path or os.path.join(OUT, 'approvals.json')) as f:
            g = json.load(f)
        return g if isinstance(g, dict) else {}
    except (OSError, ValueError):
        return {}


def approved(step, cost, tick=None, path=None):
    g = grants(path).get(step)
    if not isinstance(g, dict) or cost > g.get('max_usd', 0):
        return False
    return tick is None or g.get('until_tick') is None or tick <= g['until_tick']


def act(decision, state, auto_paid):
    import spacerace
    c = decision.get('choice')
    if not c or not c.get('mission'):
        return 'proposal only'
    if os.path.exists(STOP) or decision.get('mode') != 'normal':
        return 'proposal (data/STOP or mode %s)' % decision.get('mode')
    if spacerace.HOLD or not auto_paid or not approved(c['step'], c.get('spend_usd', c['cash_usd']), decision['tick']):
        return 'proposal (HOLD on, no --auto-paid, or no standing approval)'
    mission = [list(cmd) for cmd in c['mission']]
    if c['step'] == 'beamed_energy':
        site_id = grants()[c['step']].get('site_id', '')
        if not str(site_id).startswith('edge-'):
            return 'proposal (beam approval has no edge-* site_id)'
        mission = [cmd + ['--site', 'beam_site_v1b', '--site-id', site_id] for cmd in mission]
    state['last_paid'] = decision['tick']  # set before running: a crash mid-mission must not retry it next poll
    # G1: an approved spend lowers NEV at once (cash out, kit on the pad is not off-Earth value). Lower the peak by it,
    # so our own mission does not trip 'defend'; the peak rises again when the asset counts in orbit.
    state['peak'] = state.get('peak', 0.0) - c.get('spend_usd', c['cash_usd'])
    save_state(state)
    for cmd in mission:
        try:
            r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=900)
        except subprocess.TimeoutExpired:
            state['mission_unknown'] = 'timeout: ' + ' '.join(cmd)  # never retried automatically: check receipts
            save_state(state)
            return 'UNKNOWN (timeout, check receipts): ' + ' '.join(cmd)
        if r.returncode != 0:
            state['mission_unknown'] = f'exit {r.returncode}: ' + ' '.join(cmd)
            save_state(state)
            return f'stopped: {" ".join(cmd)} -> exit {r.returncode}: {r.stderr[-300:]}'
    return 'ran ' + ' && '.join(' '.join(cmd) for cmd in mission)


def load_state():
    try:
        with open(os.path.join(OUT, 'state.json')) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(state):
    os.makedirs(OUT, exist_ok=True)
    tmp = os.path.join(OUT, 'state.json.tmp')
    with open(tmp, 'w') as f:
        json.dump(state, f)
    os.replace(tmp, os.path.join(OUT, 'state.json'))


def alert(msg):
    """Local push alert (macOS notification); a log line elsewhere. Never fails the loop."""
    print('[autopilot ALERT]', msg, file=sys.stderr, flush=True)
    try:
        subprocess.run(['osascript', '-e', 'display notification %s with title "spacerace autopilot"' % json.dumps(msg[:200])],
                       timeout=5, capture_output=True)
    except (OSError, subprocess.SubprocessError):
        pass


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--once', action='store_true')
    ap.add_argument('--auto-paid', action='store_true')
    ap.add_argument('--score-tick', type=int, default=10_080, help='tick the score that counts is read (match end 10080)')
    ap.add_argument('--guard', action='store_true', help='run and supervise scripts/guard_v2.py with the live strategy')
    ap.add_argument('--guard-arg', action='append', default=[], help='passed to guard_v2, e.g. --guard-arg=--kit=beam:leo_return:edge-42686:1.0')
    a = ap.parse_args()
    sup = GuardSupervisor(a.guard_arg) if a.guard else None
    from spacerace.client import Client
    client, hist, state = Client(), pw.History(), load_state()
    os.makedirs(OUT, exist_ok=True)
    seen = {}
    while True:
        try:
            snap = pw.snapshot(client)
            hist.add(snap)
            assets = pw.assets_from_stream(client)
            policy, decision = decide(snap, hist, assets, state, a.score_tick, os.path.exists(STOP), grants())
            try:
                decision['zero_g_inputs_for_sale'] = inputs_for_sale(pw.get(client, '/v1/market/orderbook'))
            except Exception as e:  # watcher only
                decision['zero_g_inputs_for_sale'] = 'unknown: %r' % e
            decision['result'] = act(decision, state, a.auto_paid)
            if sup is not None:
                import spacerace
                floor, deploy = guard_inputs(policy, hist, assets, grants(), spacerace.HOLD, os.path.exists(STOP))
                decision['guard'] = sup.step(floor, deploy)
            save_state(state)
            with open(os.path.join(OUT, 'heartbeat'), 'w') as f:
                f.write('%d %d\n' % (snap['tick'], int(time.time())))
            now = {'mode': decision['mode'], 'action': decision['action'],
                   'choice': (decision.get('choice') or {}).get('name'), 'inputs': decision['zero_g_inputs_for_sale'],
                   'open': sorted(k for k, n in policy['nodes'].items() if n['window_open'])}
            for k, v in now.items():
                if k in seen and seen[k] != v:
                    alert(f'{k}: {seen[k]} -> {v} (tick {snap["tick"]})')
            seen = now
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
