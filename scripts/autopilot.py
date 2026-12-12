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
Leo's rule (--leo-rule, issue #5 14:20 PT): the pair flies on the launch window alone, beam first (fly.py launch of
the kit already built, no build step), then the tender. A paid step then needs only: preflight's window on our own
reads (median risk <= 50 % over 10 reads, debris <= 4 t, 20 quiet ticks), cash after the spend >= CASH_FLOOR,
MIN_TICKS_LEFT before --score-tick, the cooldown (approvals.json "cooldown_ticks" per step), leo_return, and a
standing approval. The appraisal gates below are logged as `advisory`. approvals.json may also carry "tag",
"no_refuel", "kit", "site", "build" + "spend_usd" (beam: which fly.py kit and site program, and whether to build it
first, once) and "beam_floor" (the guard's floor for this flight). Each step fires once (state.json `fired`).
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
import preflight  # noqa: E402  Leo's rule takes its window thresholds from the launch gate itself

CASH_FLOOR = int(os.environ.get('SPACERACE_CASH_FLOOR', '800000'))  # Alan 15:29 PT: $800k (was $1.5M), env override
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
# Alan (15:29 PT): plan as if the simulation ends at 16:45 PT (tick ~8222). New launches are allowed until then;
# this replaces the MIN_TICKS_LEFT payback rule for launches. Env SPACERACE_LAUNCH_CUTOFF_TICK overrides it.
LAUNCH_CUTOFF_TICK = int(os.environ.get('SPACERACE_LAUNCH_CUTOFF_TICK', '8222'))
ENDGAME = 500                 # stow everything this close to the score tick
FLIGHT_NODES = {'leo_return'}  # fly.py / tender_mission.py fly only here until the freeflyer ascent twin passes
ZERO_G_INPUTS = ('refined_rare', 'water_ice')
OUT = os.path.join(ROOT, 'data', 'autopilot')
STOP = os.path.join(ROOT, 'data', 'STOP')
FLOOR_STEP = 10.0             # $/MWh: restart the guard with a new beam floor only past this move
GUARD_BACKOFF_S = 60.0        # a guard that exits within 10 s (lock held elsewhere, bad args) is retried after this
# Live commands per step, run in order only under a standing approval (each script re-checks HOLD and preflight).
# fly.py sends unless --dry; tender_mission.py needs --execute --ok. Never fly.py status (metered).
MISSIONS = {
    'tender': [['python3', 'scripts/tender_mission.py', '--execute', '--ok', '--build-lifter']],
    # NO build step: beam-kit-lb1 is built and zerog-lifter-1 fuelled by hand (Pramod, 14:40 PT). A second kit must
    # never be bought here. mission_for() takes "tag" and "no_refuel" from the approval.
    'beamed_energy': [['python3', 'scripts/fly.py', 'launch', '--kit', 'beam', '--lifter', 'zerog-lifter-1',
                       '--tag', 'lb1', '--no-refuel', '--dest', 'leo_return']],
    # fly.py refuses a live bind without the edge-* id; act() appends --site beam_site_v1b --site-id from the approval.
    'zero_g_manufacturing': None,   # docs/ZEROG.md: unknowns U1-U5 open; proposal only
    'orbital_compute': None,        # saturated; proposal only if it ever appraises positive
}


LEO_ORDER = ('beamed_energy', 'tender')   # Leo's rule: beam first, the tender right behind it
LEO_NODE = 'leo_return'
LEO_SPEND = {'beamed_energy': 0, 'tender': TENDER_LAUNCH}   # the beam kit, lifter and fuel are already paid


def mission_for(step, grant=None):
    """The live commands for a step; the approval may carry "tag" and "no_refuel" for the beam launch."""
    m = MISSIONS.get(step)
    if not m or step != 'beamed_energy':
        return m
    g = grant if isinstance(grant, dict) else {}
    base = ['--kit', str(g.get('kit') or 'beam'), '--lifter', 'zerog-lifter-1', '--tag', str(g.get('tag') or 'lb1')]
    launch = ['python3', 'scripts/fly.py', 'launch'] + base + ['--dest', LEO_NODE]
    # "build": true (a human's choice in approvals.json, for a kit that is not built yet) puts fly.py build in
    # front; act() runs each command of a step once, so a retried launch never builds a second kit.
    build = [['python3', 'scripts/fly.py', 'build'] + base] if g.get('build') is True else []
    return build + [launch + (['--no-refuel'] if g.get('no_refuel', True) else [])]


def leo_spend(step, grant=None):
    """New money a step commits: the tender launch; for the beam $0 (kit, lifter and fuel paid) unless the approval
    asks for a build, then its "spend_usd" (default: the beam kit's preflight cost)."""
    g = grant if isinstance(grant, dict) else {}
    if step == 'beamed_energy' and g.get('build') is True:
        v = g.get('spend_usd')
        ok = isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0
        return float(v) if ok else float(preflight.COST_USD.get('beam', 190_000))
    return LEO_SPEND[step]


def granted(g, step, cost, tick=None):
    g = (g or {}).get(step)
    if not isinstance(g, dict) or cost > g.get('max_usd', 0):
        return False
    return tick is None or g.get('until_tick') is None or tick <= g['until_tick']


def leo_choice(snap, hist, state, grants_, score_tick, stopped):
    """Leo's rule (issue #5, 14:20 PT): the next unfired step of LEO_ORDER flies on the window alone. Needs only:
    the preflight window on our own reads (median risk over RISK_READS reads, debris, quiet ticks: preflight's
    thresholds), cash after the spend >= CASH_FLOOR, MIN_TICKS_LEFT before the score, the step's cooldown, a
    verified node and a standing approval. Returns (choice or None, step, why)"""
    tick, cash = snap['tick'], snap['whoami'].get('cash_usd', 0.0)
    fired = state.get('fired', {})
    step = None
    for st in LEO_ORDER:
        res = (fired.get(st) or {}).get('result')
        if res == 'ok':
            continue
        if st in fired and res != 'retry':   # running (crash mid-mission) or failed: a human looks, nothing re-fires
            return None, st, [f"{st} fired at tick {fired[st].get('tick')} with result {res!r}: needs a human (state.json)"]
        step = st
        break
    if step is None:
        return None, None, ['every step of the pair has flown']
    grant = (grants_ or {}).get(step) if isinstance((grants_ or {}).get(step), dict) else {}
    spend, why = leo_spend(step, grant), []
    if stopped:
        why.append('data/STOP')
    rows = [r['risk'][LEO_NODE] for r in hist.rows[-preflight.RISK_READS:] if LEO_NODE in r['risk']]
    if len(rows) < preflight.RISK_READS:
        why.append(f'{len(rows)} of {preflight.RISK_READS} reads of {LEO_NODE}')
    else:
        risks = sorted(100.0 if rk is None else rk for rk, _ in rows)
        med = (risks[len(risks) // 2 - 1] + risks[len(risks) // 2]) / 2 if len(risks) % 2 == 0 else risks[len(risks) // 2]
        debris = max(1e9 if d is None else d for _, d in rows)
        recent = [1e9 if r['risk'][LEO_NODE][1] is None else r['risk'][LEO_NODE][1]
                  for r in hist.rows if tick - r['tick'] <= preflight.QUIET_TICKS and LEO_NODE in r['risk']]
        if med > preflight.MAX_RISK_PCT:
            why.append(f'{LEO_NODE} median risk {med:.0f} % > {preflight.MAX_RISK_PCT:.0f} %')
        if debris > preflight.MAX_DEBRIS_T:
            why.append(f'{LEO_NODE} debris {debris:.1f} t > {preflight.MAX_DEBRIS_T} t')
        if any(b - a >= DEBRIS_JUMP_T for a, b in zip(recent, recent[1:])):
            why.append(f'{LEO_NODE} impact in the last {preflight.QUIET_TICKS} ticks')
    if cash - spend < CASH_FLOOR:
        why.append(f'cash after ${cash - spend:,.0f} < floor')
    if tick >= LAUNCH_CUTOFF_TICK:
        why.append(f'tick {tick} >= launch cutoff {LAUNCH_CUTOFF_TICK} (16:45 PT)')
    if LEO_NODE not in FLIGHT_NODES | set((grants_ or {}).get('flight_nodes', [])):
        why.append(f'no verified flight path to {LEO_NODE}')
    cooldown = grant.get('cooldown_ticks', COOLDOWN)
    if tick - state.get('last_paid', -10 ** 9) < cooldown:
        why.append(f'cooldown ({cooldown} ticks)')
    if not granted(grants_, step, spend, tick):
        why.append('no standing approval (approvals.json)')
    if why:
        return None, step, why
    return {'name': f"{step} to {LEO_NODE} (Leo's rule)", 'step': step, 'mission': mission_for(step, grant),
            'cash_usd': spend, 'spend_usd': spend, 'nev_delta_usd': None, 'leo_rule': True}, step, []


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


def decide(snap, hist, assets, state, score_tick=10_080, stopped=False, grants=None, leo_rule=False):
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
        n['window_open'] = hist_ok and risk <= best and debris <= pw.WINDOW_DEBRIS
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
        if edge <= MIN_EDGE:
            why.append(f"NEV edge {edge:+,} <= {MIN_EDGE:,} (after lifter book / tender launch)")
        if o.get('deploy_rule_usd_per_tick') is not None and o['deploy_rule_usd_per_tick'] <= 0:
            why.append(f"price under break-even ({o['deploy_rule_usd_per_tick']}/tick)")
        if cash - spend < CASH_FLOOR:
            why.append(f"cash after ${cash - spend:,.0f} < floor")
        if spend > MAX_SPEND_FRAC * cash:
            why.append(f"spend > {MAX_SPEND_FRAC:.0%} of cash")
        if mode != 'normal':
            why.append(f'mode {mode}' + (f' (drawdown {drawdown:.0%})' if mode == 'defend' else ''))
        if tick >= LAUNCH_CUTOFF_TICK:
            why.append(f'tick {tick} >= launch cutoff {LAUNCH_CUTOFF_TICK} (16:45 PT)')
        node = o['name'].split(' to ')[-1].split(' ')[0]
        if not nodes.get(node, {}).get('window_open', False):
            why.append(f'{node} outside its window')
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
            choice = choice or dict(o, step=res, mission=mission_for(res, (grants or {}).get(res)))
        blocked.append({'name': o['name'], 'nev': o['nev_delta_usd'], 'edge': edge, 'why': why})
    decision = {'tick': tick, 'mode': mode, 'action': 'hold' if not choice else 'propose',
                'choice': choice, 'top_blocked': blocked[:5]}
    if leo_rule:   # the appraisal gates above (NEV edge, deploy rule, spend share, drawdown) are advisory only
        choice, step, why = leo_choice(snap, hist, state, grants, score_tick, stopped)
        decision.update(action='propose' if choice else 'hold', choice=choice,
                        leo_rule={'next_step': step, 'why_not': why}, advisory=decision.pop('top_blocked'))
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
        if self.child is not None and (abs(floor - self.floor) > FLOOR_STEP or deploy != self.deploy):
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


LEO_BEAM_FLOOR = 75.0         # $/MWh: Leo's fixed guard floor for this flight when approvals.json has no "beam_floor"


def guard_inputs(policy, hist, assets, grants_, hold, stopped, leo_rule=False):
    """(beam floor, allow deploy) from the strategy: the floor at the node a beam asset is at (else leo_return)."""
    node = next((a.get('node_id') for a in assets if 'beam' in str(a.get('label', '')).lower()
                 and not str(a.get('node_id', '')).startswith('earth')), 'leo_return')
    n = policy['nodes'].get(node, {})
    risk = n.get('median_risk') if n.get('median_risk') is not None else n.get('risk_now')
    floor = beam_floor(risk, hist.hit_rate(node), tender=node in tenders_at(assets))
    human = grants_.get('beam_floor')
    if isinstance(human, (int, float)) and not isinstance(human, bool):   # a human's floor for this flight (approvals.json)
        floor = float(human)
    elif leo_rule:   # Leo's rule: never the live break-even floor (~$185 / $560), which would stow the beam at today's price
        floor = LEO_BEAM_FLOOR
    # Leo's rule has no drawdown gate: the pair's own launch costs must not flip the guard to no-deploy ('defend').
    deploy = (bool(grants_.get('deploy')) and not hold and not stopped
              and policy['mode'] in (('normal', 'defend') if leo_rule else ('normal',)))
    return floor, deploy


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
    return granted(grants(path), step, cost, tick)


def act(decision, state, auto_paid):
    import spacerace
    c = decision.get('choice')
    if not c or not c.get('mission'):
        return 'proposal only'
    ok_modes = ('normal', 'defend') if c.get('leo_rule') else ('normal',)   # Leo's rule has no drawdown gate
    if os.path.exists(STOP) or decision.get('mode') not in ok_modes:
        return 'proposal (data/STOP or mode %s)' % decision.get('mode')
    if spacerace.HOLD or not auto_paid or not approved(c['step'], c.get('spend_usd', c['cash_usd']), decision['tick']):
        return 'proposal (HOLD on, no --auto-paid, or no standing approval)'
    # Once only: a step that was fired (state.json survives restarts) never runs again, unless its only outcome was a
    # preflight refusal, where nothing was sent. 'running' here means a crash mid-mission: a human looks.
    before = state.setdefault('fired', {}).get(c['step'])
    if before and before.get('result') != 'retry':
        return 'proposal (%s already fired at tick %s: %s)' % (c['step'], before.get('tick'), before.get('result'))
    mission = [list(cmd) for cmd in c['mission']]
    if c['step'] == 'beamed_energy':
        site_id = grants()[c['step']].get('site_id', '')
        if not str(site_id).startswith('edge-'):
            return 'proposal (beam approval has no edge-* site_id)'
        site = str(grants()[c['step']].get('site') or 'beam_site_v1b')
        mission = [cmd + ['--site', site, '--site-id', site_id] for cmd in mission]
    state['last_paid'] = decision['tick']  # set before running: a crash mid-mission must not retry it next poll
    done = int((before or {}).get('done', 0))   # commands of this step that already exited 0 (a retry skips them)
    state['fired'][c['step']] = {'tick': decision['tick'], 'result': 'running', 'done': done}
    save_state(state)
    for i, cmd in enumerate(mission):
        if i < done:
            continue
        try:
            r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=900)
            code, err = r.returncode, (r.stderr or '') + (r.stdout or '')[-300:]
        except subprocess.TimeoutExpired:
            code, err = -1, 'timeout after 900 s'
        if code != 0:
            # Nothing left the pad: the scripts' own gate refused, a bind was not confirmed, or weather scrubbed it.
            refused = any(m in err for m in ('preflight FAILED', 'NOT launching', 'still scrubbed'))
            state['fired'][c['step']]['result'] = 'retry' if refused else 'failed'
            save_state(state)
            return f'stopped: {" ".join(cmd)} -> exit {code}: {err[-300:]}'
        state['fired'][c['step']]['done'] = i + 1
        save_state(state)
    state['fired'][c['step']]['result'] = 'ok'
    save_state(state)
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
    ap.add_argument('--leo-rule', action='store_true', help="Leo's rule: the pair (beam, then tender) flies on the "
                    'launch window alone; the NEV-edge and deploy-rule gates are logged as advisory')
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
            policy, decision = decide(snap, hist, assets, state, a.score_tick, os.path.exists(STOP), grants(), a.leo_rule)
            try:
                decision['zero_g_inputs_for_sale'] = inputs_for_sale(pw.get(client, '/v1/market/orderbook'))
            except Exception as e:  # watcher only
                decision['zero_g_inputs_for_sale'] = 'unknown: %r' % e
            decision['result'] = act(decision, state, a.auto_paid)
            if sup is not None:
                import spacerace
                floor, deploy = guard_inputs(policy, hist, assets, grants(), spacerace.HOLD, os.path.exists(STOP), a.leo_rule)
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
