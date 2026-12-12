"""Planned zero-g return capsule lands safely in the local reentry sim (no network).

PYTHONPATH=. python3 tests/test_reentry_sweep.py -v
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'scripts'))
import reentry_sweep as S  # noqa: E402
from spacerace.sim import reentry as R

PLAN = S.CASES['plan 9.7t (3.6t product)']


class ReentrySweep(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.step = staticmethod(R.load_step(S.PROG))

    def test_planned_config_lands(self):
        # plan: 9.7 t, FPA -4.0, live shear up to the stand case 6.16 m/s, 40 seeds each
        for shear in (0.0, 3.0, 6.16):
            c = S.run_cell(self.step, PLAN, -4.0, shear, 40)
            self.assertGreaterEqual(c['p_ok'], 0.95, (shear, c))
            self.assertLessEqual(c['td_p95'], S.TD_LIMIT, (shear, c))
            self.assertLess(c['peak_g'], R.G_LIMIT, (shear, c))
        self.assertIs(R.wind, S._orig_wind)   # sim's wind restored

    def test_worst_case_documented(self):
        # Worst case: 13.4 t at max shear 52 m/s (weather_override level). Surface drift
        # (0.32 x shear ~17 m/s) under chutes alone breaks the 8 m/s touchdown limit -> hold on weather.
        c = S.run_cell(self.step, S.CASES['worst 13.4t'], -5.0, 52.0, 20)
        self.assertLess(c['p_ok'], 0.5, c)
        self.assertGreater(c['td_p50'], S.TD_LIMIT, c)


if __name__ == '__main__':
    unittest.main()
