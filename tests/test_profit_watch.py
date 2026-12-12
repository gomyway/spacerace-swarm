"""scripts/profit_watch.py: refuses metered endpoints, never posts, and ranks a fixed snapshot sanely. Offline."""
import copy
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
import profit_watch as pw  # noqa: E402

SEC = lambda base, sup, cap: {'base_price_usd': base, 'tick_world_supply': sup, 'demand_capacity': cap}
SNAP = {'tick': 2700, 'whoami': {'cash_usd': 2.0e6, 'net_economic_value': 2.5e6},
        'macro': {'orbital_compute': SEC(620, 200, 100), 'beamed_energy': SEC(480, 14, 126)},
        'nodes': {'leo_return': {'collision_risk_pct': 23.0, 'orbital_debris_t': 0.0, 'solar_flux': 0.94},
                  'sso_polar': {'collision_risk_pct': 100.0, 'orbital_debris_t': 72.0, 'solar_flux': 1.02}},
        'rfps': [{'id': 'r1', 'bid_deadline_tick': 2800, 'payout': 5e5, 'kind': 'x'}, {'id': 'old', 'bid_deadline_tick': 10}],
        'contracts': [{'id': 'ct-1', 'status': 'proposed', 'counterparty_id': 'co-36906', 'payment': 9000}]}


class Client:
    def __init__(self):
        self.calls = []

    def request(self, method, path, params=None):
        self.calls.append((method, path))
        return 200, {}


class ProfitWatchTest(unittest.TestCase):
    def test_metered_and_post_refused(self):
        c = Client()
        for path in ('/v1/company/telemetry', '/v1/company/state', '/v1/company/actions'):
            with self.assertRaises(PermissionError):
                pw.get(c, path)
        self.assertEqual(c.calls, [])

    def test_wear_and_price(self):
        self.assertAlmostEqual(pw.wear(0), 0.002)
        self.assertAlmostEqual(pw.wear(100), 0.0175)
        self.assertLess(pw.price_after(SNAP['macro']['orbital_compute'], 4.5), 620 / (1 + 0.65 * 2.0))

    def test_evaluate(self):
        rep = pw.report(SNAP, pw.evaluate(SNAP))
        names = [o['name'] for o in rep['opportunities']]
        self.assertIn('RFP r1 open (x)', names)
        self.assertNotIn('RFP old open (None)', names)
        self.assertEqual(rep['zero_cost_profitable'][0]['name'], 'accept contract ct-1')   # $9k, $0 cost
        sso = [o for o in rep['opportunities'] if 'sso_polar' in o['name']]
        self.assertTrue(all(o['ev_usd'] < 0 and not o['gate_open'] for o in sso))       # 100% risk never pays

    # ---- infra_value_usd and edge_pess_usd -------------------------------------------------------------------------
    def snap(self, tick=4900, supply=200.0):
        s = copy.deepcopy(SNAP)
        s['tick'] = tick
        s['macro']['orbital_compute']['tick_world_supply'] = supply
        s['macro']['zero_g_manufacturing'] = SEC(175_000, 2, 30)
        s['nodes']['leo_freeflyer'] = {'collision_risk_pct': 60.0, 'orbital_debris_t': 0.0}
        return s

    def tender_row(self, s, assets, node='leo_return', paid=True):
        h = pw.History()
        h.add(s)
        o = pw.appraise(s, h, 'orbital_compute', node, paid, True)
        return pw.infra_value(s, h, o, node, paid, True, assets)

    def test_tender_infra_needs_a_flow_kit_that_can_use_it(self):
        s, kit = self.snap(), {'label': 'compute-lt2', 'node_id': 'leo_return', 'health': 0.87}
        self.assertGreater(self.tender_row(s, [kit]), pw.TENDER_KIT * pw.APPRAISE)            # savings + own book
        self.assertEqual(self.tender_row(s, []), 0)                                           # nothing to repair
        self.assertEqual(self.tender_row(s, [dict(kit, node_id='leo_freeflyer')]), 0)         # kit elsewhere
        self.assertEqual(self.tender_row(s, [dict(kit, health=0.03)]), 0)                     # a wreck
        self.assertEqual(self.tender_row(s, [{'label': 'tender-kit-2', 'node_id': 'leo_return'}]), 0)
        self.assertEqual(self.tender_row(s, [{'label': 'zerog-lifter-1', 'node_id': 'leo_return'}]), 0)
        self.assertEqual(self.tender_row(self.snap(supply=1e6), [kit]), 0)                    # kit stays stowed: no use
        self.assertEqual(self.tender_row(self.snap(tick=pw.TICKS_TOTAL), [kit]), 0)           # no time left
        two = self.tender_row(s, [kit, dict(kit, label='compute-sat-2')])
        self.assertGreater(two, self.tender_row(s, [kit]))                                    # more users, more value

    def test_infra_monotonic_in_remaining_ticks(self):
        kit = {'label': 'compute-lt2', 'node_id': 'leo_return', 'health': 0.87}
        vals = [self.tender_row(self.snap(tick=t), [kit]) for t in range(pw.TICKS_TOTAL, -1, -240)]
        self.assertEqual(vals, sorted(vals))
        self.assertGreater(vals[-1], vals[1])

    def test_lifter_stow_value_only_for_a_new_lifter(self):
        s = self.snap()
        h = pw.History()
        h.add(s)
        rows = {o['name']: o for o in pw.appraisals(s, h, [{'label': 'zerog-lifter-1', 'node_id': 'earth_pad'}])}
        keep = round(pw.LIFTER_HULL * pw.APPRAISE * pw.STRESS['launch_ok'])
        self.assertEqual(rows['orbital_compute to leo_return']['infra_value_usd'], keep)
        self.assertEqual(rows['orbital_compute to leo_return (lifter paid)']['infra_value_usd'], 0)
        self.assertEqual(rows['rare_metals']['infra_value_usd'], 0)
        self.assertIsNone(rows['rare_metals']['edge_pess_usd'])

    def test_edge_pess_never_above_mean(self):
        rng = random.Random(7)
        for _ in range(300):
            s = self.snap(tick=rng.randint(0, pw.TICKS_TOTAL), supply=rng.uniform(0, 400))
            s['macro']['orbital_compute']['base_price_usd'] = rng.uniform(100, 4000)
            s['macro']['beamed_energy']['tick_world_supply'] = rng.uniform(0, 600)
            s['nodes']['leo_return']['collision_risk_pct'] = rng.uniform(0, 100)
            h = pw.History()
            h.add(s)
            for o in pw.appraisals(s, h, [{'label': 'beam-kit-pr1', 'node_id': 'leo_return', 'health': 0.9}]):
                if o['feasible']:
                    self.assertLessEqual(o['edge_pess_usd'], o['nev_delta_usd'], o['name'])
                    self.assertGreaterEqual(o['infra_value_usd'], 0, o['name'])
        # a deploying kit really loses something under stress (not just the clamp)
        s = self.snap(supply=50.0)
        h = pw.History()
        h.add(s)
        o = pw.appraise(s, h, 'orbital_compute', 'leo_return', True, True)
        self.assertEqual(o['policy'], 'deploy')
        self.assertLess(pw.appraise(s, h, 'orbital_compute', 'leo_return', True, True, stress=True), o['nev_delta_usd'] - 1000)

    # ---- one-transmitter beam station and learned params ------------------------------------------------------------
    def test_beam_is_the_buildable_one_transmitter_station(self):
        import json
        cat = json.load(open(os.path.join(os.path.dirname(__file__), '..', 'fixtures', 'v1_catalog.json')))
        cost = {m['kind']: m['import_cost'] for m in cat['modules']}
        self.assertEqual(sum(cost[k] for k in pw.BEAM_MODULES), sum(pw.BEAM_MODULES.values()))   # matches the catalog
        r = pw.RESOURCES['beamed_energy']
        self.assertAlmostEqual(r['kit'], 101_010, delta=1)
        self.assertAlmostEqual(r['units'], 1.43, delta=0.01)
        # break-even with a tender at 25 % risk is ~$200/MWh (book x (wear x repair frac + P_kill) / units)
        be = r['kit'] * pw.APPRAISE * (pw.wear(25) * pw.REPAIR_PARTS_FRAC + pw.P_KILL) / (r['units'] * (1 - pw.FEE))
        self.assertAlmostEqual(be, 200, delta=10)
        names = [o['name'] for o in pw.evaluate(SNAP)]
        self.assertIn('launch beam sat to leo_return (marginal cost)', names)
        self.assertFalse(any('beam x2' in n for n in names))

    def test_learned_params_replace_priors(self):
        s = self.snap()
        base = pw.History()
        base.add(s)
        self.assertAlmostEqual(base.wear(50), pw.wear(50))
        learned = pw.History(learned={'kill_rate': {'leo_return': {'mean': 0.01}}, 'wear': (0.001, 0.0001, 30)})
        learned.add(s)
        self.assertEqual(learned.hit_rate('leo_return'), 0.01)
        self.assertEqual(learned.hit_rate('leo_freeflyer'), base.hit_rate('leo_freeflyer'))   # node not learned
        self.assertAlmostEqual(learned.wear(50), 0.006)
        thin = pw.History(learned={'wear': (0.5, 0.5, 3)})                                     # under WEAR_MIN_N
        self.assertAlmostEqual(thin.wear(50), pw.wear(50))
        a, b = (pw.appraise(s, h, 'beamed_energy', 'leo_return', True, True) for h in (base, learned))
        self.assertIn('hit 10.0/1000', b['note'])
        self.assertNotEqual(a['nev_delta_usd'], b['nev_delta_usd'])
        flat = pw.History(learned={'wear': (0.001, 0.0, 30)})
        flat.add(s)
        self.assertIn(pw.max_risk(s, flat, 'beamed_energy', 'leo_return', True), (None, 100.0))


if __name__ == '__main__':
    unittest.main()
