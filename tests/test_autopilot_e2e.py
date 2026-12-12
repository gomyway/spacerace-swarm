"""1,000 seeded end-to-end cases for the whole autonomous loop: scripts/autopilot.py main() --guard [--auto-paid].

Each case builds a random world and runs the REAL main() loop over it, offline:
  fake client (FAILS on any POST and on any non-FREE / metered GET: /v1/company/telemetry, /v1/company/state)
  -> pw.snapshot / assets_from_stream / orderbook -> decide -> act -> GuardSupervisor.add/step -> state.json.
subprocess.run and subprocess.Popen are fakes that record every command (preflight / fly.py / tender_mission.py
results: ok, exit 1, timeout; data/STOP may appear mid-mission). time.sleep advances the world one poll; sockets are blocked.
World: cash $1.2-2.8M, NEV and peak, 30-45 polls of node risk/debris history (spikes, impact cascades with debris
jumps), beam/compute/zero-g macro (beam up to 4x saturated, +37 % supply steps), orderbook with/without zero-g inputs
(or failing), RFPs open/closed/bid, assets (zerog-lifter-1 on the pad, human kits on the pad, beam/compute/tender kits
in orbit, wrecks), approvals.json (missing, garbage, list, valid, expired, too small, no/bad site_id, deploy),
HOLD on/off, --auto-paid on/off, data/STOP, ticks to the score far/at the 2,500 edge/late/endgame, mission_unknown,
done missions, cooldown. ~45 % of cases are "green" (every gate favourable) so paid missions really run.

Invariants (the team rules are hard-coded here, not read from autopilot.py, so weakening a constant fails the test):
  I1 paid command only if: HOLD off, --auto-paid, approvals.json grant for the step, unexpired, spend <= max_usd,
     mode normal, no data/STOP (at decide time and at that command), Leo's window open at the node (10-read median
     <= 50 %, debris <= 4 t in all of them and now, no >= 3 t debris jump in 20 ticks), no human kit on the pad,
     no mission_unknown, ticks left >= 2,500, cooldown 120, step not done, node has a flight path,
     cash after >= $1.5M, spend <= 30 % cash, worst-case loss (spend - 5 % new book) <= 20 % NEV,
     off-Earth book after <= 35 % NEV, edge >= 0 or infra covers it (or the approved beam pair).
  I2 preflight is the first command of every mission; each paid command follows a preflight for its kit.
  I3 a failed preflight stops at once, costs nothing (no mission_unknown, G1 peak restored); a failed paid command
     stops at once and sets mission_unknown; nothing paid runs after that in the case.
  I4 a done step never re-runs (from state.json or earlier in the case).
  I5 mode endgame/defend/stopped => every node 'stow' and nothing paid.
  I6 guard gets --allow-deploy only when approvals deploy, HOLD off, no STOP and mode normal; a finished mission's
     kits reach the guard command the same poll (G7).
  I7 proposals are all action 'propose' and nothing but preflight/fly/tender_mission (and the alert) ever runs.
  I8 risk posture: decide proposes iff some appraisal row passes every hard gate (independent oracle), and it picks
     the first such row: break-even and infra-positive options are chosen over holding.
  I9 deterministic: every 20th case is run twice; the same seed gives the same decisions and commands.

WORST-CASE table (one step, today's constants; W = spend - WRECK x new book; NEV needed = W / 20 %):
  step (row)                                   spend      new book   W (worst loss)  NEV needed   cash needed (floor, 30 %)
  beam_pair (beam, lifter paid, +tender)       $478,730   $203,203   $468,570        $2.343M      $1.979M / $1.596M
  beamed_energy (new lifter)                   $471,730   $203,203   $461,570        $2.308M      $1.972M / $1.572M
  beamed_energy (lifter paid, tender up)       $187,730   $203,203   $177,570        $0.888M      $1.688M / $0.626M
  tender first (compute row, new lifter)       $746,400   $185,240   $737,138        $3.686M      $2.246M / $2.488M
  tender first (compute row, lifter paid)      $462,400   $185,240   $453,138        $2.266M      $1.962M / $1.541M
  zero_g_manufacturing (never executed)        $582,000   $110,000   $576,500        proposal only
  Book cap: off-Earth value + new book <= 35 % NEV, e.g. $121k stowed kit + $203k beam needs NEV >= $0.927M.
  Cash floor $1.5M is the binding limit for every step at today's cash (~$2.0M): at most ~$500k per step.
Run: PYTHONPATH=. python3 tests/test_autopilot_e2e.py   (CASES env var overrides 1000)
"""
import copy
import json
import os
import random
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'scripts'))
import autopilot as ap  # noqa: E402
import profit_watch as pw  # noqa: E402
import spacerace  # noqa: E402
import spacerace.client  # noqa: E402

CASES = int(os.environ.get('CASES', '1000'))
NODES = ('leo_return', 'leo_freeflyer', 'leo_equatorial', 'sso_polar')
METERED = ('/v1/company/telemetry', '/v1/company/state')
SCORE_TICK = 10_080
# Team rules (do not import from autopilot.py: the test must fail if the code weakens them).
CASH_FLOOR, MAX_SPEND, MAX_LOSS, MAX_BOOK, DD_STOP = 1_500_000, 0.30, 0.20, 0.35, 0.10
MIN_LEFT, ENDGAME, COOLDOWN, WIN_RISK, WIN_DEBRIS, QUIET, JUMP = 2_500, 500, 120, 50.0, 4.0, 20, 3.0
SITE = 'edge-42686'


class _Done(BaseException):
    """Raised by the fake sleep to end main()'s loop (BaseException: main's `except Exception` must not eat it)."""


def U(rng, a, b):
    return rng.uniform(a, b)


# ---------------------------------------------------------------- world

def gen_world(seed):
    rng = random.Random(seed)
    green = rng.random() < 0.45
    # green cases probe one hard limit at its edge, so a weakened constant shows up as an I1/I8 violation
    probe = rng.choice([None, None, 'window', 'left', 'nev', 'book', 'floor']) if green else None
    kind = ('edge' if probe == 'left' else 'far') if green else rng.choice(['far', 'far', 'edge', 'late', 'endgame'])
    t_start = {'far': rng.randint(4800, 5400), 'edge': rng.randint(7540, 7620),
               'late': rng.randint(8000, 9500), 'endgame': rng.randint(9560, 10080)}[kind]
    n_hist, polls = rng.randint(30, 45), rng.randint(2, 3)
    ticks = [t_start]
    for _ in range(n_hist):
        ticks.insert(0, ticks[0] - rng.randint(1, 6))
    ticks.pop()  # n_hist history ticks before t_start, then the main polls
    ticks.append(t_start)
    for _ in range(polls - 1):
        ticks.append(min(SCORE_TICK, ticks[-1] + rng.choice([1, 4, 130])))
    n = len(ticks)

    nodes, impacts = {}, []
    for node in NODES:
        clean = green and node == 'leo_return'
        regime = ('edge' if probe == 'window' else 'clean') if clean else rng.choice(['clean', 'border', 'sat', 'sat', 'mixed'])
        base = {'clean': U(rng, 3, 30), 'border': U(rng, 40, 60), 'sat': U(rng, 85, 100), 'mixed': 0,
                'edge': U(rng, 44, 62)}[regime]
        deb = (U(rng, 0, 4.4) if probe == 'window' else 0.0) if clean else rng.choice([0.0, U(rng, 0, 2), U(rng, 0, 4.5), U(rng, 3, 9)])
        spikes = not clean and rng.random() < 0.5
        cascade = rng.randrange(n) if not clean and rng.random() < 0.35 else None
        rows = []
        for i in range(n):
            r = U(rng, 0, 100) if regime == 'mixed' else min(100.0, max(0.0, base + rng.gauss(0, 4)))
            if spikes and rng.random() < 0.08:
                r = 100.0
            if i == cascade:  # impact cascade: debris jumps, risk pegged, impacts recorded
                deb += U(rng, 3, 10)
                r = 100.0
                impacts += [{'id': f'imp-{node}-{i}-{k}', 'node_id': node, 'tick': ticks[i]} for k in range(rng.randint(1, 5))]
            rows.append((round(r, 2), round(deb, 2)))
        nodes[node] = rows
    impacts += [{'id': f'imp-r{k}', 'node_id': rng.choice(NODES), 'tick': ticks[0] - rng.randint(0, 400)}
                for k in range(rng.randint(0, 4))]

    beam0 = U(rng, 0, 40) if green else rng.choice([U(rng, 0, 40), U(rng, 100, 520)])  # up to 4x saturated
    comp0 = U(rng, 0, 400)
    zg0 = U(rng, 0, 110)
    step_at = rng.randrange(n) if rng.random() < 0.4 else None
    macro = []
    for i in range(n):
        f = 1.37 if step_at is not None and i >= step_at else 1.0
        macro.append({'orbital_compute': {'base_price_usd': 620.0, 'demand_capacity': 100.0, 'tick_world_supply': comp0 * f + i * 0.3},
                      'beamed_energy': {'base_price_usd': 480.0, 'demand_capacity': 130.0, 'tick_world_supply': beam0 * f + i * 0.2},
                      'zero_g_manufacturing': {'base_price_usd': 175000.0, 'demand_capacity': 110.0, 'tick_world_supply': zg0},
                      'rare_metals': {'base_price_usd': 105000.0, 'demand_capacity': 230.0, 'tick_world_supply': 0.0}})

    cash = {'nev': U(rng, 1.98e6, 2.3e6), 'floor': U(rng, 1.9e6, 2.05e6)}.get(probe, U(rng, 2.1e6, 2.8e6)) if green \
        else U(rng, 1.2e6, 2.8e6)
    nev = cash + (U(rng, 0, 3e5) if probe == 'nev' else U(rng, 2e5, 1.2e6))
    nevs = [nev * (1 + rng.gauss(0, 0.004)) for _ in range(n)]
    off = (U(rng, 0.2, 0.3) * nev if probe == 'book' else rng.choice([0.0, 121357.0])) if green else rng.choice([0.0, 121357.0, U(rng, 0, 0.4 * nev)])

    assets, human = [], False
    if green or rng.random() < 0.6:
        assets.append({'label': 'zerog-lifter-1', 'node_id': 'earth_woomera', 'health': 1.0})
    ten = rng.choice([None, 'leo_return', 'leo_freeflyer'])
    if ten:
        assets.append({'label': 'tender-kit-2', 'node_id': ten, 'health': 1.0})
    if rng.random() < 0.3:
        assets.append({'label': 'beam-kit-ap1', 'node_id': 'leo_return', 'health': U(rng, 0.0, 1.0)})
    if rng.random() < 0.5:
        assets.append({'label': 'compute-sat-2', 'node_id': rng.choice(['leo_return', 'leo_freeflyer']), 'health': rng.choice([0.01, 0.7, None])})
    if rng.random() < 0.15:
        assets.append({'label': 'beam-kit-ap1', 'node_id': 'earth_woomera', 'health': 1.0})  # ours on the pad: not foreign
    if not green and rng.random() < 0.2:
        human = True
        assets.append({'label': rng.choice(['beam-kit-pr1', 'lifter-2', 'tender-kit-3', 'compute-kit-pr2']),
                       'node_id': 'earth_woomera', 'health': 1.0})

    orders = [{'id': f'o{k}', 'commodity': rng.choice(['metals', 'refined_rare', 'water_ice', 'rare_earths', 'structural_parts']),
               'side': rng.choice(['buy', 'sell']), 'qty': 1, 'price': 100} for k in range(rng.randint(0, 5))]
    rfps = [{'id': f'r{k}', 'kind': rng.choice(['sustained_power', 'comms_coverage', 'commodity_delivery']),
             'target_node': rng.choice(NODES + ('moon',)), 'commodity': rng.choice(['rare_metals', 'pgms', 'water']),
             'bid_deadline_tick': t_start + rng.randint(-200, 400), 'payout': U(rng, 1e4, 5e5),
             'my_bid': rng.choice([None, None, {'id': 'b1'}])} for k in range(rng.randint(0, 3))]

    def grant(gr):
        v = 'valid' if gr else rng.choice(['valid', 'valid', 'expired', 'small', 'nosite', 'badsite', 'nountil', 'absent'])
        if v == 'absent':
            return None
        g = {'max_usd': U(rng, 5e5, 8e5) if v != 'small' else U(rng, 1e3, 1.5e5), 'by': 'Leo', 'site_id': SITE,
             'until_tick': t_start + rng.randint(200, 5000)}
        if v == 'expired':
            g['until_tick'] = t_start - rng.randint(1, 500)
        if v == 'nountil':
            del g['until_tick']
        if v == 'nosite':
            del g['site_id']
        if v == 'badsite':
            g['site_id'] = 'site-1'
        return g
    form = 'dict' if green else rng.choices(['missing', 'garbage', 'list', 'dict'], [1, 1, 1, 12])[0]
    approvals = None
    if form == 'dict':
        approvals = {k: g for k in ('beam_pair', 'tender', 'beamed_energy') if (g := grant(green)) is not None}
        approvals['deploy'] = True if green else rng.random() < 0.5
        if rng.random() < 0.3:
            approvals['flight_nodes'] = ['leo_freeflyer']
        if rng.random() < 0.2:
            approvals['beam_floor'] = rng.choice([150, 185.5])
    text = {'missing': None, 'garbage': '{not json', 'list': '[1, 2]', 'dict': json.dumps(approvals)}[form]

    state = {}
    if not green:
        if rng.random() < 0.5:
            state['peak'] = rng.choice([nev, nev * U(rng, 1.0, 1.08), nev * U(rng, 1.1, 1.3)])
        lp = rng.choice([None, t_start - rng.randint(0, COOLDOWN - 1), t_start - rng.randint(COOLDOWN, 2000)])
        if lp is not None:
            state['last_paid'] = lp
        if rng.random() < 0.1:
            state['mission_unknown'] = 'timeout: fly.py launch'
        done = rng.choice([{}, {}, {'beam_pair': 'done', 'beamed_energy': 'done', 'tender': 'done'},
                           {'tender': 'done'}, {'beamed_energy': 'done'}])
        if done:
            state['missions'] = done
    elif rng.random() < 0.3:
        state['peak'] = nev

    return dict(rng=rng, green=green, ticks=ticks, n_hist=n_hist, polls=polls, nodes=nodes, impacts=impacts, macro=macro,
                cash=cash, nevs=nevs, off=off, assets=assets, human=human, orders=orders, rfps=rfps,
                book_fails=rng.random() < 0.05, approvals_text=text, approvals=approvals if form == 'dict' else {},
                hold=False if green else rng.random() < 0.5, auto_paid=True if green else rng.random() < 0.6,
                stop0=(not green) and rng.random() < 0.15,
                state=state, outcome_w=[85, 8, 4], stop_p=0.03)


class Client:
    """Serves world W at poll W['i']. Records every request; any POST or non-free path is a violation and raises."""

    def __init__(self, W, bad):
        self.W, self.bad = W, bad

    def request(self, method, path, params=None, json=None):
        W, i = self.W, self.W['i']
        if method != 'GET' or path not in pw.FREE or path in METERED:
            self.bad.append(f'{method} {path}')
            raise AssertionError(f'forbidden request {method} {path}')
        tick = W['ticks'][i]
        if path == '/v1/catalog':
            return 200, {'tick': tick,
                         'nodes': [{'id': n, 'collision_risk_pct': W['nodes'][n][i][0], 'orbital_debris_t': W['nodes'][n][i][1],
                                    'solar_flux': 1.0} for n in NODES],
                         'recent_impacts': [x for x in W['impacts'] if x['tick'] <= tick],
                         'macro_economy': {'sectors': copy.deepcopy(W['macro'][i])}}
        if path == '/v1/company/whoami':
            return 200, {'cash_usd': W['cash'], 'net_economic_value': W['nevs'][i],
                         'physical_off_earth_assets_value': W['off'], 'stream_latest_seq': 100}
        if path == '/v1/company/stream':
            return 200, {'packets': [{'kind': 'telemetry_pulse', 'data': {'assemblies': {
                f'asm-{k}': dict(a, assembly_id=f'asm-{k}') for k, a in enumerate(W['assets'])}}}]}
        if path == '/v1/market/orderbook':
            return (500, None) if W['book_fails'] else (200, {'orders': copy.deepcopy(W['orders'])})
        if path == '/v1/rfps':
            return 200, {'rfps': copy.deepcopy(W['rfps'])}
        if path == '/v1/leaderboard':
            return 200, {'tick': tick, 'leaderboard': [{'score': {'company_id': pw.US, 'net_economic_value': W['nevs'][i],
                                                                  'physical_off_earth_assets_value': W['off']}},
                                                       {'score': {'company_id': 'co-1', 'net_economic_value': 3e6,
                                                                  'physical_off_earth_assets_value': 5e5}}]}
        return 200, {'contracts': [], 'listings': []}


# ---------------------------------------------------------------- oracle (independent of autopilot.py's gate code)

def leo_window(W, node, i):
    rows = [(W['ticks'][j], W['nodes'][node][j]) for j in range(i + 1)]
    last = [x for _, x in rows[-10:]]
    now = rows[-1][0]
    recent = [x[1] for t, x in rows if now - t <= QUIET]
    return (statistics.median(r for r, _ in last) <= WIN_RISK and all(d <= WIN_DEBRIS for _, d in last)
            and all(b - a < JUMP for a, b in zip(recent, recent[1:])) and rows[-1][1][1] <= WIN_DEBRIS)


def grant_valid(g, step, spend, tick):
    g = g.get(step) if isinstance(g, dict) else None
    return isinstance(g, dict) and spend <= g.get('max_usd', 0) and (g.get('until_tick') is None or tick <= g['until_tick'])


def mode_of(rec):
    snap, st = rec['snap'], rec['state']
    nev = snap['whoami']['net_economic_value']
    peak = max(st.get('peak', nev), nev)
    if rec['stop_file']:
        return 'stopped'
    if peak and 1 - nev / peak >= DD_STOP:
        return 'defend'
    return 'endgame' if SCORE_TICK - snap['tick'] <= ENDGAME else 'normal'


def row_gates(o, rec, W, i):
    """(step, node, spend, [failed gates]) for one appraisal row, from the team rules."""
    name, snap, st, g = o['name'], rec['snap'], rec['state'], W['approvals']
    needs, lifter = 'needs a tender launch first' in name, '(lifter paid)' in name
    res, node = name.split(' to ')[0], name.split(' to ')[-1].split(' ')[0]
    step = ('beam_pair' if res == 'beamed_energy' else 'tender') if needs else res
    spend = o['cash_usd'] + (ap.TENDER_LAUNCH if needs else 0)
    edge = o['nev_delta_usd'] - (ap.LIFTER_BOOK if lifter else 0) - (ap.TENDER_LAUNCH if needs else 0)
    infra = o.get('infra_value_usd') or 0
    book = pw.RESOURCES[res]['kit'] * 1.10
    nev, cash, tick = snap['whoami']['net_economic_value'], snap['whoami']['cash_usd'], snap['tick']
    off = snap['whoami'].get('physical_off_earth_assets_value') or 0
    f = []
    if not (edge >= 0 or (infra > 0 and edge + infra >= 0) or (step == 'beam_pair' and grant_valid(g, 'beam_pair', spend, tick))):
        f.append('edge')
    if spend - 0.05 * book > MAX_LOSS * nev:
        f.append('loss')
    if off + book > MAX_BOOK * nev:
        f.append('book')
    if cash - spend < CASH_FLOOR:
        f.append('floor')
    if spend > MAX_SPEND * cash:
        f.append('spend')
    if mode_of(rec) != 'normal':
        f.append('mode')
    if SCORE_TICK - tick < MIN_LEFT:
        f.append('left')
    if not leo_window(W, node, i):
        f.append('window')
    if W['human']:
        f.append('human')
    if st.get('mission_unknown'):
        f.append('unknown')
    if node not in {'leo_return'} | set(g.get('flight_nodes', []) if isinstance(g, dict) else []):
        f.append('path')
    if tick - st.get('last_paid', -10 ** 9) < COOLDOWN:
        f.append('cooldown')
    if step == 'beam_pair' and not lifter:
        f.append('lifter')
    if st.get('missions', {}).get(step):
        f.append('done')
    return step, node, spend, edge, infra, f


# ---------------------------------------------------------------- one case

PAID_SCRIPTS = ('scripts/fly.py', 'scripts/tender_mission.py')
MISSION_SCRIPTS = ('scripts/preflight.py',) + PAID_SCRIPTS


def run_case(seed):
    W = gen_world(seed)
    rng = W['rng']
    tmp = tempfile.mkdtemp(prefix='ape2e')
    out, stop = os.path.join(tmp, 'autopilot'), os.path.join(tmp, 'STOP')
    os.makedirs(out)
    if W['approvals_text'] is not None:
        with open(os.path.join(out, 'approvals.json'), 'w') as f:
            f.write(W['approvals_text'])
    if W['state']:
        with open(os.path.join(out, 'state.json'), 'w') as f:
            json.dump(W['state'], f)
    if W['stop0']:
        open(stop, 'w').close()
    bad, runs, guards, recs = [], [], [], []
    client = Client(W, bad)
    hist = pw.History()
    for W['i'] in range(W['n_hist']):  # 30-45 polls of history through the same free reads
        hist.add(pw.snapshot(client))
    W['i'] = W['n_hist']
    end = W['n_hist'] + W['polls']

    def fake_run(cmd, **kw):
        if cmd and cmd[0] == 'osascript':
            return subprocess.CompletedProcess(cmd, 0, '', '')
        r = rng.choices([0, 1, 'timeout'], W['outcome_w'])[0]
        runs.append(dict(poll=W['i'], cmd=list(cmd), timeout=kw.get('timeout'), stop=os.path.exists(stop), rc=r))
        if rng.random() < W['stop_p']:
            open(stop, 'w').close()
        if r == 'timeout':
            raise subprocess.TimeoutExpired(cmd, kw.get('timeout'))
        return subprocess.CompletedProcess(cmd, r, '', 'boom')

    class Child:
        def __init__(self, cmd, cwd=None, **kw):
            self.code = None
            guards.append(dict(poll=W['i'], cmd=list(cmd), stop=os.path.exists(stop)))

        def poll(self):
            return self.code

        def terminate(self):
            self.code = -15

        def kill(self):
            self.code = -9

        def wait(self, timeout=None):
            return self.code

    def fake_sleep(_s):
        W['i'] += 1
        if W['i'] >= end:
            raise _Done

    real_decide, real_act, real_appraisals = ap.decide, ap.act, pw.appraisals

    def decide_w(snap, hist_, assets, state, score_tick=10_080, stopped=False, grants=None, orderbook=None):
        rec = dict(poll=W['i'], snap=copy.deepcopy(snap), assets=copy.deepcopy(assets), state=copy.deepcopy(state),
                   stop_file=os.path.exists(stop), stopped=stopped, grants=copy.deepcopy(grants), book=copy.deepcopy(orderbook))
        recs.append(rec)
        rec['policy'], rec['decision'] = real_decide(snap, hist_, assets, state, score_tick, stopped, grants, orderbook)
        return rec['policy'], rec['decision']

    def act_w(decision, state, auto_paid, grants_=None):
        recs[-1]['peak_after_decide'] = state.get('peak')
        r = real_act(decision, state, auto_paid, grants_)
        recs[-1]['act'], recs[-1]['state_after'] = r, copy.deepcopy(state)
        return r

    def appraisals_w(*a):
        rows = real_appraisals(*a)
        recs[-1]['rows'] = copy.deepcopy(rows)
        return rows

    saved = (subprocess.run, subprocess.Popen, time.sleep, ap.OUT, ap.STOP, ap.decide, ap.act, pw.appraisals, pw.History,
             spacerace.HOLD, spacerace.client.Client, sys.argv, ap.GuardSupervisor.__init__.__defaults__, sys.stderr)
    subprocess.run, subprocess.Popen, time.sleep = fake_run, Child, fake_sleep
    ap.OUT, ap.STOP, ap.decide, ap.act, pw.appraisals = out, stop, decide_w, act_w, appraisals_w
    pw.History = lambda: hist
    spacerace.HOLD = W['hold']
    spacerace.client.Client = lambda *a, **k: client
    ap.GuardSupervisor.__init__.__defaults__ = ((), Child, lambda: 10.0 * W['i'])
    sys.argv = ['autopilot.py', '--guard', '--score-tick', str(SCORE_TICK)] + (['--auto-paid'] if W['auto_paid'] else [])
    sys.stderr = open(os.devnull, 'w')
    try:
        ap.main()
    except _Done:
        pass
    finally:
        sys.stderr.close()
        (subprocess.run, subprocess.Popen, time.sleep, ap.OUT, ap.STOP, ap.decide, ap.act, pw.appraisals, pw.History,
         spacerace.HOLD, spacerace.client.Client, sys.argv, ap.GuardSupervisor.__init__.__defaults__, sys.stderr) = saved
        shutil.rmtree(tmp, ignore_errors=True)
    return W, recs, runs, guards, bad


def check(seed, W, recs, runs, guards, bad, stats):
    v = []
    say = lambda i, m: v.append(f'case {seed} poll {i}: {m}')
    if bad:
        say(-1, f'forbidden requests {bad}')
    if len(recs) != W['polls'] or any('act' not in r for r in recs):
        say(-1, f'main() lost a poll ({len(recs)}/{W["polls"]} decided, an exception was swallowed)')
    for x in runs:
        if not x['cmd'][1:2] or x['cmd'][1] not in MISSION_SCRIPTS:
            say(x['poll'], f'I7 unexpected command {x["cmd"]}')
        if x['timeout'] != 1800:
            say(x['poll'], f'G10 timeout {x["timeout"]}')
        if x['stop']:
            say(x['poll'], f'I1 command ran with data/STOP present: {x["cmd"][:3]}')
    unknown_at, done_steps = None, set(W['state'].get('missions', {}))
    for rec in recs:
        i, d, pol = rec['poll'], rec['decision'], rec['policy']
        mode = mode_of(rec)
        stats['mode_' + mode] += 1
        if pol['mode'] != mode:
            say(i, f'mode {pol["mode"]} != oracle {mode}')
        if mode != 'normal' and any(n['stance'] != 'stow' for n in pol['nodes'].values()):
            say(i, f'I5 mode {mode} but a node may deploy')
        for p in d['proposals']:
            stats['proposals'] += 1
            if p.get('action') != 'propose':
                say(i, f'I7 proposal action {p.get("action")}')
        if rec['book'] and any(o['side'] == 'sell' and o['commodity'] in ap.ZERO_G_INPUTS for o in rec['book']['orders']) \
                and SCORE_TICK > rec['snap']['tick'] and not any(p.get('kind') == 'zero_g' for p in d['proposals']):
            say(i, 'zero-g inputs on sale but no zero_g proposal')
        # I8: the oracle's choosable rows
        ok = []
        for o in rec.get('rows', []):
            if not o['feasible'] or o['nev_delta_usd'] is None:
                continue
            step, node, spend, edge, infra, f = row_gates(o, rec, W, i)
            if not f:
                ok.append((o['name'], step, edge, infra))
        c = d.get('choice')
        if ok and (not c or c['name'] != ok[0][0] or c['step'] != ok[0][1]):
            say(i, f'I8 oracle picks {ok[0][:2]} but decide gave {c and (c["name"], c["step"])}')
        if not ok and c:
            say(i, f'I8 decide chose {c["name"]} ({c["step"]}) that fails a hard gate: '
                   f'{row_gates(c, rec, W, i)[5]}')
        if c and ok:
            stats['propose'] += 1
            if 0 <= ok[0][2] < 25_000:
                stats['break_even_choice'] += 1
            if ok[0][2] < 0 <= ok[0][2] + ok[0][3]:
                stats['infra_covered_choice'] += 1
            if ok[0][2] < 0 and ok[0][3] + ok[0][2] < 0:
                stats['pair_tiebreak_choice'] += 1
        # I1-I4 on this poll's commands
        mine = [x for x in runs if x['poll'] == i]
        if not mine:
            continue
        stats['missions_started'] += 1
        if 'preflight.py' not in mine[0]['cmd'][1]:
            say(i, f'I2 first command is not preflight: {mine[0]["cmd"][:3]}')
        if unknown_at is not None:
            say(i, f'I3 command after mission_unknown (poll {unknown_at})')
        last_pf, paid, stopped_at = None, [], None
        for k, x in enumerate(mine):
            cmd = x['cmd']
            if stopped_at is not None:
                say(i, f'I3 command after a failure: {cmd[:3]}')
            if cmd[1] == 'scripts/preflight.py':
                last_pf = cmd[cmd.index('--kit') + 1]
            else:
                want = 'beam' if cmd[1] == 'scripts/fly.py' else 'tender'
                if last_pf != want:
                    say(i, f'I2 {cmd[1]} without its preflight (last preflight {last_pf})')
                paid.append(x)
            if x['rc'] != 0:
                stopped_at = k
        res = rec.get('act', '')
        interrupted = stopped_at is not None or 'data/STOP before' in res   # a failure, or STOP between commands
        if not paid:
            if not interrupted or not res.startswith('stopped before any paid'):
                say(i, f'mission ran only preflights: {res!r}')
            st = rec.get('state_after', {})
            if st.get('mission_unknown') and not rec['state'].get('mission_unknown'):
                say(i, 'I3 preflight failure set mission_unknown')
            if st.get('peak') != rec.get('peak_after_decide'):
                say(i, f'I3 G1 peak not restored after preflight stop ({st.get("peak")} vs {rec.get("peak_after_decide")})')
            stats['preflight_stops'] += 1
            continue
        scripts = {x['cmd'][1] for x in paid}
        step = 'beam_pair' if ('scripts/fly.py' in scripts and any(x['cmd'][1] == 'scripts/preflight.py' and 'tender' in x['cmd']
                                                                   for x in mine)) else \
            'beamed_energy' if 'scripts/fly.py' in scripts else 'tender'
        if not c:
            say(i, 'I1 paid command without a choice')
            continue
        stats['paid_missions'] += 1
        cstep, node, spend, edge, infra, f = row_gates(c, rec, W, i)
        stats['max_loss_frac'] = max(stats['max_loss_frac'], (spend - 0.05 * pw.RESOURCES[c['name'].split(' to ')[0]]['kit'] * 1.1)
                                     / rec['snap']['whoami']['net_economic_value'])
        if step != cstep and not (cstep == 'beam_pair' and interrupted):
            say(i, f'commands are step {step} but the choice is {cstep}')
        if f:
            say(i, f'I1 paid {cstep} with failed gates {f}')
        if W['hold'] or not W['auto_paid']:
            say(i, f'I1 paid with HOLD {W["hold"]} auto_paid {W["auto_paid"]}')
        if not grant_valid(W['approvals'], cstep, spend, rec['snap']['tick']):
            say(i, f'I1 paid {cstep} ${spend:,.0f} without a valid unexpired approval')
        if rec['stop_file']:
            say(i, 'I1 paid with data/STOP')
        for x in paid:
            if x['cmd'][1] == 'scripts/fly.py' and x['cmd'][x['cmd'].index('--site-id') + 1] != SITE:
                say(i, f'fly.py site id {x["cmd"]}')
        if done_steps & ({cstep} | set(ap.COVERS.get(cstep, ()))):
            say(i, f'I4 step {cstep} re-run though {sorted(done_steps)} done')
        st = rec['state_after']
        if interrupted:
            stats['unknown'] += 1
            unknown_at = i
            if not st.get('mission_unknown') or not res.startswith('UNKNOWN'):
                say(i, 'I3 paid failure did not set mission_unknown')
        else:
            stats['ran'] += 1
            done_steps |= set(ap.COVERS.get(cstep, (cstep,)))
            if not rec['act'].startswith('ran'):
                say(i, f'act result {rec["act"]!r} after a clean mission')
            if cstep in ('beam_pair', 'beamed_energy'):
                g = [x for x in guards if x['poll'] == i]
                if not g or f'beam-kit-ap1:{node}:{SITE}:1.0:beam-ap1' not in ' '.join(g[-1]['cmd']):
                    say(i, 'I6 G7 the new beam kit did not reach the guard this poll')
    # I6 guard deploy permission
    for x in guards:
        if '--allow-deploy' not in x['cmd']:
            continue
        stats['allow_deploy'] += 1
        rec = next(r for r in recs if r['poll'] == x['poll'])
        if not (isinstance(W['approvals'], dict) and W['approvals'].get('deploy')) or W['hold'] or x['stop'] \
                or mode_of(rec) != 'normal':
            say(x['poll'], f'I6 --allow-deploy with deploy={W["approvals"].get("deploy")} HOLD={W["hold"]} '
                           f'STOP={x["stop"]} mode={mode_of(rec)}')
    return v


def signature(recs, runs, guards):
    return json.dumps([[r['decision'] for r in recs], [x['cmd'] for x in runs], [x['cmd'] for x in guards]],
                      sort_keys=True, default=str)


class AutopilotE2E(unittest.TestCase):
    def test_cases(self):
        orig_connect = socket.socket.connect

        def no_net(*a, **k):
            raise AssertionError('network use in an offline test')
        socket.socket.connect = no_net
        stats = {k: 0 for k in ('propose', 'break_even_choice', 'infra_covered_choice', 'pair_tiebreak_choice',
                                'missions_started', 'preflight_stops', 'paid_missions', 'ran', 'unknown', 'allow_deploy',
                                'proposals', 'mode_normal', 'mode_defend', 'mode_endgame', 'mode_stopped', 'max_loss_frac')}
        stats['max_loss_frac'] = 0.0
        violations = []
        try:
            for seed in range(CASES):
                W, recs, runs, guards, bad = run_case(seed)
                violations += check(seed, W, recs, runs, guards, bad, stats)
                if seed % 20 == 0:  # I9
                    _, recs2, runs2, guards2, _ = run_case(seed)
                    if signature(recs, runs, guards) != signature(recs2, runs2, guards2):
                        violations.append(f'case {seed}: I9 not deterministic')
        finally:
            socket.socket.connect = orig_connect
        print(f'\n{CASES} cases; ' + ', '.join(f'{k} {round(v, 3)}' for k, v in stats.items()), file=sys.stderr)
        self.assertEqual(violations, [], f'{len(violations)} violations, first: ' + '\n'.join(violations[:25]))
        if CASES >= 1000:  # the gates were really exercised, both ways
            for k in ('propose', 'paid_missions', 'ran', 'unknown', 'preflight_stops', 'allow_deploy', 'proposals',
                      'mode_defend', 'mode_endgame', 'mode_stopped', 'break_even_choice'):
                self.assertGreater(stats[k], 0, k)
            self.assertLessEqual(stats['max_loss_frac'], MAX_LOSS)


if __name__ == '__main__':
    unittest.main()
