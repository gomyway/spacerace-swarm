"""Amended launch window (issue #5): median risk <= 45 % of 10 reads, debris <= 4 t, no impacts at the node for 20 ticks."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'scripts'))
from preflight import check_destination  # noqa: E402


def cat(debris=0.0, impacts=(), tick=3000):
    return {'tick': tick, 'recent_impacts': list(impacts),
            'nodes': [{'id': 'leo_return', 'collision_risk_pct': 30.0, 'orbital_debris_t': debris,
                       'orbital_elements': {'inc_deg': 51.64}}]}


def ok(c, reads=None):
    return {name: passed for name, passed, _ in check_destination(c, 'leo_return', reads)}


class TestWindow(unittest.TestCase):
    def test_floor_band_passes(self):
        r = ok(cat(), [23, 36, 41, 30, 38, 44, 29, 33, 37, 40])
        self.assertTrue(r['destination collision risk'] and r['destination debris'] and r['destination quiet'])

    def test_median_not_one_spike(self):
        self.assertTrue(ok(cat(), [30] * 9 + [100])['destination collision risk'])
        self.assertFalse(ok(cat(), [30] * 4 + [60] * 6)['destination collision risk'])

    def test_debris(self):
        self.assertFalse(ok(cat(debris=4.1))['destination debris'])

    def test_recent_impact_blocks(self):
        hit = {'node_id': 'leo_return', 'tick': 2990}
        self.assertFalse(ok(cat(impacts=[hit]))['destination quiet'])
        self.assertTrue(ok(cat(impacts=[dict(hit, tick=2970)]))['destination quiet'])
        self.assertTrue(ok(cat(impacts=[dict(hit, node_id='sso_polar')]))['destination quiet'])


if __name__ == '__main__':
    unittest.main()
