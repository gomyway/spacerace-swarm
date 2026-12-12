"""Offline checks for scripts/geo_beam.py (stdlib only, no network)."""
import json
import os
import sys
import unittest

ROOT = os.path.join(os.path.dirname(__file__), '..')
sys.path.insert(0, os.path.join(ROOT, 'scripts'))
import geo_beam  # noqa: E402

CAT = json.load(open(os.path.join(ROOT, 'fixtures', 'v1_catalog.json')))


class GeoBeam(unittest.TestCase):
    def test_plane_change_is_the_angle_between_normals(self):
        p = geo_beam.plan(CAT)
        self.assertTrue(50.0 < p['plane_deg'] < 53.0, p['plane_deg'])   # not the 51.4 deg inclination gap by luck

    def test_fits_the_lifter_in_both_cases(self):
        p = geo_beam.plan(CAT)
        self.assertEqual(p['dry_t'], 9.7)
        self.assertTrue(4500 < p['cases']['impulsive']['dv_ms'] < 5200)
        self.assertTrue(7000 < p['cases']['spiral']['dv_ms'] < 8500)
        self.assertTrue(p['cases']['impulsive']['fits'] and p['cases']['spiral']['fits'])
        self.assertGreater(p['reject_kw'], p['heat_kw'])

    def test_says_it_cannot_be_built_on_earth(self):
        p = geo_beam.plan(CAT)
        self.assertFalse(p['buildable_on_earth'])
        src = open(os.path.join(ROOT, 'scripts', 'geo_beam.py')).read()
        self.assertNotIn('/v1/company/actions', src)


if __name__ == '__main__':
    unittest.main()
