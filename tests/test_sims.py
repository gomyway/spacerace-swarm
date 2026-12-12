"""Ascent twin calibration against the real paid stand run (docs/qualification.md, docs/calibration.md).

python3 -m pytest -q tests/test_sims.py   (or: PYTHONPATH=. python3 tests/test_sims.py) -- no network.
"""
import os
import unittest

from spacerace import twin, vm_lint, vmcheck
from spacerace.sim import ascent as sim
from spacerace.sim_ref import ascent as ref

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = open(os.path.join(ROOT, 'programs', 'ascent_v1.py')).read()
EVIL = 'import os\ndef step(telem, mem):\n    return {"throttle": 1.0, "pitch_deg": 90.0}\n'
# Real stand run: nominal (no seed), live wind shear 6.16 m/s, earth_woomera, azimuth 90.
REAL = {'peri_km': 179.0, 'apo_km': 212.5, 'seco_t': 524.0, 'max_q_kpa': 29.6, 'peak_g': 5.2,
        'fuel_left_t': 25.95, 's1_sep_t': 179.0}


class StandCalibration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sim = sim.run_ascent(SRC, wind_shear_ms=6.16)
        cls.ref = ref.run_ascent(SRC, wind_shear_ms=6.16)

    def test_sim_matches_real_stand_run(self):
        f = self.sim['final']
        self.assertEqual(self.sim['reason'], 'orbit_achieved')
        self.assertLess(abs(f['periapsis_m'] / 1e3 - REAL['peri_km']), 3.0)
        self.assertLess(abs(f['apoapsis_m'] / 1e3 - REAL['apo_km']), 3.0)
        self.assertLess(abs(f['t'] - REAL['seco_t']), 2.0)
        self.assertLess(abs(f['peak_q_pa'] / 1e3 - REAL['max_q_kpa']), 1.0)
        self.assertLess(abs(f['peak_g'] - REAL['peak_g']), 0.2)
        self.assertLess(abs(f['remaining_fuel_t'] - REAL['fuel_left_t']), 0.5)
        sep = f['separations'][0]
        self.assertEqual((sep['t'], sep['fuel_t']), (REAL['s1_sep_t'], 0.0))  # burns dry exactly at T+179.0

    def test_reference_sim_agrees_through_burnout(self):
        f, g = self.sim['final'], self.ref['final']
        self.assertEqual(self.ref['reason'], 'orbit_insertion')
        self.assertEqual(g['booster_sep_state']['t'], REAL['s1_sep_t'])
        self.assertEqual(g['booster_sep_state']['fuel_t'], 0.0)
        self.assertLess(abs(f['periapsis_m'] - g['periapsis_m']), 1.0)  # metres
        self.assertLess(abs(f['apoapsis_m'] - g['apoapsis_m']), 1.0)
        self.assertEqual(f['t'], g['t'])

    def test_seeded_sims_agree(self):
        for seed in (0, 7, 23):
            f = sim.run_ascent(SRC, seed=seed, trace_every=0)['final']
            g = ref.run_ascent(SRC, seed=seed)['final']
            self.assertLess(abs(f['periapsis_m'] - g['periapsis_m']), 1.0, seed)


class Twin(unittest.TestCase):
    def test_twin_is_sim_behind_the_contract(self):
        r = twin.simulate_ascent(SRC, 3)
        self.assertEqual(r, twin.simulate_ascent(SRC, 3))
        for k in ('periapsis_km', 'apoapsis_km', 'eccentricity', 'max_q_kpa', 'seco'):
            self.assertIn(k, r)
        f = sim.run_ascent(SRC, seed=3, trace_every=0)['final']
        self.assertAlmostEqual(r['periapsis_km'], f['periapsis_m'] / 1e3, places=5)
        self.assertTrue(r['seco'])

    def test_unknown_blueprint_rejected(self):
        with self.assertRaises(ValueError):
            twin.simulate_ascent(SRC, 0, blueprint_id='bp_nope')


class Sandbox(unittest.TestCase):
    def test_flight_program_passes_both_gates(self):
        self.assertEqual(vmcheck.check(SRC, 'step'), [])
        self.assertEqual(vm_lint.lint(SRC), [])

    def test_every_loader_rejects_imports(self):
        for run in (lambda s: twin.simulate_ascent(s, 0), sim.run_ascent, ref.run_ascent):
            with self.assertRaises(ValueError):
                run(EVIL)

    def test_runtime_import_is_blocked(self):
        with self.assertRaises(ImportError):
            sim._vm_import('os')


if __name__ == '__main__':
    unittest.main()
