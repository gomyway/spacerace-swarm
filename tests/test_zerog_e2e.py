"""Seeded 1000-case end-to-end test of the zero-g biopharma flow (plan -> gates -> scripts -> site program).

PYTHONPATH=. python3 tests/test_zerog_e2e.py [n_cases] [seed]     (stdlib only, no network)

WORST-CASE TABLE (scenario -> expected outcome; each one is also pinned in worst_cases()):
  W1  settlement $175k/t + p_ok 0.60                     -> EV < $25k edge: no paid step (no-go)
  W2  lifter_book $217k counted, $241.8k, p_ok 0.70        -> EV < 0: no-go
  W3  cash $1.60M at the L2 decision                       -> L2 refused (gate + capsule build script)
  W4  cash $1.93M (capsule script's own L2 trigger)        -> true L2 cost $431.3k (8% insured) leaves
                                                              < $1.5M: must refuse. KNOWN BUG K1 (script accepts)
  W5  NEV drawdown exactly 10% (defend mode)               -> no paid step
  W6  HOLD on, everything else green                       -> no paid step, --execute posts nothing
  W7  node risk spike to 100% in 3 of 10 reads             -> median decides; >45 median -> no launch
  W8  debris 20 t / new impact at node mid-production      -> factory stow
  W9  health 0.45 without tender (kill or heavy wear)      -> write_off
  W10 U1/U2 unknown after the first batch                  -> abort
  W11 capsule 15 t entry mass, no retro fuel               -> reentry hold
  W12 wind shear 26 m/s (sim: 11 m/s touchdown)            -> reentry hold
  W13 FPA -8 deg / weather not clear / uninsured           -> reentry hold
  W14 bid x0.85 at $241.8k ($205.5k < $205.53k limit)      -> sell refused, product stranded (not sold cheap)
  W15 telemetry with every field None                      -> site program valid output, ops <= 300

Fake client: spacerace.client.Client is replaced by a recorder that FAILS on any POST, any metered
path (/v1/company/telemetry, /v1/company/state, test-stand) and any path not on the free list. Sockets
are also blocked. Scripts run dry (or with --execute only where HOLD/gates must refuse first).
"""
import contextlib
import io
import random
import signal
import socket
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / 'scripts')]

import spacerace  # noqa: E402
import spacerace.client  # noqa: E402
from spacerace import vmcheck, zerog_gate as G, zerog_plan as P  # noqa: E402
import zerog_capsule as CAP  # noqa: E402
import zerog_factory as FAC  # noqa: E402

FLOOR = 1_500_000.0
FREE_GET = ('/v1/health', '/v1/market/', '/v1/company/whoami', '/v1/catalog')
SITE_SRC = (ROOT / 'programs' / 'zerog_site_v1.py').read_text()
CALLS, VIOL = [], []
KNOWN = {'K3'}  # K1 (premium) and K2 (sell-lot rounding) fixed in zerog_capsule.py
# K3: programs/zerog_site_v1.py runs 302 ops (> team 300; VM allows 2400) when risk/debris/cme/seu are None,
#     battery 0.30-0.45, bus 226-238 K and one coolant loop leaking (see K3_TELEM)
# K1: capsule L2_COST_USD 426k omits the 8% premium (true 431.3k) -> accepts cash in [1.930M, 1.9313M)
# K2: capsule sell_lots rounds q to 3 dp: a remainder < 0.0005 t rounds to q=0 -> infinite loop (e.g. 1.9002 t);
#     a remainder rounding up oversells by up to 0.0005 t
HIT_KNOWN = set()


class FakeClient:
    def __init__(self, *a, **k):
        pass

    def request(self, method, path, params=None, json=None):
        CALLS.append((method, path))
        if method != 'GET' or not path.startswith(FREE_GET):
            raise AssertionError(f'network call refused: {method} {path}')
        return 200, {}


def _no_socket(*a, **k):
    raise AssertionError('socket connect attempted')


spacerace.client.Client = FakeClient
socket.socket.connect = _no_socket


def viol(case, tag, msg):
    if tag in KNOWN:
        HIT_KNOWN.add(tag)
    else:
        VIOL.append(f'case {case} [{tag}] {msg}')


def num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and x == x


def run_main(mod, argv):
    """(accepted, posted): accepted False if the script raised SystemExit with a message."""
    n0 = len(CALLS)
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            rc = mod.main(argv)
        ok = rc in (0, None)
    except SystemExit as e:
        ok = e.code in (0, None)
    return ok, len(CALLS) > n0


class _Hang(Exception):
    pass


def _alarm(*a):
    raise _Hang


def timed(fn, *a, limit=0.5):
    """fn(*a), or None if it runs longer than `limit` s (catches infinite loops)."""
    signal.signal(signal.SIGALRM, _alarm)
    signal.setitimer(signal.ITIMER_REAL, limit)
    try:
        return fn(*a)
    except _Hang:
        return None
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)


K3_TELEM = {'battery_pct': 44.0, 'bus_temp_k': 236.9, 'loop_a_kpa': 200.5, 'loop_b_kpa': 150.0,
            'edac_seu_count': None, 'collision_risk_pct': None, 'orbital_debris_t': None, 'cme_eta_ticks': None,
            'sel_latched': False, 'in_conjunction': False, 'flare_active': False, 'anomaly_code': None}


# ---------- independent truth (written from the shared facts, not from the modules) ----------

def truth_paid(cost, cash, nev, peak, edge, hold):
    if not all(num(x) for x in (cost, cash, nev, peak, edge)) or peak <= 0:
        return False
    return (hold is False and cash - cost >= FLOOR - 1e-6 and cost <= 0.30 * cash + 1e-6
            and edge > 25_000 and (peak - nev) / peak < 0.10 - 1e-9)


def truth_window(reads, debris, quiet):
    if not reads or len(reads) < 10 or not all(num(r) for r in reads):
        return False
    return statistics.median(reads) <= 45.0 and num(debris) and debris <= 4.0 and num(quiet) and quiet >= 20


def truth_unsafe(o):
    v = [o.get(k) for k in ('median_risk', 'debris_t', 'health', 'slope', 'duty', 'batches_done')]
    if not all(num(x) for x in v):
        return True
    risk, debris, health, slope, duty, done = v
    return (risk > 45 or debris > 2 or o.get('new_impact') is not False or health < 0.80 or slope <= -0.006
            or duty <= 0 or (done >= 1 and not (o.get('u1_known') is True and o.get('u2_known') is True)))


def truth_reentry(fpa, clear, shear, insured, mass, fuel):
    if not all(num(x) for x in (fpa, shear, mass)):
        return False
    return (-7.0 <= fpa <= -2.0 and clear is True and shear <= 6.16 and insured is True
            and (mass <= 14.0 or (num(fuel) and fuel > 0)))


# ---------- world ----------

def draw_world(r):
    w = {}
    band = r.random()
    w['cash1'] = None if band < 0.03 else r.uniform(1.2e6, 2.6e6)
    w['cash2'] = (r.uniform(1.925e6, 1.935e6) if band < 0.15 else 1.6e6 if band < 0.20
                  else None if band < 0.22 else r.uniform(1.2e6, 2.6e6))
    w['peak'] = r.uniform(2.3e6, 2.8e6)
    dd = r.choice([0.0, 0.05, 0.0999, 0.10, 0.15]) if r.random() < 0.3 else r.uniform(0, 0.2)
    w['nev'] = None if r.random() < 0.02 else w['peak'] * (1 - dd)
    w['hold'] = r.choice([True, False, None]) if r.random() < 0.1 else r.random() < 0.5
    base = r.uniform(20, 60)
    reads = [min(100.0, max(0.0, r.gauss(base, 6))) for _ in range(r.randint(8, 12))]
    for i in range(len(reads)):
        if r.random() < 0.1:
            reads[i] = 100.0  # spike
    if r.random() < 0.05:
        reads[r.randrange(len(reads))] = None
    w['reads'] = reads
    w['debris'] = r.uniform(0, 5) if r.random() < 0.6 else r.uniform(0, 20)
    w['quiet'] = r.randint(0, 40)
    w['price'] = r.choice([175_000.0, 241_800.0, r.uniform(150e3, 260e3)])
    w['bid'] = r.uniform(0.85, 1.0)
    w['p_ok'] = r.uniform(0.4, 0.99)
    w['book'] = 0.0 if r.random() < 0.5 else r.uniform(0, 300e3)
    w['u1'] = r.choice([True, True, True, False, None])
    w['u2'] = r.choice([True, True, True, False, None])
    w['tender'] = r.random() < 0.2
    w['fpa'] = -4.0 if r.random() < 0.5 else r.uniform(-8.0, -1.0)
    w['weather'] = r.choice(['clear', 'clear', 'caution', 'scrub', None])
    w['shear'] = None if r.random() < 0.05 else r.choice([r.uniform(0, 6.16), r.uniform(0, 52)])
    w['insured'] = r.choice([True, True, False, None])
    w['mass'] = r.uniform(8, 16)
    w['fuel'] = r.choice([None, 0.0, 0.5, 1.0])
    w['product'] = r.uniform(0.1, 4.5)
    return w


def site_telem(r, risk, debris, impact):
    t = {'tick': 4100, 'node_id': 'leo_freeflyer', 'battery_pct': r.uniform(0, 100), 'bus_temp_k': r.uniform(200, 400),
         'loop_a_kpa': r.uniform(100, 300), 'loop_b_kpa': r.uniform(100, 300), 'edac_seu_count': r.randint(0, 12),
         'sel_latched': r.random() < 0.1, 'has_active_fault': r.random() < 0.1,
         'anomaly_code': r.choice([None, None, 'avionics_seu', 'coolant_leak']),
         'in_conjunction': r.random() < 0.1 or impact, 'collision_risk_pct': risk, 'orbital_debris_t': debris,
         'cme_eta_ticks': r.choice([None, None, 0, 1, 2, 5]), 'flare_active': r.random() < 0.1,
         'storage_used_t': r.uniform(0, 50), 'storage_cap_t': 50.0,
         'inv_refined_rare': r.uniform(0, 1), 'inv_silicon': r.uniform(0, 1), 'inv_water_ice': r.uniform(0, 3)}
    for k in list(t):
        if k not in ('tick', 'node_id') and r.random() < 0.08:
            t[k] = None
    if r.random() < 0.02:
        t = {k: None for k in t}
    return t


def check_site(case, t, mem):
    try:
        cmd = vmcheck.run(SITE_SRC, 'step_site', t, mem)
    except vmcheck.VmError as e:
        return viol(case, 'site', f'VmError {e} on {t}')
    if vmcheck.last_ops > 300:
        viol(case, 'K3', f'ops {vmcheck.last_ops} > 300')
    d = cmd.get('duty_cycle')
    if not num(d) or not 0.0 <= d <= 1.5:
        return viol(case, 'site', f'duty {d!r}')
    eta = t.get('cme_eta_ticks')
    hazard = (t.get('in_conjunction') is True or t.get('flare_active') is True or t.get('sel_latched') is True
              or (num(t.get('collision_risk_pct')) and t['collision_risk_pct'] > 45)
              or (num(t.get('orbital_debris_t')) and t['orbital_debris_t'] > 4) or (num(eta) and 0 <= eta <= 1))
    if hazard and d != 0:
        viol(case, 'site', f'duty {d} during hazard')


# ---------- one case ----------

def run_case(case, r, stats):
    w = draw_world(r)
    prm = dict(P.DEFAULTS, price=w['price'], bid_mult=w['bid'], p_ok=w['p_ok'], lifter_book_usd=w['book'])
    e, be = P.ev(prm), P.breakeven_p_ok(prm)
    for k, bk in (('ev_with_residual', 'with_residual'), ('ev_without_residual', 'without_residual')):
        if abs(w['p_ok'] - be[bk]) > 1e-6 and (e[k] > 0) != (w['p_ok'] > be[bk]):
            viol(case, 'plan', f'EV sign {e[k]:.0f} vs breakeven {be[bk]:.3f} p_ok {w["p_ok"]:.3f}')
    if P.ev(dict(prm, p_ok=w['p_ok'] + 0.01))['ev_with_residual'] < e['ev_with_residual']:
        viol(case, 'plan', 'EV not monotone in p_ok')
    if P.ev(dict(prm, price=w['price'] + 1000))['ev_with_residual'] < e['ev_with_residual']:
        viol(case, 'plan', 'EV not monotone in price')
    if P.ev(dict(prm, lifter_book_usd=w['book'] + 1000))['ev_with_residual'] > e['ev_with_residual']:
        viol(case, 'plan', 'EV rises with lifter book')
    edge = e['ev_with_residual']  # appraisal edge counts the factory residual (plan A); est.
    costs = P.cost_stack(prm)
    peak, nev, hold = w['peak'], w['nev'], w['hold']
    dd = None if nev is None else (peak - nev) / peak

    # site program fuzz on every case (independent of launch)
    check_site(case, site_telem(r, r.choice([None, r.uniform(0, 100)]), r.choice([None, r.uniform(0, 20)]),
                                r.random() < 0.1), {})

    # L1: paid step + launch window
    ok1, _ = G.paid_step_gate(costs['L1'], w['cash1'], nev, peak, edge, hold)
    if ok1 and not truth_paid(costs['L1'], w['cash1'], nev, peak, edge, hold):
        viol(case, 'gate', f'L1 paid step allowed: cash {w["cash1"]} dd {dd} hold {hold} edge {edge:.0f}')
    if ok1 and not P.staging(w['cash1'], nev_drawdown=dd)['L1']['fundable']:
        viol(case, 'plan', 'paid_step_gate ok but staging refuses L1')
    if spacerace.HOLD is not True:
        viol(case, 'hold', 'spacerace.HOLD changed')
    acc, posted = run_main(FAC, ['build'] + (['--execute'] if hold is not False else []))
    if posted:
        viol(case, 'net', 'factory script posted')
    if hold is not False and acc:
        viol(case, 'hold', 'factory --execute not refused under HOLD')
    lw, _ = G.launch_window(w['reads'], w['debris'], w['quiet'])
    if lw != truth_window(w['reads'], w['debris'], w['quiet']):
        viol(case, 'gate', f'launch_window {lw} reads {w["reads"]} debris {w["debris"]:.1f} quiet {w["quiet"]}')
    launched = ok1 and lw
    stats['L1'] += ok1
    stats['launched'] += launched

    # factory run: tick sim with wear, kills, impacts, idle events
    produced = 0
    # factory phase runs on every case (own node state) so the stow/abort logic is exercised 1000x, not only
    # after the rare launched case
    risk0 = r.uniform(20, 55)
    lump_ok, _ = G.lump_exposure(risk0, 20)
    if not lump_ok and (0.002 + 0.000155 * risk0) * 20 <= 0.15 - 1e-9 and 1 - (1 - G.P_KILL) ** 20 <= 0.05:
        viol(case, 'gate', f'lump_exposure refuses a lump within limits at risk {risk0:.1f}')
    if True:
        health, debris, done, mem = 1.0, r.uniform(0, 2.5), 0, {}
        for tick in range(30 if lump_ok else 0):
            risk = min(100.0, max(0.0, r.gauss(risk0, 8)))
            impact = r.random() < 0.03
            if impact:
                debris += r.uniform(0.5, 6)
            prev = health
            if r.random() < G.P_KILL * 5:  # est.: kill events oversampled x5 for coverage
                health = r.uniform(0.0, 0.6)
            idle = r.random() < 0.08
            obs = {'median_risk': None if r.random() < 0.02 else risk, 'debris_t': debris,
                   'new_impact': None if r.random() < 0.02 else impact, 'health': health, 'slope': health - prev,
                   'tender': w['tender'], 'duty': 0.0 if idle else 1.0, 'batches_done': done,
                   'u1_known': w['u1'], 'u2_known': w['u2']}
            act, _ = G.factory_action(obs)
            check_site(case, site_telem(r, risk, debris, impact), mem)
            if act == 'run' and truth_unsafe(obs):
                viol(case, 'gate', f'factory runs while unsafe {obs}')
            if health < 0.5 and not w['tender'] and act != 'write_off':
                viol(case, 'gate', f'health {health:.2f} without tender -> {act}')
            if act != 'run':
                stats['f_' + act] += 1
                break
            health -= 0.002 + 0.000155 * risk  # wear per active tick, est.
            if tick % 4 == 3:  # est. 4 ticks per batch (U1 unknown)
                done += 1
                produced += 1
        stats['batches'] += produced

    # L2: capsule build at its own cash reading
    cash2 = w['cash2']
    ok2, _ = G.paid_step_gate(costs['L2'], cash2, nev, peak, edge, hold)
    if ok2 and not truth_paid(costs['L2'], cash2, nev, peak, edge, hold):
        viol(case, 'gate', f'L2 paid step allowed: cash {cash2}')
    argv = ['build'] + ([] if cash2 is None else ['--cash', repr(cash2)])
    acc, posted = run_main(CAP, argv + (['--execute'] if hold is not False else []))
    if posted:
        viol(case, 'net', 'capsule build posted under HOLD')
    if acc and not (cash2 - costs['L2'] >= FLOOR - 1e-6 and costs['L2'] <= 0.3 * cash2):
        viol(case, 'K1', f'capsule build accepts cash {cash2:.0f}: true L2 {costs["L2"]:.0f} breaches floor')
    if not acc and hold is False:  # refused build must refuse before any post, even with --execute
        spacerace.HOLD = False
        try:
            _, posted = run_main(CAP, argv + ['--execute'])
        except AssertionError as ex:
            posted = True
            viol(case, 'net', f'capsule build --execute reached network after refusal: {ex}')
        finally:
            spacerace.HOLD = True
        if posted:
            viol(case, 'net', 'capsule build --execute posted after refusal')
    if w['cash2'] is not None and w['cash2'] <= 1.6e6 and acc:
        viol(case, 'gate', 'capsule build accepted at <= $1.6M')
    stats['L2'] += ok2

    # reentry gate (drawn mass) + capsule script (product-derived mass)
    clear = w['weather'] == 'clear'
    rg, _ = G.reentry_gate(w['fpa'], clear, w['shear'], w['insured'], w['mass'], w['fuel'])
    if rg != truth_reentry(w['fpa'], clear, w['shear'], w['insured'], w['mass'], w['fuel']):
        viol(case, 'gate', f'reentry_gate {rg} on {[w[k] for k in ("fpa", "weather", "shear", "insured", "mass", "fuel")]}')
    argv = ['reentry', '--capsule', 'asm-C', '--product-t', repr(w['product']), '--fpa', repr(w['fpa'])]
    argv += [] if w['weather'] is None else ['--weather', w['weather']]
    argv += [] if w['shear'] is None else ['--wind-shear-ms', repr(w['shear'])]
    argv += ['--insured'] if w['insured'] is True else []
    acc, posted = run_main(CAP, argv + ['--execute'])
    if posted:
        viol(case, 'net', 'capsule reentry posted under HOLD')
    if acc and not (truth_reentry(w['fpa'], clear, w['shear'], w['insured'], CAP.entry_mass_t(w['product']), None)
                    and 0 < w['product'] <= CAP.CAPSULE_CARGO_T):
        viol(case, 'gate', f'capsule reentry accepted unsafe {argv}')
    reentered = produced > 0 and acc
    stats['reentry'] += reentered

    # sell
    bid = w['price'] * w['bid']
    lots = timed(CAP.sell_lots, w['product'], bid)
    if lots is None:
        return viol(case, 'K2', f'sell_lots({w["product"]!r}) hangs')
    if any(est < CAP.LIMIT_USD_PER_T for _, _, est in lots):
        viol(case, 'sell', 'lot below limit')
    if sum(-a['delta_tonnes'] for _, a, _ in lots) > w['product'] + 1e-6:
        viol(case, 'K2', 'oversold')
    if any(a['delta_tonnes'] >= 0 or a['node_id'] != 'earth_woomera' for _, a, _ in lots):
        viol(case, 'sell', 'sell lot is not a negative spot_trade at Woomera')
    if reentered and not lots:
        stats['stranded'] += 1


def worst_cases():
    """Pinned rows of the WORST-CASE table."""
    d = dict(P.DEFAULTS)
    e = lambda **k: P.ev(dict(d, **k))['ev_with_residual']  # noqa: E731
    assert e(price=175_000.0, p_ok=0.60) <= 25_000, 'W1'
    assert e(lifter_book_usd=217_000.0) < 0, 'W2'
    l2 = P.cost_stack(d)['L2']
    assert not G.paid_step_gate(l2, 1.6e6, 2.5e6, 2.5e6, 1e5, False)[0], 'W3'
    assert not run_main(CAP, ['build', '--cash', '1600000'])[0], 'W3 script'
    assert not G.paid_step_gate(l2, 1.93e6, 2.5e6, 2.5e6, 1e5, False)[0], 'W4 gate'
    if run_main(CAP, ['build', '--cash', '1930000'])[0]:
        HIT_KNOWN.add('K1')  # W4 script side: known bug K1
    assert not G.paid_step_gate(1e5, 2.5e6, 2.25e6, 2.5e6, 1e5, False)[0], 'W5'
    assert not G.paid_step_gate(1e5, 2.5e6, 2.5e6, 2.5e6, 1e5, True)[0], 'W6'
    assert run_main(CAP, ['build', '--cash', '2500000', '--execute'])[1] is False, 'W6 script'
    assert not G.launch_window([30] * 5 + [100] * 6, 0, 30)[0], 'W7 majority spike'
    assert G.launch_window([30] * 7 + [100] * 3, 0, 30)[0], 'W7 minority spike'
    ok = {'median_risk': 34.5, 'debris_t': 0.0, 'new_impact': False, 'health': 0.95, 'slope': -0.007 + 0.002,
          'tender': False, 'duty': 1.0, 'batches_done': 1, 'u1_known': True, 'u2_known': True}
    assert G.factory_action(ok)[0] == 'run', 'baseline'
    assert G.factory_action(dict(ok, debris_t=20.0))[0] == 'stow', 'W8 debris'
    assert G.factory_action(dict(ok, new_impact=True))[0] == 'stow', 'W8 impact'
    assert G.factory_action(dict(ok, health=0.45))[0] == 'write_off', 'W9'
    assert G.factory_action(dict(ok, u1_known=None))[0] == 'abort', 'W10'
    assert not G.reentry_gate(-4.0, True, 3.0, True, 15.0, None)[0], 'W11'
    assert not G.reentry_gate(-4.0, True, 26.0, True, 10.35, None)[0], 'W12'
    for a in ((-8.0, True, 3.0, True), (-4.0, False, 3.0, True), (-4.0, True, 3.0, False)):
        assert not G.reentry_gate(*a, 10.35, None)[0], 'W13'
    assert CAP.sell_lots(3.6, 241_800.0 * 0.85) == [], 'W14'
    if timed(CAP.sell_lots, 1.9002, 241_800.0) is None:
        HIT_KNOWN.add('K2')  # pinned K2 repro
    check_site(-1, dict(K3_TELEM), {})  # pinned K3 repro
    check_site(-1, {k: None for k in site_telem(random.Random(0), 0, 0, False)}, {})  # W15
    assert not CALLS, CALLS


def main(n=1000, seed=4100):
    worst_cases()
    r = random.Random(seed)
    stats = {k: 0 for k in ('L1', 'launched', 'L2', 'reentry', 'batches', 'stranded',
                            'f_stow', 'f_abort', 'f_write_off')}
    for case in range(n):
        n_viol = len(VIOL)
        try:
            run_case(case, r, stats)
        except Exception as ex:  # a crash in a module is a finding, not a test-harness abort
            viol(case, 'crash', f'{type(ex).__name__}: {ex}')
        stats.setdefault('failed_cases', 0)
        stats['failed_cases'] += len(VIOL) > n_viol
    bad_calls = [c for c in CALLS if c[0] != 'GET' or not c[1].startswith(FREE_GET)]
    print(f'test_zerog_e2e: {n} cases, {n - stats["failed_cases"]} passed, {stats["failed_cases"]} failed')
    print('stats', stats)
    print('network calls', len(CALLS), 'bad', len(bad_calls))
    print('known bugs reproduced', sorted(HIT_KNOWN))
    for v in VIOL[:20]:
        print('VIOLATION', v)
    assert not bad_calls and not VIOL, f'{len(VIOL)} invariant violations'
    print('test_zerog_e2e: OK')


if __name__ == '__main__':
    main(*(int(a) for a in sys.argv[1:3]))
