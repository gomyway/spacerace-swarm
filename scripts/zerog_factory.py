"""Zero-g factory operations (team ancientscience): build, launch and deploy `ancientscience-zerog-1`.

    python3 scripts/zerog_factory.py plan                      # full action plan + cost estimate as JSON (no network)
    python3 scripts/zerog_factory.py build                     # dry run: prints the batch, posts nothing
    python3 scripts/zerog_factory.py build --execute           # L1: register blueprint, build packed kit, buy 3 batches of inputs
    python3 scripts/zerog_factory.py build --new-lifter        # L2-style: also build a lifter and buy its fuel
    python3 scripts/zerog_factory.py launch --lifter asm-N --execute    # refuel, bind programs, launch with the kit + feedstock
    python3 scripts/zerog_factory.py deploy --execute                   # deploy_kit at the factory node
    python3 scripts/zerog_factory.py deploy --factory asm-M --execute   # bind site autonomy + set the recipe

Nothing is posted without --execute, and --execute is refused while spacerace.HOLD is True. Posts go
through spacerace.client.Client (token handling, 429 retry). Idempotency keys are fixed, so a re-run
cannot double-buy, double-build or double-launch. The catalog is read from --catalog (default fixtures/v1_catalog.json), never fetched.
Standard library only; runs on macOS and Linux.
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import spacerace  # noqa: E402
from spacerace import zerog  # noqa: E402

HOME = 'earth_woomera'
LIFTER_BLUEPRINT = 'bp_starter_lifter_mk1'
LIFTER_LABEL = 'zerog-lifter-1'
KIT_LABEL = 'zerog-factory-kit-1'
FACTORY_LABEL = 'zerog-factory-1'
ASCENT_PROGRAM = 'ascent_v1'                # already uploaded by scripts/first_launch.py
# Starter Lifter tank load proven by first_launch.py (tank cap 520 t; 522 t was refused).
FUEL = {'lox': 414.0, 'lch4': 90.2, 'lh2': 15.7}
LIFTER_CARGO_T = 13.5                       # docs/DESIGN.md: ascent_v1 holds 13.5 t payload in the twin
LIFTER_BUILD_USD = 181171.0                 # docs/qualification.md, lifter-2
FUEL_USD = 103406.0                         # docs/qualification.md, one full fuel load
KEYS = {'build': 'ancientscience-zerog-build-v1',
        'launch': 'ancientscience-zerog-launch-v1',
        'deploy': 'ancientscience-zerog-deploy-v1',
        'commission': 'ancientscience-zerog-commission-v1'}


def post_actions(key, actions):
    if spacerace.HOLD:
        raise SystemExit('spacerace.HOLD is True: refusing to post')
    from spacerace.client import Client
    status, out = Client().request('POST', '/v1/company/actions',
                                   json={'idempotency_key': key, 'actions': actions})
    print(f'POST actions {key}: HTTP {status}')
    print(json.dumps(out, indent=1)[:6000])
    return status, out


def redact(actions):
    """Actions for printing: program sources replaced by their byte count."""
    out = []
    for a in actions:
        if 'source' in a:
            a = dict(a, source=f'<{len(a["source"].encode())} bytes>')
        out.append(a)
    return out


def site_source(name):
    path = ROOT / 'programs' / f'{name}.py'
    if not path.exists():
        raise SystemExit(f'site program {path} is missing: write it (or pass --site-program) before build')
    return path.read_text()


def blueprint(catalog, args):
    return zerog.factory_blueprint(catalog, battery=args.battery)


def cargo_manifest(catalog, args):
    """Feedstock that rides with the kit: args.batches whole runs, refused if kit + feed > lifter cargo."""
    kit_t = zerog.factory_mass_t(catalog, blueprint(catalog, args))
    per_run = sum(zerog.recipes(catalog)[args.recipe]['inputs'].values())
    feed_t = round(args.batches * per_run, 3)
    if kit_t + feed_t > args.lifter_cargo_t + 1e-9:
        raise SystemExit(f'kit {kit_t} t + {args.batches} batches {feed_t} t exceeds {args.lifter_cargo_t} t')
    return zerog.feedstock_plan(catalog, args.recipe, feed_t)


def build_actions(catalog, args):
    plan = cargo_manifest(catalog, args)
    actions = [blueprint(catalog, args)]
    if args.new_lifter:  # L1 flies the already-built, already-fuelled zerog-lifter-1
        actions.append({'kind': 'build_assembly', 'blueprint_id': LIFTER_BLUEPRINT, 'node_id': HOME,
                        'label': LIFTER_LABEL})
    actions += [{'kind': 'build_assembly', 'blueprint_id': zerog.BLUEPRINT_NAME, 'node_id': HOME,
                 'label': KIT_LABEL, 'packed': True},
                {'kind': 'upload_site_autonomy', 'name': args.site_program, 'source': site_source(args.site_program)}]
    if args.new_lifter:
        actions += [{'kind': 'spot_trade', 'node_id': 'earth', 'commodity': c, 'delta_tonnes': t}
                    for c, t in FUEL.items()]
    if plan['runs'] > 0:
        actions += zerog.feedstock_order(catalog, args.recipe, plan['payload_t'])
    return actions


def launch_actions(catalog, args):
    if not args.lifter:
        raise SystemExit('launch needs --lifter asm-N (the lifter assembly id from the build receipt)')
    geo = zerog.launch_geometry(catalog, args.node, HOME)
    plan = cargo_manifest(catalog, args)
    go = {'kind': 'launch_transit', 'assembly_id': args.lifter, 'destination_node': args.node,
          'launch_azimuth_deg': geo['launch_azimuth_deg'], 'kits': [KIT_LABEL], 'weather_override': False}
    if plan['runs'] > 0:
        go['cargo'] = plan['inputs_t']
    return [
        {'kind': 'refuel_assembly', 'assembly_id': args.lifter,
         'lox_tonnes': FUEL['lox'], 'lch4_tonnes': FUEL['lch4'], 'lh2_tonnes': FUEL['lh2']},
        {'kind': 'bind_flight_software', 'assembly_id': args.lifter, 'phase': 'ascent', 'program_id': ASCENT_PROGRAM},
        # Rule (docs/DESIGN.md 3): every assembly gets a site program before it leaves the pad.
        {'kind': 'bind_site_autonomy', 'assembly_id': args.lifter, 'program_id': args.lifter_site_program},
        go]


def deploy_actions(catalog, args):
    return [{'kind': 'deploy_kit', 'kit_id': KIT_LABEL, 'label': FACTORY_LABEL}]


def commission_actions(catalog, args):
    if not args.factory:
        raise SystemExit('commission needs --factory asm-M (the factory assembly id from the deploy receipt)')
    return [{'kind': 'bind_site_autonomy', 'assembly_id': args.factory, 'program_id': args.site_program},
            {'kind': 'set_policy', 'assembly_id': args.factory, 'recipe': args.recipe,
             'duty_cycle': 1.0, 'priority': 1, 'enabled': True}]


def plan(catalog, args):
    macro = catalog.get('macro_economy')
    bp = blueprint(catalog, args)
    ride = cargo_manifest(catalog, args)
    full = zerog.feedstock_plan(catalog, args.recipe, args.payload_t)
    ride_cost = zerog.feedstock_cost(catalog, zerog.feedstock_order(catalog, args.recipe, ride['payload_t']))
    full_order = zerog.feedstock_order(catalog, args.recipe, args.payload_t)
    full_cost = zerog.feedstock_cost(catalog, full_order)
    product, out_t = next(iter(full['outputs_t'].items()))
    revenue = out_t * zerog.export_price(catalog, product, macro, extra_supply_t=out_t)
    kit_cost = zerog.factory_build_cost(catalog, bp, HOME)
    lifter_usd = LIFTER_BUILD_USD + FUEL_USD if args.new_lifter else 0.0
    steps = [('build', KEYS['build'], build_actions), ('launch', KEYS['launch'], launch_actions),
             ('deploy', KEYS['deploy'], deploy_actions), ('commission', KEYS['commission'], commission_actions)]
    args.lifter = args.lifter or '<lifter asm id from build receipt>'
    args.factory = args.factory or '<factory asm id from deploy receipt>'
    return {
        'node': args.node,
        'blueprint': bp,
        'kit_mass_t': zerog.factory_mass_t(catalog, bp),
        'budget_duty_1.0': zerog.power_heat_budget(catalog, bp, args.recipe, 1.0),
        'budget_duty_1.5': zerog.power_heat_budget(catalog, bp, args.recipe, 1.5),
        'launch_geometry': zerog.launch_geometry(catalog, args.node, HOME),
        'recipe': args.recipe,
        'recipe_margins': [zerog.recipe_margin(catalog, r, macro) for r in zerog.best_recipe(catalog, macro)['ranking']],
        'feedstock_with_kit': ride,
        'resupply_flight': {
            'feedstock': full, 'buy_actions': full_order, 'feedstock_cost_usd': full_cost,
            'sell_actions_after_reentry': zerog.sell_actions(product, out_t),
            'revenue_usd_at_clearing_price': round(revenue, 2),
            'lifter_and_fuel_usd': LIFTER_BUILD_USD + FUEL_USD,
            'margin_after_launch_usd': round(revenue - full_cost - LIFTER_BUILD_USD - FUEL_USD, 2),
            'not_included': 'reentry capsule build and flight (programs/reentry_v1.py)',
        },
        'cost_estimate_usd': {
            'factory_kit': kit_cost, 'lifter_and_fuel': lifter_usd,
            'feedstock_with_kit': ride_cost,
            'total_first_flight': round(kit_cost + lifter_usd + ride_cost, 2),
        },
        'steps': [{'step': name, 'idempotency_key': key, 'actions': redact(fn(catalog, args))}
                  for name, key, fn in steps],
    }


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument('command', nargs='?', default='plan', choices=['plan', 'build', 'launch', 'deploy'])
    p.add_argument('--execute', action='store_true', help='POST the batch (default: print it only)')
    p.add_argument('--catalog', default=str(ROOT / 'fixtures' / 'v1_catalog.json'))
    p.add_argument('--recipe', default=zerog.DEFAULT_RECIPE)
    p.add_argument('--batches', type=int, default=zerog.L1_BATCHES, help='recipe runs of inputs riding with the kit')
    p.add_argument('--battery', action='store_true', help='add a battery_bank to the factory (costs ~a batch)')
    p.add_argument('--new-lifter', action='store_true', help='build a new lifter and buy its fuel in the build step')
    p.add_argument('--node', default=zerog.FACTORY_NODE)
    p.add_argument('--payload-t', type=float, default=zerog.PAYLOAD_T, help='feedstock per resupply flight')
    p.add_argument('--lifter-cargo-t', type=float, default=LIFTER_CARGO_T)
    p.add_argument('--lifter', help='lifter assembly id (asm-N) from the build receipt')
    p.add_argument('--factory', help='factory assembly id (asm-M) from the deploy receipt')
    p.add_argument('--site-program', default='zerog_site_v1', help='programs/<name>.py, bound to the factory')
    p.add_argument('--lifter-site-program', default='compute_site_v1e', help='uploaded site program for the lifter')
    args = p.parse_args(argv)
    with open(args.catalog) as f:
        catalog = json.load(f)
    if args.execute and spacerace.HOLD:
        raise SystemExit('spacerace.HOLD is True: --execute refused (dry run without it)')

    if args.command == 'plan':
        print(json.dumps(plan(catalog, args), indent=1))
        return 0
    step = args.command
    if step == 'deploy' and args.factory:
        step = 'commission'
    actions = {'build': build_actions, 'launch': launch_actions, 'deploy': deploy_actions,
               'commission': commission_actions}[step](catalog, args)
    if not args.execute:
        print(json.dumps({'dry_run': True, 'step': step, 'idempotency_key': KEYS[step],
                          'actions': redact(actions)}, indent=1))
        return 0
    status, _ = post_actions(KEYS[step], actions)
    return 0 if status == 200 else 1


if __name__ == '__main__':
    sys.exit(main())
