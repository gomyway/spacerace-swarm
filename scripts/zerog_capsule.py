"""Zero-g capsule leg (L2) runbook: build capsule + lifter, launch, deploy, reenter with product, sell.

    python3 scripts/zerog_capsule.py build  --cash 1950000                 # dry run (prints the batch)
    python3 scripts/zerog_capsule.py launch --lifter asm-N
    python3 scripts/zerog_capsule.py deploy
    python3 scripts/zerog_capsule.py reentry --capsule asm-C --product-t 3.6 --weather clear --wind-shear-ms 3 --insured
    python3 scripts/zerog_capsule.py sell --tonnes 3.6 --bid-usd-per-t 225000

Nothing is posted unless --execute AND spacerace.HOLD is False. Idempotency keys are fixed (one per
step, one per sell lot), so re-runs cannot double-buy, double-launch or double-sell. Inputs such as
--cash, --bid-usd-per-t and --weather come from free reads (never /v1/company/telemetry or /state).
"""
import argparse
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'scripts'))

import spacerace  # noqa: E402
from spacerace import reentry_design, zerog  # noqa: E402
import zerog_factory  # noqa: E402  (post_actions, redact, FUEL, lifter constants)

HOME = 'earth_woomera'
NODE = 'leo_freeflyer'
RECIPE = 'zero_g_biopharma'
PRODUCT = 'zero_g_biopharma'
BATCHES = 5
CAPSULE_CARGO_T = 4.0            # design hold; plan returns 3.6 t (est. margin)
LIFTER_LABEL = 'zerog-lifter-2'
CAPSULE_KIT = 'zerog-capsule-kit-1'
CAPSULE_LABEL = 'zerog-capsule-1'
REENTRY_PROGRAM = 'reentry_v1'
LIFTER_SITE_PROGRAM = 'compute_site_v1e'
ENTRY_FPA_DEG = -4.0
CAPSULE_DRY_T = 6.1              # est. frame + deorbit stage dry + ablator (reentry_design.mass_budget is broken:
                                 # spacerace.twin has no _module/_catalog/PROPELLANT on this branch)
CHUTE_MAX_T = reentry_design.CHUTE_MAX_T
L2_COST_USD = 431_300.0          # est.: lifter+fuel 284.6k + capsule kit 61.3k + 8% insurance premium + 5 batches inputs
L2_MIN_CASH = CASH_FLOOR_FOR_L2 = 1_500_000.0 + 431_300.0
CASH_FLOOR = 1_500_000.0
STEP_FRAC = 0.30
BASE_USD_PER_T = 241_800.0
LIMIT_USD_PER_T = 0.85 * BASE_USD_PER_T
LOT_T = 0.9
QCAP_T = 126.9                   # sector Qcap; P = P_base / (1 + 0.65 Q / Qcap)
KEYS = {'build': 'ancientscience-zerog-capsule-build-v1',
        'launch': 'ancientscience-zerog-capsule-launch-v1',
        'deploy': 'ancientscience-zerog-capsule-deploy-v1',
        'reentry': 'ancientscience-zerog-capsule-reentry-v1'}


def sell_key(i):
    return f'ancientscience-zerog-sell-lot{i}-v1'


def inputs_t(catalog):
    per_run = sum(zerog._recipe(catalog, RECIPE)['inputs'].values())
    return zerog.feedstock_plan(catalog, RECIPE, per_run * BATCHES)['inputs_t']


def capsule_action(cargo_t=CAPSULE_CARGO_T):
    """design_parametric_vehicle from reentry_design's constants (its capsule_action needs the broken mass_budget)."""
    if CAPSULE_DRY_T + cargo_t + reentry_design.DEORBIT_STAGE['propellant_mass_t'] > CHUTE_MAX_T:
        raise ValueError('capsule over the chute limit')
    return {'kind': 'design_parametric_vehicle', 'name': reentry_design.NAME, 'frame': reentry_design.FRAME,
            'stages': [dict(reentry_design.DEORBIT_STAGE)], 'heatshield': dict(reentry_design.HEATSHIELD),
            'cargo_capacity_t': float(cargo_t)}


def entry_mass_t(product_t):
    """Worst case: full deorbit propellant left (est.)."""
    return CAPSULE_DRY_T + product_t + reentry_design.DEORBIT_STAGE['propellant_mass_t']


def deorbit_tof_hours(catalog, node=NODE):
    """Half period of the node-to-entry-perigee ellipse (same model as reentry_design.deorbit_tof_hours)."""
    r_a = next(n for n in catalog['nodes'] if n['id'] == node)['orbital_elements']['a']
    a = 0.5 * (r_a + 6371.0 + reentry_design.ENTRY_PERIGEE_KM)
    return max(1.0, round(math.pi * math.sqrt(a ** 3 / 398600.4418) / 3600.0, 3))


def cash_gate(cash, cost=L2_COST_USD):
    r = []
    if cash is None:
        return False, ['cash unknown']
    if cash < L2_MIN_CASH:
        r.append(f'cash {cash:,.0f} < L2 minimum {L2_MIN_CASH:,.0f}')
    if cash - cost < CASH_FLOOR:
        r.append(f'cash after {cash - cost:,.0f} < floor {CASH_FLOOR:,.0f}')
    if cost > STEP_FRAC * cash:
        r.append(f'cost {cost:,.0f} > 30% of cash')
    return not r, r


def build_actions(catalog, args):
    ok, why = cash_gate(args.cash)
    if not ok:
        raise SystemExit('build refused: ' + '; '.join(why))
    acts = [capsule_action(),
            {'kind': 'upload_flight_software', 'name': REENTRY_PROGRAM, 'phase': 'atmospheric_reentry',
             'source': (ROOT / 'programs' / f'{REENTRY_PROGRAM}.py').read_text()},
            {'kind': 'build_assembly', 'blueprint_id': zerog_factory.LIFTER_BLUEPRINT, 'node_id': HOME,
             'label': LIFTER_LABEL},
            {'kind': 'build_assembly', 'blueprint_id': reentry_design.NAME, 'node_id': HOME,
             'label': CAPSULE_KIT, 'packed': True, 'insured': True}]
    acts += [{'kind': 'spot_trade', 'node_id': HOME, 'commodity': c, 'delta_tonnes': t}
             for c, t in zerog_factory.FUEL.items()]
    acts += [{'kind': 'spot_trade', 'node_id': HOME, 'commodity': c, 'delta_tonnes': t}
             for c, t in inputs_t(catalog).items()]
    return acts


def launch_actions(catalog, args):
    if not args.lifter:
        raise SystemExit('launch needs --lifter asm-N')
    fuel = zerog_factory.FUEL
    return [{'kind': 'refuel_assembly', 'assembly_id': args.lifter,
             'lox_tonnes': fuel['lox'], 'lch4_tonnes': fuel['lch4'], 'lh2_tonnes': fuel['lh2']},
            {'kind': 'bind_flight_software', 'assembly_id': args.lifter, 'phase': 'ascent',
             'program_id': zerog_factory.ASCENT_PROGRAM},
            {'kind': 'bind_site_autonomy', 'assembly_id': args.lifter, 'program_id': LIFTER_SITE_PROGRAM},
            {'kind': 'launch_transit', 'assembly_id': args.lifter, 'destination_node': NODE,
             'launch_azimuth_deg': zerog.launch_geometry(catalog, NODE, HOME)['launch_azimuth_deg'],
             'kits': [CAPSULE_KIT], 'cargo': inputs_t(catalog), 'weather_override': False}]


def deploy_actions(catalog, args):
    return [{'kind': 'deploy_kit', 'kit_id': CAPSULE_KIT, 'label': CAPSULE_LABEL}]


def _inline_reentry_gate(fpa_deg, weather_clear, wind_shear_ms, insured, entry_mass_t, retro_fuel_t,
                         shear_limit_ms=6.16, chute_limit_t=14.0):
    r = []
    if fpa_deg is None or not -7.0 <= fpa_deg <= -2.0:
        r.append(f'FPA {fpa_deg} outside -7..-2')
    if weather_clear is not True:
        r.append('home weather not clear')
    if wind_shear_ms is None or wind_shear_ms > shear_limit_ms:
        r.append(f'wind shear {wind_shear_ms} > {shear_limit_ms} or unknown')
    if insured is not True:
        r.append('not insured')
    if entry_mass_t is None or (entry_mass_t > chute_limit_t and not (retro_fuel_t is not None and retro_fuel_t > 0)):
        r.append(f'entry mass {entry_mass_t} t over chute limit or unknown')
    return not r, r


def reentry_gate(**kw):
    try:
        from spacerace.zerog_gate import reentry_gate as gate
    except ImportError:
        gate = _inline_reentry_gate
    return gate(**kw)


def reentry_actions(catalog, args):
    if not args.capsule:
        raise SystemExit('reentry needs --capsule asm-C')
    t = args.product_t
    if t is None or t <= 0 or t > CAPSULE_CARGO_T:
        raise SystemExit(f'reentry refused: product_t {t} not in (0, {CAPSULE_CARGO_T}]')
    ok, why = reentry_gate(fpa_deg=args.fpa, weather_clear=args.weather == 'clear',
                           wind_shear_ms=args.wind_shear_ms, insured=args.insured,
                           entry_mass_t=entry_mass_t(t),
                           retro_fuel_t=None)
    if not ok:
        raise SystemExit('reentry refused: ' + '; '.join(why))
    go = reentry_design.return_launch_action(args.capsule, NODE, cargo={PRODUCT: t}, entry_fpa_deg=args.fpa,
                                             tof_hours=deorbit_tof_hours(catalog), destination_node=HOME)
    go['weather_override'] = False
    return [{'kind': 'bind_flight_software', 'assembly_id': args.capsule, 'phase': 'atmospheric_reentry',
             'program_id': REENTRY_PROGRAM}, go]


def sell_lots(tonnes, bid_usd_per_t, limit=LIMIT_USD_PER_T):
    """[(key, action, est_usd_per_t)] for lots <= LOT_T, stopping before the first lot whose est. fill
    (live bid moved by our own supply) falls below `limit`. spot_trade has no limit field (actions.md
    4.6, deny_unknown_fields), so the floor is enforced here, client side."""
    if tonnes is None or tonnes <= 0 or bid_usd_per_t is None:
        return []
    out, sold, i = [], 0.0, 0
    while tonnes - sold > 1e-9:
        q = round(min(LOT_T, tonnes - sold), 6)  # 6 dp: clean lots; a sub-micro-tonne remainder ends the loop below
        if q <= 0:
            break
        est = bid_usd_per_t / (1 + 0.65 * (sold + q) / QCAP_T)   # est.: price at end of the lot
        if est < limit:
            break
        out.append((sell_key(i), {'kind': 'spot_trade', 'node_id': HOME, 'commodity': PRODUCT,
                                  'delta_tonnes': -q}, est))
        sold, i = round(sold + q, 6), i + 1
    return out


def can_post(execute):
    return bool(execute) and spacerace.HOLD is False


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument('command', choices=['build', 'launch', 'deploy', 'reentry', 'sell'])
    p.add_argument('--execute', action='store_true')
    p.add_argument('--catalog', default=str(ROOT / 'fixtures' / 'v1_catalog.json'))
    p.add_argument('--cash', type=float)
    p.add_argument('--lifter')
    p.add_argument('--capsule')
    p.add_argument('--product-t', type=float)
    p.add_argument('--fpa', type=float, default=ENTRY_FPA_DEG)
    p.add_argument('--weather', help='home_weather clearance: clear | caution | scrub')
    p.add_argument('--wind-shear-ms', type=float)
    p.add_argument('--insured', action='store_true', help='capsule shows insured in a free read')
    p.add_argument('--tonnes', type=float)
    p.add_argument('--bid-usd-per-t', type=float)
    a = p.parse_args(argv)
    catalog = json.loads(Path(a.catalog).read_text())
    if a.command == 'sell':
        batches = [(k, [act]) for k, act, _ in sell_lots(a.tonnes, a.bid_usd_per_t)]
        if not batches:
            raise SystemExit('sell refused: no lot clears the limit (or tonnes/bid unknown)')
    else:
        fn = {'build': build_actions, 'launch': launch_actions, 'deploy': deploy_actions,
              'reentry': reentry_actions}[a.command]
        batches = [(KEYS[a.command], fn(catalog, a))]
    post = can_post(a.execute)
    for key, acts in batches:
        if not post:
            print(json.dumps({'dry_run': True, 'idempotency_key': key, 'actions': zerog_factory.redact(acts)}, indent=1))
            continue
        status, _ = zerog_factory.post_actions(key, acts)
        if status != 200:
            return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
