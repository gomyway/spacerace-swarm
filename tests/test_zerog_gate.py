"""Zero-g gate tests. Run: PYTHONPATH=. python3 tests/test_zerog_gate.py"""
import unittest

from spacerace import zerog_gate as G

GOOD = dict(median_risk=34.5, debris_t=0.0, new_impact=False, health=0.95, slope=-0.001,
            tender=False, duty=1.0, batches_done=1, u1_known=True, u2_known=True)


class Gates(unittest.TestCase):
    def test_launch_window(self):
        self.assertTrue(G.launch_window([45.0] * 10, 4.0, 20)[0])
        self.assertFalse(G.launch_window([45.1] * 10, 0, 20)[0])
        self.assertFalse(G.launch_window([30] * 10, 4.01, 20)[0])
        self.assertFalse(G.launch_window([30] * 10, 0, 19)[0])
        self.assertFalse(G.launch_window([30] * 9, 0, 20)[0])
        self.assertFalse(G.launch_window([30] * 9 + [None], 0, 20)[0])
        self.assertFalse(G.launch_window(None, 0, 20)[0])
        self.assertFalse(G.launch_window([30] * 10, None, 20)[0])
        self.assertFalse(G.launch_window([30] * 10, 0, None)[0])
        self.assertTrue(G.launch_window([90] * 4 + [0] * 6, 0, 20)[0])  # median, not mean
        ok, r = G.launch_window([50] * 10, 5, 0)
        self.assertEqual(len(r), 3)

    def test_lump_exposure(self):
        wear, pk = G.exposure(34.5, 20)
        self.assertAlmostEqual(wear, 0.14695)
        self.assertTrue(G.lump_exposure(34.5, 20)[0])
        self.assertFalse(G.lump_exposure(34.5, 21)[0])  # wear 0.154
        self.assertTrue(G.lump_exposure(0, 25)[0])  # pkill 0.0488
        self.assertFalse(G.lump_exposure(0, 26)[0])  # pkill 0.0507
        self.assertTrue(G.lump_exposure(0, 25, health=0.85)[0])  # wear 0.05 -> exactly 0.80
        self.assertFalse(G.lump_exposure(0, 25, health=0.849)[0])
        self.assertTrue(G.lump_exposure(0, 0)[0])
        for bad in ((None, 10), (30, None), (30, -1)):
            self.assertFalse(G.lump_exposure(*bad)[0])
        self.assertFalse(G.lump_exposure(30, 10, health=None)[0])

    def test_factory_action(self):
        self.assertEqual(G.factory_action(GOOD), ("run", []))
        self.assertEqual(G.factory_action(dict(GOOD, batches_done=0, u1_known=None, u2_known=None))[0], "run")
        cases = [("median_risk", 45.0, "run"), ("median_risk", 45.1, "stow"), ("median_risk", None, "stow"),
                 ("median_risk", 0, "run"), ("debris_t", 2.0, "run"), ("debris_t", 2.01, "stow"),
                 ("new_impact", True, "stow"), ("new_impact", None, "stow"),
                 ("health", 0.80, "run"), ("health", 0.799, "stow"), ("health", None, "stow"),
                 ("health", 0.49, "write_off"), ("health", 0.50, "stow"),
                 ("slope", -0.006, "stow"), ("slope", -0.0059, "run"), ("slope", 0, "run"),
                 ("duty", 0, "stow"), ("duty", None, "stow"),
                 ("u1_known", False, "abort"), ("u2_known", None, "abort"), ("batches_done", None, "abort")]
        for k, v, want in cases:
            self.assertEqual(G.factory_action(dict(GOOD, **{k: v}))[0], want, (k, v))
        self.assertEqual(G.factory_action(dict(GOOD, health=0.49, tender=True))[0], "stow")
        self.assertEqual(G.factory_action(None)[0], "abort")
        self.assertEqual(G.factory_action({})[0], "abort")

    def test_reentry_gate(self):
        ok = dict(fpa_deg=-4.0, weather_clear=True, wind_shear_ms=6.16, insured=True, entry_mass_t=9.7, retro_fuel_t=0)
        self.assertTrue(G.reentry_gate(**ok)[0])
        for k, v in [("fpa_deg", -2.0), ("fpa_deg", -7.0), ("entry_mass_t", 14.0)]:
            self.assertTrue(G.reentry_gate(**dict(ok, **{k: v}))[0], (k, v))
        for k, v in [("fpa_deg", -1.9), ("fpa_deg", -7.1), ("fpa_deg", None), ("weather_clear", None),
                     ("weather_clear", False), ("wind_shear_ms", 6.17), ("wind_shear_ms", None),
                     ("insured", None), ("insured", False), ("entry_mass_t", 14.1), ("entry_mass_t", None)]:
            self.assertFalse(G.reentry_gate(**dict(ok, **{k: v}))[0], (k, v))
        self.assertTrue(G.reentry_gate(**dict(ok, entry_mass_t=14.1, retro_fuel_t=0.1))[0])
        self.assertFalse(G.reentry_gate(**dict(ok, entry_mass_t=14.1, retro_fuel_t=None))[0])
        self.assertTrue(G.reentry_gate(**dict(ok, wind_shear_ms=8.0), shear_limit_ms=8.0)[0])

    def test_paid_step_gate(self):
        ok = dict(cost=155e3, cash=1.998e6, nev=2.5e6, nev_peak=2.5e6, edge=97e3, hold=False)
        self.assertTrue(G.paid_step_gate(**ok)[0])
        self.assertTrue(G.paid_step_gate(**dict(ok, cost=498e3))[0])  # cash after exactly 1.5M
        self.assertFalse(G.paid_step_gate(**dict(ok, cost=498.001e3))[0])
        self.assertTrue(G.paid_step_gate(**dict(ok, cash=5e6, cost=1.5e6))[0])  # exactly 30%
        self.assertFalse(G.paid_step_gate(**dict(ok, cash=5e6, cost=1.5e6 + 1))[0])
        self.assertTrue(G.paid_step_gate(**dict(ok, edge=25001))[0])
        self.assertFalse(G.paid_step_gate(**dict(ok, edge=25000))[0])
        self.assertTrue(G.paid_step_gate(**dict(ok, nev=2.2501e6))[0])  # 9.996%
        self.assertFalse(G.paid_step_gate(**dict(ok, nev=2.25e6))[0])  # exactly 10%
        self.assertTrue(G.paid_step_gate(**dict(ok, cost=0))[0])
        for k in ("cost", "cash", "nev", "nev_peak", "edge", "hold"):
            self.assertFalse(G.paid_step_gate(**dict(ok, **{k: None}))[0], k)
        self.assertFalse(G.paid_step_gate(**dict(ok, hold=True))[0])
        self.assertFalse(G.paid_step_gate(**dict(ok, nev_peak=0))[0])
        # plan-A L2: $426k at the $1.93M trigger leaves $1.504M -> passes; $1.92M does not
        self.assertTrue(G.paid_step_gate(426e3, 1.93e6, 2.5e6, 2.5e6, 97e3, False)[0])
        self.assertFalse(G.paid_step_gate(426e3, 1.92e6, 2.5e6, 2.5e6, 97e3, False)[0])


if __name__ == "__main__":
    unittest.main()
