"""ascent_v1b flies on both telemetry shapes: v18.4 (body_mu_m3_s2 present) and v18.3 (absent). Offline, local sim.

The v18.3 server killed ascent_v1 at T+0 (flt-68999, tick 7043, KeyError 'body_mu_m3_s2'): a lifter and a kit lost.
"""
import os
import unittest

from spacerace import vm_lint, vmcheck
from spacerace.sim import ascent as sim

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
V1 = open(os.path.join(ROOT, 'programs', 'ascent_v1.py')).read()
V1B = open(os.path.join(ROOT, 'programs', 'ascent_v1b.py')).read()
V183_EXTRA = ('apoapsis_m', 'periapsis_m', 'target_orb_vel_ms', 'max_accel_ms2', 'twr_local', 'stopping_dist_m')


def v183(step):
    """The same flight as the v18.3 server shows it: no body_mu_m3_s2, the pre-solved helpers present."""
    def wrapped(tel, mem):
        tel = {k: v for k, v in tel.items() if k != 'body_mu_m3_s2'}
        tel.update({k: 0.0 for k in V183_EXTRA})
        return step(tel, mem)
    return wrapped


class AscentV1b(unittest.TestCase):
    def test_same_orbit_with_and_without_body_mu(self):
        self.assertEqual(vmcheck.check(V1B, 'step'), [])
        self.assertEqual(vm_lint.lint(V1B), [])
        for payload, az in ((13.4, 46.36), (7.8, 90.0)):
            kw = dict(payload_t=payload, azimuth_deg=az, wind_shear_ms=6.16)
            old = sim.run_ascent(sim.load_step(V1), **kw)
            new = sim.run_ascent(sim.load_step(V1B), **kw)
            bare = sim.run_ascent(v183(sim.load_step(V1B)), **kw)
            self.assertTrue(old['success'] and new['success'] and bare['success'], (old['reason'], new['reason'], bare['reason']))
            for r in (new, bare):   # same guidance: the orbit matches ascent_v1's to within 1 km
                self.assertAlmostEqual(r['final']['periapsis_m'], old['final']['periapsis_m'], delta=1000.0)
                self.assertAlmostEqual(r['final']['apoapsis_m'], old['final']['apoapsis_m'], delta=1000.0)
        with self.assertRaises(Exception):   # the failure that cost the flight, reproduced on ascent_v1
            v183(sim.load_step(V1))({'r_m': 6.4e6, 'alt_m': 0.0, 'stage_idx': 0, 'body_radius_m': 6.371e6}, {})


if __name__ == '__main__':
    unittest.main()
