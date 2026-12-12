import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
import meo_compute as m


class MeoComputeTest(unittest.TestCase):
    def test_hohmann_matches_textbook(self):
        dv, tof = m.hohmann(400.0, 20200.0, 0.0)
        self.assertAlmostEqual(dv, 3440, delta=60)      # LEO 400 km -> 20,200 km, coplanar
        self.assertAlmostEqual(tof, 2.98, delta=0.05)   # half the transfer-ellipse period

    def test_plane_change_includes_raan(self):
        self.assertAlmostEqual(m.plane_angle_deg(), 52.63, delta=0.05)   # normals of (51.64, 112) and (55, 45)
        self.assertAlmostEqual(m.plane_angle_deg((51.64, 0.0), (55.0, 0.0)), 3.36, delta=0.01)

    def test_current_design_is_refused_as_infeasible(self):
        ok, need = m.feasible()
        self.assertFalse(ok)                              # ~5 km/s needs >20 t; tank is 12 t
        self.assertGreater(need, 20.0)

    def test_batches_are_fixed_and_complete(self):
        b = m.batches()
        self.assertEqual(list(b), ['build', 'launch', 'handoff', 'climb', 'scrap'])
        self.assertEqual(len({k for k, _ in b.values()}), 5)
        refuel = b['handoff'][1][2]
        self.assertAlmostEqual(refuel['lh2_tonnes'] / (refuel['lox_tonnes'] + refuel['lh2_tonnes']), 0.143, delta=0.005)
        self.assertFalse(b['launch'][1][3]['weather_override'])
        self.assertIn('tof_hours', b['climb'][1][0])


if __name__ == '__main__':
    unittest.main()
