"""Preflight gate: every check must PASS before a paid launch. Free (public catalog + local twin + our records).

    python3 scripts/preflight.py --kit compute --dest leo_freeflyer --site compute_site_v1d
    python3 scripts/preflight.py --kit tender  --dest leo_freeflyer --site compute_site_v1d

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

# Launch window (Alan's amended rule, issue #5): the old 25 % sat on leo_return's ~23 % floor and never opened.
MAX_RISK_PCT = 45.0          # MEDIAN node collision_risk_pct over RISK_READS catalog reads
RISK_READS = 10
MAX_DEBRIS_T = 4.0           # node orbital_debris_t
QUIET_TICKS = 20             # no recent_impacts entry at the node this recent
MAX_PLANE_CHANGE_DEG = 3.0   # starter lifter has ~0.8 km/s spare in orbit
CASH_RESERVE_USD = 1_500_000
COST_USD = {'compute': 470_000, 'tender': 420_000, 'beam': 190_000}  # beam: lifter+fuel already paid
TWIN_SEEDS = 20
TWIN_PAYLOAD_T = 13.5          # the lifter's full cargo limit, so every kit (beam 13.45 t) is covered
FAIRING_MAX_Q_KPA = 54.0
# A site program must have survived ALL of these on the paid autonomy stand, with little wear.
REQUIRED_SCENARIOS = ['kessler_debris', 'orbital_conjunction', 'cme_storm', 'high_heat']
MIN_STAND_HEALTH = 0.95
PAD_LAT = -30.955            # earth_woomera
# Leo waived the repair-tender-first rule for these clean nodes; scripts/guard.py must run instead (repack < 60%).
TENDER_WAIVED = {'meo_ring': 'Leo, 2026-12-12 (issue #5): 1% risk; guard.py repacks before 50% health'}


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


def check_destination(cat, dest, risk_reads=None):
    """risk_reads: collision_risk_pct from successive catalog reads (median gates); defaults to this catalog's one."""
    node = _node(cat, dest)
    if not node:
        return [('destination exists', False, f'{dest} not in catalog')]
    reads = sorted(risk_reads or [node.get('collision_risk_pct', 100.0)])
    risk, debris = reads[len(reads) // 2], node.get('orbital_debris_t', 1e9)
    tick = cat.get('tick', 0)
    hits = [i for i in cat.get('recent_impacts') or [] if i.get('node_id') == dest and tick - i.get('tick', 0) < QUIET_TICKS]
    inc = (node.get('orbital_elements') or {}).get('inc_deg')
    plane = max(0.0, abs(PAD_LAT) - abs(inc)) if inc is not None else 99.0
    return [
        ('destination collision risk', risk <= MAX_RISK_PCT,
         f'{dest} median {risk:.1f}% of {len(reads)} reads (max {MAX_RISK_PCT}%)'),
        ('destination debris', debris <= MAX_DEBRIS_T, f'{debris:.1f} t (max {MAX_DEBRIS_T} t)'),
        ('destination quiet', not hits, f'{len(hits)} impacts at {dest} in the last {QUIET_TICKS} ticks'),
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
        o = twin.simulate_ascent(src, seed, payload_t=TWIN_PAYLOAD_T)
        ok = (o.get('seco') and o['periapsis_km'] >= 145 and o['eccentricity'] < 0.22
              and o['max_q_kpa'] < FAIRING_MAX_Q_KPA)
        if not ok:
            fails.append(seed)
    return [('ascent program lint', not problems, '; '.join(problems) or 'clean'),
            (f'ascent twin {TWIN_SEEDS} seeds at {TWIN_PAYLOAD_T} t cargo', not fails, f'failed seeds {fails}' if fails else 'all reach orbit')]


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
    if dest in TENDER_WAIVED:
        return [('repair capability at destination', True, f'waived: {TENDER_WAIVED[dest]}')]
    have = [a for a in assemblies if a.get('node_id') == dest and 'tender' in str(a.get('label', ''))
            and (a.get('health') or 0) > 0.5]
    return [('repair capability at destination', bool(have),
             f"tender at {dest}: {have[0]['label']}" if have else f'no healthy tender at {dest}: fly a tender first')]


def check_cash(kit, cash):
    left = cash - COST_USD[kit]
    return [('cash reserve after spend', left >= CASH_RESERVE_USD, f'${left:,.0f} left (min ${CASH_RESERVE_USD:,})')]


def run(kit, dest, site, catalog=None, cash=None, assemblies=None):
    cat = _catalog(catalog)
    reads = [(_node(cat, dest) or {}).get('collision_risk_pct', 100.0)]
    while not catalog and len(reads) < RISK_READS:  # ~1 read per 2.5 s tick, free
        import time
        time.sleep(2.6)
        cat = _catalog()
        reads.append((_node(cat, dest) or {}).get('collision_risk_pct', 100.0))
    if cash is None or assemblies is None:
        sys.path.insert(0, os.path.join(ROOT, 'scripts'))
        import fly
        api = fly.Api()
        cash = api.get('/v1/company/whoami').get('cash_usd', 0) if cash is None else cash
        assemblies = fly.assemblies(api) if assemblies is None else assemblies
    checks = (check_destination(cat, dest, reads) + check_ascent() + check_site(site)
              + check_repair(kit, dest, assemblies) + check_cash(kit, cash))
    for name, ok, why in checks:
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {why}")
    passed = all(ok for _, ok, _ in checks)
    print('PREFLIGHT', 'PASS' if passed else 'FAIL')
    return passed


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--kit', choices=sorted(COST_USD), default='compute')
    p.add_argument('--dest', default='leo_freeflyer')
    p.add_argument('--site', default='compute_site_v1d')
    p.add_argument('--catalog', help='offline catalog JSON instead of GET /v1/catalog')
    a = p.parse_args()
    sys.exit(0 if run(a.kit, a.dest, a.site, a.catalog) else 1)


if __name__ == '__main__':
    main()
