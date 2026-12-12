"""Zero-g factory calculators and the operations script, against the 2026-12-12 fixtures.

python3 -m unittest tests.test_zerog -v   (standard library only; any socket connect fails the run)
"""
import contextlib
import importlib.util
import io
import json
import os
import socket
import unittest
import urllib.request

from spacerace import zerog


def _no_network(*a, **k):
    raise AssertionError('network access attempted')


socket.socket.connect = _no_network
socket.create_connection = _no_network
urllib.request.urlopen = _no_network

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ZERO_G = ['fabricate_zero_g_semiconductors', 'zblan_optical_fiber', 'zero_g_biopharma']


def fixture(name):
    with open(os.path.join(ROOT, 'fixtures', name)) as f:
        return json.load(f)


CATALOG = fixture('v1_catalog.json')
SCHEMA = fixture('v1_schema.json')
MODS = {m['kind']: m for m in CATALOG['modules']}


def action_fields(kind):
    """Allowed field names of an action kind per fixtures/v1_schema.json (deny_unknown_fields)."""
    for a in SCHEMA['actions']:
        if a['kind'] == kind:
            return set(a['fields']) | {'kind'}, set(a['required'])
    raise KeyError(kind)


def check_schema(test, actions):
    for a in actions:
        allowed, required = action_fields(a['kind'])
        test.assertLessEqual(set(a), allowed, a)
        test.assertLessEqual(required, set(a), a)


class Blueprint(unittest.TestCase):
    def setUp(self):
        self.bp = zerog.factory_blueprint(CATALOG)

    def test_shape(self):
        self.assertEqual(self.bp['kind'], 'register_blueprint')
        self.assertEqual(self.bp['name'], 'ancientscience-zerog-1')
        self.assertEqual(self.bp['frame'], 'frame_orbital')
        self.assertEqual(self.bp['modules'].count('shipyard_core'), 1)
        self.assertEqual(self.bp['modules'], ['shipyard_core', 'solar_array', 'radiator'])  # agreed plan: no battery
        self.assertIn('battery_bank', zerog.factory_blueprint(CATALOG, battery=True)['modules'])
        self.assertLessEqual(set(self.bp['modules']), set(SCHEMA['enums']['modules']))
        check_schema(self, [self.bp])

    def test_mass_and_slots(self):
        mass = zerog.factory_mass_t(CATALOG, self.bp)
        self.assertAlmostEqual(mass, sum(MODS[k]['mass_t'] for k in [self.bp['frame']] + self.bp['modules']))
        self.assertAlmostEqual(mass, 9.05)
        self.assertAlmostEqual(zerog.factory_build_cost(CATALOG, self.bp), 100100.0)  # 110k x 0.91
        self.assertLessEqual(len(self.bp['modules']), MODS['frame_orbital']['slot_capacity'])

    def test_mass_matches_flown_compute_kit(self):
        compute = {'frame': 'frame_orbital', 'modules': ['compute_cluster'] + ['solar_array'] * 3
                   + ['battery_bank'] + ['radiator'] * 2}
        self.assertAlmostEqual(zerog.factory_mass_t(CATALOG, compute), 11.95)       # logged as 11.9 t
        self.assertAlmostEqual(zerog.factory_build_cost(CATALOG, compute), 168350.0)  # docs/qualification.md

    def test_power_and_heat_close(self):
        for duty in (1.0, 1.5):
            b = zerog.power_heat_budget(CATALOG, self.bp, duty_cycle=duty)
            self.assertTrue(b['power_ok'] and b['heat_ok'], b)
            self.assertAlmostEqual(b['solar_avg_kw'], b['solar_peak_kw'] * 0.66)
            self.assertGreaterEqual(b['solar_avg_kw'], b['draw_kw'])
            self.assertGreaterEqual(b['heat_reject_kw'], b['heat_gen_kw'])
        b = zerog.power_heat_budget(CATALOG, self.bp)
        self.assertGreaterEqual(b['power_margin'], 1.5)
        self.assertLess(b['eclipse_hours'], 8.64)  # no battery: frame + core storage only
        b = zerog.power_heat_budget(CATALOG, zerog.factory_blueprint(CATALOG, battery=True))
        self.assertGreaterEqual(b['eclipse_hours'], 8.64)  # battery carries a whole dark tick
        # the draw covers at least frame + core at the worst recipe multiplier
        self.assertGreaterEqual(b['draw_kw'], (4.0 + 24.0) * 1.4)

    def test_budget_detects_shortfall(self):
        dark = dict(self.bp, modules=[m for m in self.bp['modules'] if m != 'solar_array'])
        self.assertFalse(zerog.power_heat_budget(CATALOG, dark)['power_ok'])
        hot = dict(self.bp, modules=[m for m in self.bp['modules'] if m != 'radiator'])
        self.assertFalse(zerog.power_heat_budget(CATALOG, hot)['heat_ok'])

    def test_mass_cap_enforced(self):
        with self.assertRaises(ValueError):
            zerog.factory_blueprint(CATALOG, max_mass_t=9.0)

    def test_deterministic(self):
        self.assertEqual(self.bp, zerog.factory_blueprint(CATALOG))


class Margins(unittest.TestCase):
    def test_zero_g_recipes(self):
        self.assertEqual(zerog.zero_g_recipes(CATALOG), sorted(ZERO_G))

    def test_zblan_margin_by_hand(self):
        m = zerog.recipe_margin(CATALOG, 'zblan_optical_fiber')
        # Woomera mids: refined_rare 58,500, silicon 1,800 x 0.91; ask = 1.07 x mid; zblan 175,000.
        cost = 1.07 * (0.45 * 58500.0 + 0.7 * 1800.0 * 0.91)
        self.assertAlmostEqual(m['inputs_cost_usd'], round(cost, 2), places=2)
        self.assertAlmostEqual(m['output_value_usd'], 0.6 * 175000.0, places=2)
        self.assertAlmostEqual(m['margin_per_run_usd'], round(105000.0 - cost, 2), places=2)
        self.assertAlmostEqual(m['margin_per_feedstock_t_usd'], round((105000.0 - cost) / 1.15, 2), places=2)
        self.assertAlmostEqual(m['feedstock_t_per_run'], 1.15)

    def test_all_zero_g_recipes_profitable(self):
        for rid in ZERO_G:
            m = zerog.recipe_margin(CATALOG, rid)
            self.assertGreater(m['margin_per_run_usd'], 0, rid)
            self.assertGreater(m['value_multiple'], 2.0, rid)

    def test_macro_index_scales_output_only(self):
        base = zerog.recipe_margin(CATALOG, 'zero_g_biopharma')
        same = zerog.recipe_margin(CATALOG, 'zero_g_biopharma', CATALOG['macro_economy'])
        self.assertEqual(base, same)  # fixture sector clears at base price
        sector = dict(CATALOG['macro_economy']['sectors']['zero_g_manufacturing'], clearing_price_usd=87500.0)
        for macro in (sector, {'zero_g_manufacturing': sector}, {'sectors': {'zero_g_manufacturing': sector}}):
            half = zerog.recipe_margin(CATALOG, 'zero_g_biopharma', macro)
            self.assertAlmostEqual(half['price_index'], 0.5)
            self.assertAlmostEqual(half['output_value_usd'], base['output_value_usd'] / 2, places=2)
            self.assertEqual(half['inputs_cost_usd'], base['inputs_cost_usd'])
        with self.assertRaises(KeyError):
            zerog.recipe_margin(CATALOG, 'zero_g_biopharma', {'sectors': {}})

    def test_export_price_follows_demand_curve(self):
        macro = CATALOG['macro_economy']
        cap = macro['sectors']['zero_g_manufacturing']['demand_capacity']
        self.assertAlmostEqual(zerog.export_price(CATALOG, 'zblan_fiber', macro), 175000.0)
        self.assertAlmostEqual(zerog.export_price(CATALOG, 'zblan_fiber', macro, extra_supply_t=cap),
                               175000.0 / 1.65)

    def test_buy_cost_has_ask_and_impact(self):
        ask = zerog.earth_ask_price(CATALOG, 'refined_rare')
        self.assertAlmostEqual(ask, 58500.0 * 1.07)
        cost = zerog.buy_cost(CATALOG, 'refined_rare', 4.5)
        self.assertGreater(cost, ask * 4.5)
        self.assertLess(cost, ask * 4.5 * 1.02)

    def test_best_recipe(self):
        best = zerog.best_recipe(CATALOG)
        self.assertEqual(sorted(best['ranking']), sorted(ZERO_G))
        per_t = [zerog.recipe_margin(CATALOG, r)['margin_per_feedstock_t_usd'] for r in best['ranking']]
        self.assertEqual(per_t, sorted(per_t, reverse=True))
        self.assertEqual(best['recipe_id'], best['ranking'][0])
        self.assertEqual(best['recipe_id'], 'zero_g_biopharma')
        self.assertEqual(zerog.best_recipe(CATALOG, CATALOG['macro_economy'])['recipe_id'], best['recipe_id'])

    def test_unknown_recipe(self):
        with self.assertRaises(KeyError):
            zerog.recipe_margin(CATALOG, 'no_such_recipe')


class Orders(unittest.TestCase):
    def test_feedstock_fills_payload_in_ratio(self):
        for rid in ZERO_G:
            recipe = zerog.recipes(CATALOG)[rid]
            order = zerog.feedstock_order(CATALOG, rid)
            runs = zerog.feedstock_runs(CATALOG, rid)
            check_schema(self, order)
            bought = {}
            for a in order:
                self.assertEqual((a['kind'], a['node_id']), ('spot_trade', 'earth'))
                self.assertTrue(0 < a['delta_tonnes'] <= 500.0)
                bought[a['commodity']] = bought.get(a['commodity'], 0.0) + a['delta_tonnes']
            self.assertEqual(set(bought), set(recipe['inputs']))
            for c, per_run in recipe['inputs'].items():
                self.assertAlmostEqual(bought[c], per_run * runs, places=3)
            total = sum(bought.values())
            self.assertLessEqual(total, 12.0 + 1e-9)
            self.assertGreater(total + sum(recipe['inputs'].values()), 12.0)  # one more run would not fit
            self.assertGreaterEqual(runs, 1)

    def test_runs_by_hand(self):
        self.assertEqual(zerog.feedstock_runs(CATALOG, 'zblan_optical_fiber'), 10)       # 12 / 1.15
        self.assertEqual(zerog.feedstock_runs(CATALOG, 'zero_g_biopharma'), 9)           # 12 / 1.25
        self.assertEqual(zerog.feedstock_runs(CATALOG, 'zero_g_biopharma', 1.0), 0)
        self.assertEqual(zerog.feedstock_order(CATALOG, 'zero_g_biopharma', 1.0), [])
        plan = zerog.feedstock_plan(CATALOG, 'zblan_optical_fiber')
        self.assertEqual(plan['inputs_t'], {'refined_rare': 4.5, 'silicon': 7.0})
        self.assertEqual(plan['outputs_t'], {'zblan_fiber': 6.0})

    def test_big_payload_splits_at_500t(self):
        order = zerog.feedstock_order(CATALOG, 'zblan_optical_fiber', 2300.0)
        self.assertTrue(all(a['delta_tonnes'] <= 500.0 for a in order))
        silicon = [a['delta_tonnes'] for a in order if a['commodity'] == 'silicon']
        self.assertEqual(silicon, [500.0, 500.0, 400.0])
        self.assertLessEqual(len(order), 32)

    def test_feedstock_cost(self):
        order = zerog.feedstock_order(CATALOG, 'zblan_optical_fiber')
        flat = 10 * zerog.recipe_margin(CATALOG, 'zblan_optical_fiber')['inputs_cost_usd']
        cost = zerog.feedstock_cost(CATALOG, order)
        self.assertGreater(cost, flat)
        self.assertLess(cost, flat * 1.03)

    def test_sell_actions(self):
        sells = zerog.sell_actions('zblan_fiber', 6.0)
        self.assertEqual(sells, [{'kind': 'spot_trade', 'node_id': 'earth', 'commodity': 'zblan_fiber',
                                  'delta_tonnes': -6.0}])
        check_schema(self, sells)
        big = zerog.sell_actions('zero_g_biopharma', 1200.0)
        self.assertEqual([a['delta_tonnes'] for a in big], [-500.0, -500.0, -200.0])
        with self.assertRaises(ValueError):
            zerog.sell_actions('lox', 5.0)
        with self.assertRaises(ValueError):
            zerog.sell_actions('zblan_fiber', 0.0)


class Geometry(unittest.TestCase):
    def test_freeflyer_needs_plane_change_from_woomera(self):
        g = zerog.launch_geometry(CATALOG, 'leo_freeflyer')
        self.assertEqual(g['launch_azimuth_deg'], 90.0)
        self.assertFalse(g['direct_ascent'])
        self.assertAlmostEqual(g['inc_achieved_deg'], 30.955, places=2)
        self.assertTrue(250.0 < g['dv_plane_ms'] < 400.0, g)

    def test_default_node_is_freeflyer_due_east(self):
        self.assertEqual(zerog.FACTORY_NODE, 'leo_freeflyer')
        g = zerog.launch_geometry(CATALOG)
        self.assertEqual((g['node_id'], g['launch_azimuth_deg']), ('leo_freeflyer', 90.0))
        self.assertAlmostEqual(g['inc_achieved_deg'] - g['inc_target_deg'], 2.455, places=2)

    def test_leo_return_matches_flown_azimuth(self):
        g = zerog.launch_geometry(CATALOG, 'leo_return')
        self.assertAlmostEqual(g['launch_azimuth_deg'], 46.36, places=2)  # docs/qualification.md
        self.assertTrue(g['direct_ascent'])
        self.assertAlmostEqual(g['dv_plane_ms'], 0.0, places=0)


class Script(unittest.TestCase):
    """scripts/zerog_factory.py without --execute: prints plans, never opens a socket."""

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location('zerog_factory',
                                                      os.path.join(ROOT, 'scripts', 'zerog_factory.py'))
        cls.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.mod)
        cls.mod.site_source = lambda name: 'def step_site(telem, mem):\n    return {}\n'
        cls.post_actions = staticmethod(cls.mod.post_actions)
        cls.mod.post_actions = _no_network

    def run_cli(self, *argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = self.mod.main(list(argv))
        self.assertEqual(code, 0)
        return json.loads(buf.getvalue())

    def test_plan_is_default_and_valid(self):
        plan = self.run_cli()
        self.assertEqual(plan, self.run_cli('plan'))
        self.assertEqual([s['step'] for s in plan['steps']], ['build', 'launch', 'deploy', 'commission'])
        keys = [s['idempotency_key'] for s in plan['steps']]
        self.assertEqual(len(set(keys)), 4)
        for s in plan['steps']:
            self.assertLessEqual(len(s['actions']), 64)
            check_schema(self, s['actions'])
        self.assertAlmostEqual(plan['kit_mass_t'], 9.05)
        self.assertEqual(plan['recipe'], 'zero_g_biopharma')
        self.assertEqual(plan['feedstock_with_kit']['runs'], 3)
        self.assertEqual(plan['feedstock_with_kit']['inputs_t'],
                         {'refined_rare': 0.75, 'silicon': 0.6, 'water_ice': 2.4})
        cost = plan['cost_estimate_usd']
        self.assertEqual(cost['lifter_and_fuel'], 0.0)  # L1 flies the existing zerog-lifter-1
        self.assertTrue(140000 < cost['total_first_flight'] < 160000, cost)  # est. kit 100.1k + inputs ~48k
        launch = plan['steps'][1]['actions'][-1]
        self.assertEqual(launch['kind'], 'launch_transit')
        self.assertEqual(launch['destination_node'], 'leo_freeflyer')
        self.assertEqual(launch['launch_azimuth_deg'], 90.0)
        self.assertEqual(launch['kits'], ['zerog-factory-kit-1'])
        self.assertLessEqual(plan['kit_mass_t'] + sum(launch.get('cargo', {}).values()), 13.5 + 1e-9)
        # every tonne of cargo on the launch was bought in the build step
        bought = {a['commodity']: a['delta_tonnes'] for a in plan['steps'][0]['actions'] if a['kind'] == 'spot_trade'}
        for c, t in launch.get('cargo', {}).items():
            self.assertAlmostEqual(bought[c], t)

    def test_dry_runs_do_not_post(self):
        build = self.run_cli('build')
        self.assertTrue(build['dry_run'])
        self.assertEqual(build['idempotency_key'], 'ancientscience-zerog-build-v1')
        self.assertEqual(build['actions'][0]['kind'], 'register_blueprint')
        launch = self.run_cli('launch', '--lifter', 'asm-1')
        self.assertEqual([a['kind'] for a in launch['actions']],
                         ['refuel_assembly', 'bind_flight_software', 'bind_site_autonomy', 'launch_transit'])
        deploy = self.run_cli('deploy')
        self.assertEqual([a['kind'] for a in deploy['actions']], ['deploy_kit'])
        commission = self.run_cli('deploy', '--factory', 'asm-2')
        self.assertEqual([a['kind'] for a in commission['actions']], ['bind_site_autonomy', 'set_policy'])
        self.assertNotEqual(deploy['idempotency_key'], commission['idempotency_key'])

    def test_build_lifter_only_on_request(self):
        kinds = lambda b: [(a['kind'], a.get('label', a.get('commodity'))) for a in b['actions']]
        l1 = kinds(self.run_cli('build'))
        self.assertNotIn(('build_assembly', 'zerog-lifter-1'), l1)
        self.assertFalse(any(c in ('lox', 'lch4', 'lh2') for _, c in l1))
        l2 = kinds(self.run_cli('build', '--new-lifter'))
        self.assertIn(('build_assembly', 'zerog-lifter-1'), l2)
        self.assertIn(('spot_trade', 'lox'), l2)

    def test_batches_must_fit_lifter(self):
        self.assertEqual(self.run_cli('plan', '--batches', '1', '--battery')['feedstock_with_kit']['runs'], 1)
        for argv in (['--batches', '4'], ['--battery']):  # 9.05 + 5.0 and 11.05 + 3.75 > 13.5 t
            with self.assertRaises(SystemExit):
                self.mod.main(['plan'] + argv)

    def test_execute_refused_under_hold(self):
        import spacerace
        self.assertTrue(spacerace.HOLD)
        with self.assertRaises(SystemExit):
            self.mod.main(['build', '--execute'])
        with self.assertRaises(SystemExit):
            self.post_actions('k', [])

    def test_posts_route_through_client(self):
        import spacerace
        import spacerace.client
        sent = []

        class Fake:
            def request(self, method, path, params=None, json=None):
                sent.append((method, path, json))
                return 200, {}
        orig = spacerace.client.Client
        spacerace.HOLD, spacerace.client.Client = False, Fake
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                self.post_actions('ancientscience-zerog-build-v1', [{'kind': 'x'}])
        finally:
            spacerace.HOLD, spacerace.client.Client = True, orig
        self.assertEqual(sent, [('POST', '/v1/company/actions',
                                 {'idempotency_key': 'ancientscience-zerog-build-v1', 'actions': [{'kind': 'x'}]})])

    def test_launch_requires_lifter_id(self):
        with self.assertRaises(SystemExit):
            self.mod.main(['launch'])


if __name__ == '__main__':
    unittest.main()
