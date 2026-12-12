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

    def test_fuel_fits_frame_tank_and_lifter_leftover(self):
        need = m.prop_needed_t(m.hohmann()[0]) * m.MARGIN
        self.assertLess(need, 16.0)                     # worst-case lifter leftover with a 9.5 t payload
        self.assertLess(need, 18.0)                     # frame_orbital propellant capacity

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
