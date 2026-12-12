"""zerog_site_v1: VM-clean, always runs the recipe, pauses on conjunction or flare (vibration-sensitive), guards the bus."""
import os
import unittest

from spacerace import vm_lint, vmcheck

SRC = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'programs', 'zerog_site_v1.py')).read()


def step(telem, mem=None):
    return vmcheck.run(SRC, 'step_site', telem, {} if mem is None else mem)


class TestZeroGSite(unittest.TestCase):
    def test_clean(self):
        self.assertFalse(vmcheck.check(SRC, 'step_site'))
        self.assertFalse(vm_lint.lint(SRC.replace('def step_site(', 'def step(')))

    def test_runs_recipe(self):
        cmd = step({})
        self.assertEqual(cmd['recipe'], 'zero_g_biopharma')
        self.assertGreater(cmd['duty_cycle'], 0.5)

    def test_pauses_when_disturbed(self):
        self.assertEqual(step({'in_conjunction': True})['duty_cycle'], 0.0)
        self.assertEqual(step({'flare_active': True})['duty_cycle'], 0.0)
        self.assertGreater(step({'collision_risk_pct': 35.0})['duty_cycle'], 0.5)  # LEO background band

    def test_bus_guards(self):
        cmd = step({'sel_latched': True})
        self.assertTrue(cmd['avionics_power_cycle'])
        self.assertEqual(cmd['duty_cycle'], 0.0)
        self.assertEqual(step({'bus_temp_k': 380.0})['duty_cycle'], 0.0)
        self.assertEqual(step({'loop_a_kpa': 200.0, 'loop_b_kpa': 250.0})['coolant_loop'], 2)


if __name__ == '__main__':
    unittest.main()
