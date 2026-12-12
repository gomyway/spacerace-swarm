"""Offline tests for spacerace.fleet_econ.  python3 -m unittest discover -s tests -p test_fleet_econ.py -v"""
import io
import json
import os
import socket
import tempfile
import unittest
from contextlib import redirect_stdout

from spacerace import fleet_econ as fe


def _no_network(*a, **k):
    raise AssertionError('network access attempted')


socket.socket.connect = _no_network
socket.create_connection = _no_network

with open(fe.DEFAULT_CATALOG) as f:
    CAT = json.load(f)
with open(fe.DEFAULT_LIFTER) as f:
    LIFTER = json.load(f)


def macro(q_compute=276.0, q_beam=29.0):
    return {'sectors': {
        'orbital_compute': {'base_price_usd': 620.0, 'demand_capacity': 92.0, 'tick_world_supply': q_compute},
        'beamed_energy': {'base_price_usd': 480.0, 'demand_capacity': 117.0, 'tick_world_supply': q_beam}}}


class FleetEcon(unittest.TestCase):
    def test_price_curve_matches_live_capture(self):
        # /v1/market/macro capture, tick 484 (docs/macro.json)
        live = {'macro_economy': {'sectors': {'orbital_compute': {
            'base_price_usd': 620.0, 'demand_capacity': 91.815, 'tick_world_supply': 0.9529576954685737,
            'clearing_price_usd': 615.8452496280237}}}}
        sec = fe.sectors(live)['orbital_compute']
        self.assertAlmostEqual(fe.price(sec, sec['tick_world_supply']), sec['clearing_price_usd'], places=3)
        self.assertAlmostEqual(fe.price(macro()['sectors']['orbital_compute'], 276.0), 620 / 2.95, places=6)

    def test_costs_match_receipts(self):
        c = fe.launch_cost('compute', CAT, LIFTER)
        self.assertAlmostEqual(c['lifter'], 181171, delta=1)
        self.assertAlmostEqual(c['kit'], 168350, delta=1)
        self.assertAlmostEqual(c['fuel'], 103406, delta=1)
        self.assertAlmostEqual(fe.launch_cost('beam', CAT, LIFTER)['kit'], 171080, delta=1)
        self.assertLess(fe.launch_cost('compute', CAT, LIFTER, booster_recovered=True)['lifter'], c['lifter'] * 0.6)

    def test_units(self):
        self.assertAlmostEqual(fe.units_per_tick('compute', CAT), 4.5 * 0.66)
        self.assertAlmostEqual(fe.units_per_tick('beam', CAT), 840 * 8.64 / 1000 * 0.62 * 0.66 * 0.66)

    def test_own_supply_lowers_price_and_marginal_value(self):
        sec = macro(q_beam=100.0)['sectors']['beamed_energy']
        u = fe.units_per_tick('beam', CAT)
        one = fe.our_revenue(sec, 0, [(0, u)], 0, 100)
        two = fe.our_revenue(sec, 0, [(0, u), (0, u)], 0, 100)
        self.assertAlmostEqual(one, 100 * u * fe.price(sec, 100 + u))
        self.assertLess(two - one, one)  # diminishing: second sat also cuts the first one's price
        self.assertEqual(fe.our_revenue(sec, 0, [(50, u)], 0, 50), 0)

    def test_plan_prefers_less_saturated_sector_and_stops(self):
        launches, totals = fe.plan(macro(), CAT, LIFTER, 3.4e6, 8700, {'compute': 1})
        self.assertEqual(launches[0]['type'], 'beam')
        self.assertTrue(all(x['marginal_value'] > 0 for x in launches))
        self.assertTrue(all(b['marginal_value'] <= a['marginal_value'] + 1e-6 for a, b in zip(launches, launches[1:])))
        self.assertLess(launches[-1]['online_tick'], 8700)
        # near the end nothing pays back
        self.assertEqual(fe.plan(macro(), CAT, LIFTER, 3.4e6, 400)[1]['launches'], 0)

    def test_reserve_floor_and_credit(self):
        kw = dict(cadence=1, lead=150)  # parallel pads: cash binds, not the pad
        no_credit, t0 = fe.plan(macro(), CAT, LIFTER, 1.5e6, 8700, reserve=6e5, **kw)
        self.assertEqual(sum(1 for x in no_credit if x['start_tick'] == 0), 1)
        self.assertTrue(all(x['credit_draw'] == 0 for x in no_credit))
        with_credit, t1 = fe.plan(macro(), CAT, LIFTER, 1.5e6, 8700, reserve=6e5, credit=True, **kw)
        self.assertGreater(t1['credit_drawn'], 0)
        self.assertLessEqual(t1['credit_drawn'], fe.CREDIT_CEILING)
        self.assertTrue(all(x['marginal_value'] > 0 for x in with_credit))

    def test_cli(self):
        with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False) as f:
            json.dump(macro(), f)
        buf = io.StringIO()
        with redirect_stdout(buf):
            fe.main(['--macro', f.name, '--cash', '3400000', '--ticks-left', '8700', '--json'])
        os.unlink(f.name)
        out = json.loads(buf.getvalue())
        self.assertGreater(out['totals']['launches'], 0)
        self.assertIn('payback_ticks', out['summary']['compute'])


if __name__ == '__main__':
    unittest.main()
