"""scripts/profit_watch.py: refuses metered endpoints, never posts, and ranks a fixed snapshot sanely. Offline."""
import os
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


if __name__ == '__main__':
    unittest.main()
