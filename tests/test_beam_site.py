"""Offline checks for programs/beam_site_v1.py in the spacerace/sim/beam_site.py surrogate.

python3 -m unittest discover -s tests -p test_beam_site.py -v   (stdlib only, no network)
"""
import os
import unittest

from spacerace import vm_lint, vmcheck
from spacerace.sim.beam_site import SCENARIOS, run_beam

SRC = open(os.path.join(os.path.dirname(__file__), '..', 'programs', 'beam_site_v1.py')).read()


class BeamSite(unittest.TestCase):
    def test_vm_legal(self):
        self.assertEqual(vmcheck.check(SRC, 'step_site'), [])
        # vm_lint only knows the flight entry point `step`; every other problem must be absent.
        self.assertEqual([p for p in vm_lint.lint(SRC) if 'def step(telem, mem)' not in p], [])

    def test_empty_and_none_telem(self):
        for telem in ({}, {'bus_temp_k': None, 'battery_pct': None, 'loop_a_kpa': None, 'health': None}):
            cmd = vmcheck.run(SRC, 'step_site', telem, {})
            self.assertTrue(0.0 <= cmd['duty_cycle'] <= 1.5)

    def test_hazard_reflexes(self):
        cmd = vmcheck.run(SRC, 'step_site', {'sel_latched': True}, {})
        self.assertTrue(cmd['avionics_power_cycle'])
        self.assertEqual(cmd['duty_cycle'], 0.0)
        cmd = vmcheck.run(SRC, 'step_site', {'flare_active': True, 'edac_seu_count': 3}, {})
        self.assertLessEqual(cmd['duty_cycle'], 0.2)
        self.assertTrue(cmd['edac_scrub'])
        cmd = vmcheck.run(SRC, 'step_site', {'in_conjunction': True}, {})
        self.assertTrue(cmd['evade_conjunction'])
        cmd = vmcheck.run(SRC, 'step_site', {'collision_risk_pct': 35.0}, {})  # node baseline, no event
        self.assertFalse(cmd.get('evade_conjunction', False))
        cmd = vmcheck.run(SRC, 'step_site', {'collision_risk_pct': 60.0}, {})  # above the band
        self.assertTrue(cmd['evade_conjunction'])
        # v1e's leak rule: a loop under 200 kPa is isolated onto the other (2 = loop_b, 1 = loop_a)
        self.assertEqual(vmcheck.run(SRC, 'step_site', {'loop_a_kpa': 190.0, 'loop_b_kpa': 250.0}, {})['coolant_loop'], 2)
        self.assertEqual(vmcheck.run(SRC, 'step_site', {'loop_a_kpa': 250.0, 'loop_b_kpa': 150.0}, {})['coolant_loop'], 1)
        self.assertEqual(vmcheck.run(SRC, 'step_site', {'loop_a_kpa': 0.0, 'loop_b_kpa': 250.0}, {})['coolant_loop'], 2)  # drained
        # dark tick (4 lit / 2 dark in LEO, 170 kWh): transmitters off, no beaming-as-heater, repair only below 0.75
        dark = {'solar_flux': 0.0, 'bus_temp_k': 250.0, 'health': 0.85, 'battery_pct': 70.0}
        cmd = vmcheck.run(SRC, 'step_site', dark, {})
        self.assertEqual(cmd['duty_cycle'], 0.0)
        self.assertFalse(cmd['enabled'])
        self.assertFalse(cmd['auto_repair'])
        self.assertTrue(vmcheck.run(SRC, 'step_site', dict(dark, health=0.7), {})['auto_repair'])
        # high_heat stand (bus 338 K flat, env 385 K) ran at duty 0.0 before the rework: v1e's ramp keeps >= 0.3
        hot = vmcheck.run(SRC, 'step_site', {'bus_temp_k': 338.0, 'env_temp_k': 385.0, 'solar_flux': 0.95}, {})
        self.assertGreaterEqual(hot['duty_cycle'], 0.3)
        self.assertLessEqual(vmcheck.run(SRC, 'step_site', {'bus_temp_k': 380.0}, {})['duty_cycle'], 0.05)
        # evasion is decided before anything that could fault, and survives SEL
        self.assertTrue(vmcheck.run(SRC, 'step_site', {'in_conjunction': True, 'sel_latched': True}, {})['evade_conjunction'])
        nones = {k: None for k in ('bus_temp_k', 'battery_pct', 'health', 'solar_flux', 'loop_a_kpa', 'loop_b_kpa',
                                   'edac_seu_count', 'cme_eta_ticks', 'collision_risk_pct', 'anomaly_code', 'in_conjunction')}
        self.assertIn('duty_cycle', vmcheck.run(SRC, 'step_site', nones, {}))

    def test_op_budget(self):
        # The server faulted the old 915-op program at its 2,400 limit (local counter undercounts >= 2.6x). Keep <= 300.
        for sc in SCENARIOS:
            for seed in (1, 2):
                self.assertLessEqual(run_beam(SRC, sc, seed=seed)['stats']['max_ops'], 300, sc)

    def test_scenarios_and_seeds(self):
        for sc in SCENARIOS:
            for seed in (1, 2, 3):
                r = run_beam(SRC, sc, 300, seed)
                s = r['stats']
                self.assertTrue(r['success'], (sc, seed, r['reason'], s['tmin'], s['tmax']))
                self.assertLess(s['max_ops'], 1500, (sc, seed))
                self.assertLess(s['mem_bytes'], 16384)
                # kessler_debris: node debris > 4 t means evade all run, and the sim halves duty while evading (assumed, undocumented)
                self.assertGreater(s['avg_delivered'], 0.45 if sc == 'kessler_debris' else 0.85, (sc, seed))
        nominal = run_beam(SRC, 'nominal', 300, 1)['stats']['avg_mwh']
        self.assertGreater(nominal, 2.5)  # 2 SPTs at leo_return, ~2.9 MWh/tick


    def test_evades_dense_debris_below_risk_cap(self):
        cmd = vmcheck.run(SRC, 'step_site', {'collision_risk_pct': 40.0, 'orbital_debris_t': 16.0, 'solar_flux': 1.0}, {})
        self.assertTrue(cmd.get('evade_conjunction'))
        self.assertFalse(vmcheck.run(SRC, 'step_site', {'collision_risk_pct': 40.0, 'orbital_debris_t': 1.0, 'solar_flux': 1.0}, {}).get('evade_conjunction'))


if __name__ == '__main__':
    unittest.main()
