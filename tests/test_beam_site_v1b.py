"""programs/beam_site_v1b.py stays inside the op budget on every path and survives the beam surrogate (offline)."""
import itertools
import os
import unittest

from spacerace import vm_lint, vmcheck
from spacerace.sim.beam_site import SCENARIOS, run_beam

SRC = open(os.path.join(os.path.dirname(__file__), '..', 'programs', 'beam_site_v1b.py')).read()
MAX_OPS = 300   # local count; the server's limit is 2,400 and it counts at least 2.6x what vmcheck does


class BeamSiteV1b(unittest.TestCase):
    def test_lean_on_every_path_and_survives_every_scenario(self):
        self.assertEqual(vmcheck.check(SRC, 'step_site'), [])
        self.assertEqual(vm_lint.lint(SRC, 'step_site'), [])
        worst = 0
        for t, b, flare, flux, fault, code, seu, sel, la in itertools.product(
                (330.0, 380.0), (10.0, 40.0, 90.0), (False, True), (0.0, 1.0), (False, True),
                (None, 'avionics_seu'), (0, 12), (False, True), (250.0, 150.0)):
            telem = {'tick': 9, 'bus_temp_k': t, 'battery_pct': b, 'flare_active': flare, 'solar_flux': flux,
                     'has_active_fault': fault, 'anomaly_code': code, 'edac_seu_count': seu, 'sel_latched': sel,
                     'loop_a_kpa': la, 'loop_b_kpa': 400.0 - la, 'collision_risk_pct': 40.0, 'orbital_debris_t': 3.0,
                     'health': 0.5}
            cmd = vmcheck.run(SRC, 'step_site', telem, {})
            worst = max(worst, vmcheck.last_ops)
            if flux == 0.0:                     # dark tick: nothing but the base load and the dodge
                self.assertEqual((cmd['duty_cycle'], cmd['heater_kw'], cmd['repair_kw']), (0.0, 0.0, 0.0))
            elif t == 380.0:                    # hot: keep beaming at the ramp's floor, never 0
                self.assertEqual(cmd['duty_cycle'], 0.05)
        self.assertEqual(vmcheck.run(SRC, 'step_site', {'bus_temp_k': 360.0}, {})['duty_cycle'], 0.3)
        for sc in SCENARIOS:
            for seed in (1, 2, 3):
                r = run_beam(SRC, sc, 300, seed)
                self.assertTrue(r['success'], (sc, seed, r['reason']))
                # A debris hit takes up to 0.12 in one tick in this surrogate, so the in-trace minimum cannot be
                # held at 0.95 by any program; what the program controls is that it repairs back above it.
                self.assertGreaterEqual(r['final']['health'], 0.95, (sc, seed))
                worst = max(worst, r['stats']['max_ops'])
        self.assertLessEqual(worst, MAX_OPS)
        self.assertGreaterEqual(worst, 290)     # the grid above must keep reaching the long path

    def test_evades_a_debris_field_below_the_risk_threshold(self):
        # Leo's paid kessler_debris stand: 16-19 t of debris at 38-45 % risk, two strikes before risk passed 45.
        quiet = {'in_conjunction': False, 'collision_risk_pct': 40.0, 'orbital_debris_t': 3.0}
        self.assertFalse(vmcheck.run(SRC, 'step_site', quiet, {})['evade_conjunction'])
        self.assertTrue(vmcheck.run(SRC, 'step_site', dict(quiet, orbital_debris_t=16.0), {})['evade_conjunction'])
        self.assertTrue(vmcheck.run(SRC, 'step_site', dict(quiet, collision_risk_pct=46.0), {})['evade_conjunction'])
        self.assertTrue(vmcheck.run(SRC, 'step_site', dict(quiet, in_conjunction=True), {})['evade_conjunction'])


if __name__ == '__main__':
    unittest.main()
