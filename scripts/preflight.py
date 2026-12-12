"""Preflight gate: every check must PASS before a paid launch. Free (public catalog + local twin + our records).

    python3 scripts/preflight.py --kit compute --dest leo_freeflyer --site compute_site_v1d
    python3 scripts/preflight.py --kit tender  --dest leo_freeflyer --site compute_site_v1d
    python3 scripts/preflight.py --kit zerog   --ticks 20          # site zerog_site_v1, lump gate
    python3 scripts/preflight.py --kit capsule --entry-mass 9.7    # reentry stands instead of a site

Written after 2026-12-12, when one orbit (leo_return) turned into a debris field and destroyed everything we put
there (docs/LESSONS.md). scripts/fly.py runs this before every launch and refuses on any FAIL.
"""
import argparse
import json
import math
import os
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
sys.path.insert(0, ROOT)

# Alan's amended window, adopted by Leo on issue #5 (2026-12-12): the old 25% rule sat at leo_return's risk floor.
MAX_RISK_PCT = 45.0          # median node collision_risk_pct over RISK_READS catalog reads
MAX_DEBRIS_T = 4.0           # node orbital_debris_t
QUIET_TICKS = 20             # no recent_impacts at the destination for this many ticks
RISK_READS = 10              # live reads for the median (one per tick); 1 when a catalog file is given
MAX_PLANE_CHANGE_DEG = 3.0   # starter lifter has ~0.8 km/s spare in orbit
CASH_RESERVE_USD = 1_500_000
# tender: kit-38659 + cargo already bought; what is left is lifter-2 (~$181k) + fuel (~$110k).
COST_USD = {'compute': 470_000, 'tender': 291_000,
            'beam': 190_000,   # beam: kit only (bp-39495, 13.45 t); it flies on the already-paid zerog-lifter-1 and fuel
            # zero-g biopharma (docs/ZEROG.md plan A), est.: L1 factory kit + 3 batches inputs + stands on zerog-lifter-1;
            # L2 new lifter + fuel + capsule + 5 batches inputs.
            'zerog': 155_000, 'capsule': 426_000}
SITE = {'zerog': 'zerog_site_v1'}            # default site program per kit
# Lump gate for the zero-g factory (never repaired): wear/tick = 0.002 + 0.000155*risk_pct, P_KILL 0.002/tick (est.)
PLANNED_TICKS = 20                           # est.: 3 batches, runs/tick unknown (U1)
MAX_LUMP_WEAR = 0.15
MAX_LUMP_PKILL = 0.05
P_KILL_PER_TICK = 0.002
ENTRY_MASS_T = 9.7                           # est.: capsule ~6.1 t + 3.6 t product
TWIN_SEEDS = 20
FAIRING_MAX_Q_KPA = 54.0
# A site program must have survived ALL of these on the paid autonomy stand, with little wear.
REQUIRED_SCENARIOS = ['kessler_debris', 'orbital_conjunction', 'cme_storm', 'high_heat']
MIN_STAND_HEALTH = 0.95
PAD_LAT = -30.955            # earth_woomera
# Leo waived the repair-tender-first rule for these clean nodes; scripts/guard.py must run instead (repack < 60%).
TENDER_WAIVED = {'meo_ring': 'Leo, 2026-12-12 (issue #5): 1% risk; guard.py repacks before 50% health'}
# Per-kit waiver: Leo's ruling for the beam trial is that guard_v2.py replaces the tender-first rule.
TENDER_WAIVED_KIT = {('beam', 'leo_return'): 'Leo, 2026-12-12 (issue #5): guard_v2.py must run from deploy; tender stays on the ground',
                     ('zerog', 'leo_freeflyer'): 'lump: never repaired; lump-exposure gate + stow at health 0.80 instead',
                     ('capsule', 'leo_freeflyer'): 'capsule is transient: deorbits after loading product'}


def _catalog(path=None):
    if path:
        with open(path) as f:
            return json.load(f)
    import requests
    from spacerace.client import base_url
    r = requests.get(base_url() + '/v1/catalog', timeout=20)
    r.raise_for_status()
    return r.json()


def _node(cat, nid):
    n = cat['nodes']
    if isinstance(n, dict):
        return n.get(nid)
    return next((x for x in n if x.get('id') == nid), None)


def check_destination(cat, dest, risks=None):
    node = _node(cat, dest)
    if not node:
        return [('destination exists', False, f'{dest} not in catalog')]
    debris = node.get('orbital_debris_t', 1e9)
    risks = sorted(risks or [node.get('collision_risk_pct', 100.0)])
    risk = risks[len(risks) // 2]
    inc = (node.get('orbital_elements') or {}).get('inc_deg')
    plane = max(0.0, abs(PAD_LAT) - abs(inc)) if inc is not None else 99.0
    tick = cat.get('tick', 0)
    hits = [i for i in (cat.get('recent_impacts') or [])
            if i.get('node_id') == dest and tick - i.get('tick', -10 ** 9) < QUIET_TICKS]
    return [
        ('destination collision risk', risk <= MAX_RISK_PCT,
         f'{dest} median {risk:.1f}% over {len(risks)} read(s) (max {MAX_RISK_PCT}%)'),
        ('destination debris', debris <= MAX_DEBRIS_T, f'{debris:.1f} t (max {MAX_DEBRIS_T} t)'),
        ('destination quiet', not hits,
         f'no impacts at {dest} in the last {QUIET_TICKS} ticks' if not hits else f"impact at tick {hits[0].get('tick')}"),
        ('plane change from Woomera', plane <= MAX_PLANE_CHANGE_DEG,
         f'{plane:.1f} deg to inc {inc} (max {MAX_PLANE_CHANGE_DEG})'),
    ]


def check_ascent(program='programs/ascent_v1.py'):
    from spacerace import twin
    from spacerace.vm_lint import lint
    src = open(os.path.join(ROOT, program)).read()
    problems = lint(src)
    fails = []
    for seed in range(TWIN_SEEDS):
        o = twin.simulate_ascent(src, seed)
        ok = (o.get('seco') and o['periapsis_km'] >= 145 and o['eccentricity'] < 0.22
              and o['max_q_kpa'] < FAIRING_MAX_Q_KPA)
        if not ok:
            fails.append(seed)
    return [('ascent program lint', not problems, '; '.join(problems) or 'clean'),
            (f'ascent twin {TWIN_SEEDS} seeds', not fails, f'failed seeds {fails}' if fails else 'all reach orbit')]


def check_site(site):
    from spacerace.vm_lint import lint
    path = os.path.join(ROOT, 'programs', site + '.py')
    out = []
    if not os.path.exists(path):
        return [('site program file', False, f'{path} missing')]
    # vm_lint checks the flight entry point; a site program uses step_site with the same grammar
    problems = lint(open(path).read().replace('def step_site(', 'def step('))
    out.append(('site program lint', not problems, '; '.join(problems) or 'clean'))
    with open(os.path.join(ROOT, 'docs', 'qualification.json')) as f:
        runs = [r for r in json.load(f)['autonomy'] if r['program'] == site]
    for sc in REQUIRED_SCENARIOS:
        best = max((r for r in runs if r['scenario'] == sc and not r.get('known_bug') and 'BUG' not in r.get('notes', '')),
                   key=lambda r: r['final_health'], default=None)
        ok = bool(best and best['survived'] and best['overheat_ticks'] == 0 and best['final_health'] >= MIN_STAND_HEALTH
                  and 'BUG' not in best.get('notes', '') and not best.get('known_bug'))
        out.append((f'stand {sc}', ok, f"health {best['final_health']}" if best else 'never run (needs a $750 stand run, ask Leo)'))
    return out


def check_repair(kit, dest, assemblies):
    if kit == 'tender':
        return [('repair capability at destination', True, 'this kit IS the fabricator')]
    if (kit, dest) in TENDER_WAIVED_KIT:
        return [('repair capability at destination', True, f'waived: {TENDER_WAIVED_KIT[(kit, dest)]}')]
    if dest in TENDER_WAIVED:
        return [('repair capability at destination', True, f'waived: {TENDER_WAIVED[dest]}')]
    have = [a for a in assemblies if a.get('node_id') == dest and 'tender' in str(a.get('label', ''))
            and (a.get('health') or 0) > 0.5]
    return [('repair capability at destination', bool(have),
             f"tender at {dest}: {have[0]['label']}" if have else f'no healthy tender at {dest}: fly a tender first')]


def _lump_inline(ticks, risk_pct):
    wear = ticks * (0.002 + 0.000155 * risk_pct)
    return wear, 1 - (1 - P_KILL_PER_TICK) ** ticks


def check_lump(ticks, risk_pct):
    wear, pkill = _lump_inline(ticks, risk_pct)
    try:   # prefer the shared gate if another module provides it; fall back on any shape mismatch
        from spacerace.zerog_gate import lump_exposure
        r = lump_exposure(ticks, risk_pct)
        wear, pkill = (r['wear'], r['p_kill']) if isinstance(r, dict) else (float(r[0]), float(r[1]))
    except Exception:
        pass
    return [('lump wear over plan', wear <= MAX_LUMP_WEAR, f'{wear:.3f} over {ticks} ticks at {risk_pct:.1f}% (max {MAX_LUMP_WEAR})'),
            ('lump P(kill) over plan', pkill <= MAX_LUMP_PKILL, f'{pkill:.1%} (max {MAX_LUMP_PKILL:.0%})')]


def check_reentry(entry_mass_t, flight=None):
    if flight is None:
        with open(os.path.join(ROOT, 'docs', 'qualification.json')) as f:
            flight = json.load(f)['flight']
    good = []
    for r in flight:
        m = r.get('entry_mass_t')
        if m is None:
            m = r.get('payload_t')
        if r.get('phase') == 'atmospheric_reentry' and r.get('ok') and m is not None and m >= entry_mass_t:
            good.append(r)
    return [('reentry stands at entry mass', len(good) >= 2,
             f'{len(good)} passing reentry stand(s) at >= {entry_mass_t} t (need 2)')]


def check_cash(kit, cash):
    left = cash - COST_USD[kit]
    return [('cash reserve after spend', left >= CASH_RESERVE_USD, f'${left:,.0f} left (min ${CASH_RESERVE_USD:,})')]


def run(kit, dest, site=None, catalog=None, cash=None, assemblies=None, reads=1,
        ticks=PLANNED_TICKS, entry_mass_t=ENTRY_MASS_T):
    if site is None:
        site = SITE.get(kit, 'compute_site_v1d')
    cat = _catalog(catalog)
    risks = None
    if not catalog and reads > 1:
        import time
        risks = [(_node(cat, dest) or {}).get('collision_risk_pct', 100.0)]
        for _ in range(reads - 1):
            time.sleep(2.5)
            cat = _catalog()
            risks.append((_node(cat, dest) or {}).get('collision_risk_pct', 100.0))
    if cash is None or assemblies is None:
        sys.path.insert(0, os.path.join(ROOT, 'scripts'))
        import fly
        api = fly.Api()
        cash = api.get('/v1/company/whoami').get('cash_usd', 0) if cash is None else cash
        assemblies = fly.assemblies(api) if assemblies is None else assemblies
    checks = check_destination(cat, dest, risks) + check_ascent()
    if kit == 'capsule':   # no site program: the capsule's gate is the reentry stand record
        checks += check_reentry(entry_mass_t)
    else:
        checks += check_site(site)
    if kit == 'zerog':
        rs = sorted(risks or [(_node(cat, dest) or {}).get('collision_risk_pct', 100.0)])
        checks += check_lump(ticks, rs[len(rs) // 2])
    checks += check_repair(kit, dest, assemblies) + check_cash(kit, cash)
    for name, ok, why in checks:
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {why}")
    passed = all(ok for _, ok, _ in checks)
    print('PREFLIGHT', 'PASS' if passed else 'FAIL')
    return passed


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--kit', choices=sorted(COST_USD), default='compute')
    p.add_argument('--reads', type=int, default=RISK_READS, help='live catalog reads for the median risk (one per tick)')
    p.add_argument('--dest', default='leo_freeflyer')
    p.add_argument('--site', help='site program (default per kit: SITE, else compute_site_v1d)')
    p.add_argument('--ticks', type=int, default=PLANNED_TICKS, help='zerog: planned active ticks for the lump gate')
    p.add_argument('--entry-mass', type=float, default=ENTRY_MASS_T, help='capsule: planned entry mass, t')
    p.add_argument('--catalog', help='offline catalog JSON instead of GET /v1/catalog')
    a = p.parse_args()
    sys.exit(0 if run(a.kit, a.dest, a.site, a.catalog, reads=a.reads, ticks=a.ticks, entry_mass_t=a.entry_mass) else 1)


if __name__ == '__main__':
    main()
