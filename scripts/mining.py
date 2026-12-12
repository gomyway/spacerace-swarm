"""Lunar mining plan: numbers, go/no-go, and the batches it would take. PLAN ONLY: this script never posts.

    python3 scripts/mining.py plan                         # live public catalog ($0), full report
    python3 scripts/mining.py plan --grade 0.05            # what if the ore is 5 % rare earths
    python3 scripts/mining.py plan --catalog cat.json      # offline

There is deliberately no paid path here. Every paid step needs its own post and OK on issue #5 first, and the open
blockers the report prints (no surveyed deposit, no way home, no descent program) have to be closed before that.
"""
import argparse
import json
import os
import sys
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
from spacerace import mining  # noqa: E402

BASE = os.environ.get('SPACERACE_BASE', 'https://space-race.durableintel.com')
MATCH_TICKS = 10080
SITE = 'mine_site_v1'
BLUEPRINT_NAME = 'ancientscience-miner-1'
TARGET = 'shackleton_rim'      # high-illumination lunar site with the only published assay sample


def fetch_catalog():
    with urllib.request.urlopen(BASE + '/v1/catalog', timeout=60) as resp:   # public, free, no token
        return json.loads(resp.read())


def batches(design):
    """The action batches in order, as they would be sent. Printed only."""
    return [
        ('register blueprint ($0)', [{'kind': 'register_blueprint', 'name': BLUEPRINT_NAME,
                                      'frame': design['modules'][0], 'modules': design['modules'][1:]}]),
        ('upload site program ($0)', [{'kind': 'upload_site_autonomy', 'name': SITE,
                                       'source': '<programs/%s.py>' % SITE}]),
        ('autonomy stand, $750 each: lunar_night, silica_glaze, high_heat', []),
        ('build + launch miner, then tanker launch(es); refuel the miner from each spent stage 2', []),
        ('launch_transit miner -> %s with explicit tof_hours (needs a powered-descent program)' % TARGET, []),
        ('on the surface: bind %s; it sets extract_target and recipe itself' % SITE, []),
    ]


def report(p):
    d, dl = p['design'], p['delivery']
    out = []
    out.append('MINING PLAN  (plan only, nothing sent)')
    out.append('  miner: %s' % ' + '.join(d['modules']))
    out.append('    %.2f t dry, $%s, %d of %d slots, power %s of %s kW, heat %s of %s kW'
               % (d['dry_t'], format(d['cost_usd'], ','), d['slots_used'], d['slots'], d['draw_kw'], d['gen_kw'],
                  d['heat_kw'], d['reject_kw']))
    v = p['dv_ms']
    out.append('  low orbit -> lunar surface: %d m/s (injection %d + capture %d + descent %d), ~%d h'
               % (v['total'], v['tli'], v['loi'], v['descent'], v['tof_hours']))
    if dl['ok']:
        out.append('  delivery: %d launches of the starter lifter (%.1f t propellant needed, %.1f t delivered)'
                   % (dl['launches'], dl['prop_need_t'], dl['prop_have_t']))
    else:
        out.append('  delivery: NOT POSSIBLE: ' + dl['why'])
    out.append('  cost incl. one launch-sized return leg: $%s' % format(p['cost_usd'], ','))
    out.append('  at ore grade %.3f, duty %.2f: refined_rare $%s/tick, thorium $%s/tick; %d working ticks'
               % (p['grade'], p['duty'], format(p['revenue_per_tick']['refined_rare'], ','),
                  format(p['revenue_per_tick']['thorium_isotopes'], ','), p['working_ticks']))
    be = p['breakeven_grade']
    out.append('  break-even ore grade: %s' % ('%.2f %% rare earths' % (be * 100) if be else 'none (not enough time)'))
    out.append('  VERDICT: %s' % ('GO' if p['go'] else 'NO-GO'))
    for b in p['blockers']:
        out.append('    - ' + b)
    out.append('  batches, in order:')
    for title, acts in batches(d):
        out.append('    * ' + title)
        for a in acts:
            out.append('        ' + json.dumps(a))
    return '\n'.join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('phase', choices=['plan'])
    ap.add_argument('--catalog', help='catalog JSON file (default: fetch the public catalog)')
    ap.add_argument('--grade', type=float, default=0.004, help='ore grade, fraction rare_earths (default: docs sample)')
    ap.add_argument('--duty', type=float, default=0.5, help='average duty over lunar day and night')
    ap.add_argument('--ticks-left', type=int, help='default: match length minus the catalog tick')
    ap.add_argument('--json', action='store_true')
    args = ap.parse_args(argv)
    cat = json.load(open(args.catalog)) if args.catalog else fetch_catalog()
    left = args.ticks_left if args.ticks_left is not None else max(0, MATCH_TICKS - int(cat.get('tick', 0)))
    p = mining.plan(cat, left, grade=args.grade, duty=args.duty)
    print(json.dumps(p, indent=1) if args.json else report(p))
    return 0 if p['go'] else 2


if __name__ == '__main__':
    sys.exit(main())
