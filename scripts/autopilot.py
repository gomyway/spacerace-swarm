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
Gates for any paid step (risk posture after tick 4900: break-even and infrastructure accepted, ruin never):
edge >= MIN_EDGE (0) or edge + infra_value_usd >= 0 (advisory only for the 'beam_pair' Leo ordered once it is approved);
worst-case loss (spend - 5 % of the new book) <= 20 % NEV; off-Earth book after the step <= 35 % NEV; cash after
spend >= CASH_FLOOR; spend <= MAX_SPEND_FRAC of cash; NEV drawdown from its peak < DRAWDOWN_STOP (else "defend");
Leo's launch window; one paid step per COOLDOWN ticks; a step recorded done in state.json never runs again.
Missions start with scripts/preflight.py (exit 1 stops before any paid build). zero-g / mining / RFP opportunities from
scripts/opportunities.py are listed in decision['proposals'] and never executed.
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
MIN_EDGE = 0                  # break-even accepted (risk posture after tick 4900); infra value may cover a deficit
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
MISSION_TIMEOUT_S = 1800      # G10: preflight + 8 scrubs + a 600 s arrival wait
MAX_LOSS_FRAC = 0.20          # ruin: worst-case loss of one step (spend - WRECK x new book) <= 20 % of NEV
MAX_BOOK_FRAC = 0.35          # ruin: off-Earth book at risk after the step <= 35 % of NEV
# Steps the flight scripts can run. Every paid build is preceded by its preflight (G1b), which exits 1 on FAIL, so act()
# stops before money moves. fly.py sends unless --dry; tender_mission.py needs --execute --ok. Never fly.py status.
STEPS = ('beamed_energy', 'tender', 'beam_pair')
COVERS = {'beam_pair': ('beam_pair', 'beamed_energy', 'tender')}   # a done pair also completes its parts
TENDER_SITE = 'compute_site_v2'  # tender_mission.py's default --site (edge-41631)
# ponytail: the tender kit's book is unknown (bought, not in RESOURCES); counted 0 in W and exposure.


def mission_cmds(step, node='leo_return', site_id=''):
    """Commands for a step, in Leo's order (beam first on zerog-lifter-1, then the tender on a new lifter-2)."""
    def pf(kit, site):
        return ['python3', 'scripts/preflight.py', '--kit', kit, '--dest', node, '--site', site]
    fly = ['--kit', 'beam', '--lifter', 'zerog-lifter-1', '--tag', AP_TAG, '--dest', node,
           '--site', 'beam_site_v1b', '--site-id', site_id]
    beam = [pf('beam', 'beam_site_v1b'), ['python3', 'scripts/fly.py', 'build'] + fly, ['python3', 'scripts/fly.py', 'launch'] + fly]
    tender = [pf('tender', TENDER_SITE), ['python3', 'scripts/tender_mission.py', '--execute', '--ok', '--build-lifter', '--dest', node]]
    return {'beamed_energy': beam, 'tender': tender, 'beam_pair': beam + tender}.get(step)


def guard_kits(step, node, site_id):
    """G7: guard_v2 arg pairs for the kits a finished step put in orbit."""
    out = []
    if step in ('beamed_energy', 'beam_pair'):
        out.append(['--kit', 'beam-kit-%s:%s:%s:1.0:beam-%s' % (AP_TAG, node, site_id, AP_TAG)])
    if step in ('tender', 'beam_pair'):
        out.append(['--tender-parts-t', '1.6'])
    return out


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


def proposals(snap, orderbook):
    """Zero-g / mining / RFP opportunities from scripts/opportunities.py: listed for a human, never executed."""
    try:
        from opportunities import opportunities
        out = opportunities(snap, orderbook or {}, snap.get('rfps', []))
    except ImportError:
        return []
    except Exception as e:  # a broken scanner must not stop the loop
        return [{'kind': 'error', 'title': 'opportunities failed', 'why': repr(e), 'action': 'propose'}]
    return [dict(p, action='propose') for p in out or [] if isinstance(p, dict)]


def decide(snap, hist, assets, state, score_tick=10_080, stopped=False, grants=None, orderbook=None):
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
    done = state.get('missions', {})
    off_earth = snap['whoami'].get('physical_off_earth_assets_value', 0.0) or 0.0
    for o in pw.appraisals(snap, hist, assets):
        if not o['feasible'] or o['nev_delta_usd'] is None:
            continue
        why = []
        needs_tender = 'needs a tender launch first' in o['name']
        res = o['name'].split(' to ')[0]
        node = o['name'].split(' to ')[-1].split(' ')[0]
        step = ('beam_pair' if res == 'beamed_energy' else 'tender') if needs_tender else res
        edge = o['nev_delta_usd'] - (LIFTER_BOOK if '(lifter paid)' in o['name'] else 0) - (TENDER_LAUNCH if needs_tender else 0)
        spend = o['cash_usd'] + (TENDER_LAUNCH if needs_tender else 0)
        infra = o.get('infra_value_usd') or 0.0
        book = pw.RESOURCES.get(res, {}).get('kit', 0) * pw.APPRAISE
        loss = spend - pw.WRECK * book
        o = dict(o, edge_usd=edge, spend_usd=spend, worst_loss_usd=round(loss), book_after_usd=round(off_earth + book))
        advisory = []  # reported, not gates
        if not (edge >= MIN_EDGE or (infra > 0 and edge + infra >= 0)):
            msg = f"NEV edge {edge:+,} < {MIN_EDGE:,}" + (f" even with infra value {infra:+,.0f}" if infra else '')
            # Leo's tiebreak: the beam pair he ordered flies on the window alone once he has approved it.
            if step == 'beam_pair' and grant_ok((grants or {}).get('beam_pair'), spend, tick):
                advisory.append(msg + ' (beam pair approved: Leo\'s tiebreak)')
            else:
                why.append(msg)
        if o.get('deploy_rule_usd_per_tick') is not None and o['deploy_rule_usd_per_tick'] <= 0:
            advisory.append(f"price under break-even ({o['deploy_rule_usd_per_tick']}/tick): guard may not deploy "
                            f"unless approvals.json sets beam_floor")
        if loss > MAX_LOSS_FRAC * nev:
            why.append(f"worst-case loss ${loss:,.0f} > {MAX_LOSS_FRAC:.0%} of NEV")
        if off_earth + book > MAX_BOOK_FRAC * nev:
            why.append(f"off-Earth book after the step ${off_earth + book:,.0f} > {MAX_BOOK_FRAC:.0%} of NEV")
        if cash - spend < CASH_FLOOR:
            why.append(f"cash after ${cash - spend:,.0f} < floor")
        if spend > MAX_SPEND_FRAC * cash:
            why.append(f"spend > {MAX_SPEND_FRAC:.0%} of cash")
        if mode != 'normal':
            why.append(f'mode {mode}' + (f' (drawdown {drawdown:.0%})' if mode == 'defend' else ''))
        if left < MIN_TICKS_LEFT:
            why.append(f'{left} ticks to the score < {MIN_TICKS_LEFT}')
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
        if step == 'beam_pair' and '(lifter paid)' not in o['name']:
            why.append('the beam pair flies on zerog-lifter-1, which is not on the pad')
        if done.get(step):
            why.append(f'step {step} already {done[step]} (never re-run; clear state.json missions to redo)')
        if step == 'tender' and needs_tender:
            why.append('tender first')
            if not why[:-1]:
                choice = choice or dict(o, step='tender', mission=mission_cmds('tender', node))
        if not why:
            choice = choice or dict(o, step=step, mission=mission_cmds(step, node))
        if not why and advisory and choice is not None and choice['name'] == o['name']:
            choice['advisory'] = advisory
        blocked.append({'name': o['name'], 'step': step, 'nev': o['nev_delta_usd'], 'edge': edge, 'infra': infra,
                        'worst_loss': round(loss), 'why': why, 'advisory': advisory})
    decision = {'tick': tick, 'mode': mode, 'action': 'hold' if not choice else 'propose',
                'choice': choice, 'top_blocked': blocked[:5], 'proposals': proposals(snap, orderbook)}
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

    def add(self, pairs):
        """G7: new kit args after a mission; stop the child once so the next step() restarts it with them."""
        new = [x for p in pairs if not any(self.extra[i:i + len(p)] == list(p) for i in range(len(self.extra))) for x in p]
        if new:
            self.extra += new
            self._stop()
        return bool(new)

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


def grant_ok(g, cost, tick=None):
    """A standing approval covers this spend and has not expired."""
    if not isinstance(g, dict) or cost > g.get('max_usd', 0):
        return False
    return tick is None or g.get('until_tick') is None or tick <= g['until_tick']


def approved(step, cost, tick=None, path=None):
    return grant_ok(grants(path).get(step), cost, tick)


def act(decision, state, auto_paid, grants_=None):
    import spacerace
    c = decision.get('choice')
    if not c or c.get('step') not in STEPS:
        return 'proposal only'
    if os.path.exists(STOP) or decision.get('mode') != 'normal':
        return 'proposal (data/STOP or mode %s)' % decision.get('mode')
    spend = c.get('spend_usd', c['cash_usd'])
    g = grants() if grants_ is None else grants_
    if spacerace.HOLD or not auto_paid or not grant_ok(g.get(c['step']), spend, decision['tick']):
        return 'proposal (HOLD on, no --auto-paid, or no standing approval)'
    if state.get('missions', {}).get(c['step']) or state.get('mission_unknown'):
        return 'proposal (step already run or last mission unknown)'
    node = c['name'].split(' to ')[-1].split(' ')[0]
    site_id = str(g[c['step']].get('site_id', ''))
    if c['step'] != 'tender' and not site_id.startswith('edge-'):
        return 'proposal (beam approval has no edge-* site_id)'
    mission = mission_cmds(c['step'], node, site_id)
    state['last_paid'] = decision['tick']  # set before running: a crash mid-mission must not retry it next poll
    # G1: an approved spend lowers NEV at once (cash out, kit on the pad is not off-Earth value). Lower the peak by it,
    # so our own mission does not trip 'defend'; the peak rises again when the asset counts in orbit.
    state['peak'] = state.get('peak', 0.0) - spend
    save_state(state)
    paid = False  # has a paid command run? Before that, a stop costs nothing and the step may run again later
    for cmd in mission:
        pays, why = 'preflight.py' not in cmd[1], None
        if os.path.exists(STOP):  # G9e: STOP is checked between commands, not only between polls
            pays, why = False, 'data/STOP before ' + ' '.join(cmd)
        else:
            try:
                r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=MISSION_TIMEOUT_S)
                if r.returncode != 0:
                    why = f'exit {r.returncode}: ' + ' '.join(cmd) + ': ' + (r.stderr or '')[-300:]
            except subprocess.TimeoutExpired:
                why = 'timeout: ' + ' '.join(cmd)
        if why and not (paid or pays):
            state['peak'] += spend   # nothing was bought: undo G1
            save_state(state)
            return 'stopped before any paid command (%s); may run again after cooldown' % why
        if why:
            state['mission_unknown'] = why  # never retried automatically: check receipts
            save_state(state)
            return 'UNKNOWN, check receipts: ' + why
        paid = paid or pays
    state.setdefault('missions', {}).update({s: 'done' for s in COVERS.get(c['step'], (c['step'],))})
    kits = state.setdefault('guard_kits', [])
    kits += [k for k in guard_kits(c['step'], node, site_id) if k not in kits]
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
            try:
                book, inputs = pw.get(client, '/v1/market/orderbook'), None
                inputs = inputs_for_sale(book)
            except Exception as e:  # watcher only
                book, inputs = None, 'unknown: %r' % e
            policy, decision = decide(snap, hist, assets, state, a.score_tick, os.path.exists(STOP), grants(), book)
            decision['zero_g_inputs_for_sale'] = inputs
            decision['result'] = act(decision, state, a.auto_paid)
            if sup is not None:
                import spacerace
                if sup.add(state.get('guard_kits', [])):  # G7: the kits a mission put up reach the guard
                    decision['guard_kits'] = sup.extra
                floor, deploy = guard_inputs(policy, hist, assets, grants(), spacerace.HOLD, os.path.exists(STOP))
                decision['guard'] = sup.step(floor, deploy)
            save_state(state)
            with open(os.path.join(OUT, 'heartbeat'), 'w') as f:
                f.write('%d %d\n' % (snap['tick'], int(time.time())))
            now = {'mode': decision['mode'], 'action': decision['action'],
                   'choice': (decision.get('choice') or {}).get('name'), 'inputs': decision['zero_g_inputs_for_sale'],
                   'open': sorted(k for k, n in policy['nodes'].items() if n['window_open']),
                   'proposals': sorted(str(p.get('title')) for p in decision['proposals'])}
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
