"""beam_site_v1b on the ONE-transmitter Earth-buildable station (frame_orbital + 1 SPT + 1 radiator + 1 solar_array,
8.65 t) survives the four required stands plus nominal in the beam surrogate. Without the solar_array the bus
never recharges (spt_feeds_bus=False worst case) and kessler wrecks it: the array is required, not optional."""
import os
import unittest

from spacerace.sim.beam_site import run_beam

SRC = open(os.path.join(os.path.dirname(__file__), '..', 'programs', 'beam_site_v1b.py')).read()
ONE = {"n_spt": 1, "battery_kwh": 50.0 + 60.0, "rad_cap_kw": 6.0 + 36.0 + 180.0, "base_draw_kw": 4.0 + 1.5,
       "spt_draw_kw": 12.0, "base_heat_kw": 3.0 + 2.0, "spt_heat_kw": 68.0, "m_proxy_t": 8.65}
STANDS = ("nominal", "kessler_debris", "orbital_conjunction", "cme_storm", "high_heat")


class Beam1Stands(unittest.TestCase):
    def test_one_transmitter_survives_required_stands(self):
        for sc in STANDS:
            for seed in (1, 2, 3, 4, 5):
                r = run_beam(SRC, sc, 300, seed, ONE)
                s = r['stats']
                self.assertTrue(r['success'], (sc, seed, r['reason']))
                self.assertGreaterEqual(s['min_health'], 0.75, (sc, seed))      # measured worst 0.753 (kessler)
                self.assertGreaterEqual(r['final']['health'], 0.9, (sc, seed))  # measured worst 0.911 (kessler)
                self.assertLessEqual(s['max_ops'], 300)                         # measured worst 285 (cme)
                self.assertLessEqual(s['tmax'], 340.0)                          # measured worst 331 (high_heat)
                self.assertGreaterEqual(s['avg_mwh'], 0.7 if sc == 'kessler_debris' else 1.3, (sc, seed))

    def test_no_solar_array_does_not_close(self):
        r = run_beam(SRC, 'kessler_debris', 300, 1, dict(ONE, solar_kw=0.0, m_proxy_t=7.8))
        self.assertLess(r['stats']['avg_mwh'], 0.01)


if __name__ == '__main__':
    unittest.main()
