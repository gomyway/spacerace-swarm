"""compute_site_v2 against the local site sim and the live alerts (coolant Loop-A leak, SEU, SEL).

PYTHONPATH=. python3 tests/test_compute_site.py -v   (stdlib only, no network; anaconda's site-packages 'tests' shadows -m)
"""
import os
import random
import unittest

from spacerace import vm_lint, vmcheck
from spacerace.sim.site import SCENARIOS, run_site

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
V1 = open(os.path.join(ROOT, 'programs', 'compute_site_v1.py')).read()
SRC = open(os.path.join(ROOT, 'programs', 'compute_site_v2.py')).read()


def step(telem, mem=None):
    return vmcheck.run(SRC, 'step_site', telem, {} if mem is None else mem)


class TestComputeSite(unittest.TestCase):
    def test_grammar(self):
        self.assertEqual(vmcheck.check(SRC, 'step_site'), [])
        # vm_lint only knows the flight entry point `step`; lint the same source under that name.
        self.assertEqual(vm_lint.lint(SRC.replace('def step_site(', 'def step(')), [])

    def test_none_and_missing_keys_never_raise(self):
        # a VmError latches the previous commands at full power draw (flight-vm.md section 1)
        rng = random.Random(0)
        keys = ['bus_temp_k', 'battery_pct', 'battery_kwh', 'battery_cap_kwh', 'solar_gen_kw', 'full_duty_draw_kw',
                'heat_gen_kw', 'health', 'edac_seu_count', 'cme_eta_ticks', 'ticks_to_lighting_change',
                'collision_risk_pct', 'loop_a_kpa', 'loop_b_kpa', 'sel_latched', 'flare_active', 'in_conjunction']
        cases = [{}, dict.fromkeys(keys)]
        for _ in range(300):
            cases.append({k: rng.choice([None, rng.uniform(-50, 500)]) for k in keys if rng.random() < 0.5})
        mem = {}
        for t in cases:
            out = step(t, mem)
            self.assertTrue(0.0 <= out['duty_cycle'] <= 1.0 and 0.0 <= out.get('heater_kw', 0.0) <= 150.0, (t, out))

    def test_sparse_telemetry_keeps_computing(self):
        self.assertEqual(step({'bus_temp_k': 300.0, 'battery_pct': 90.0})['duty_cycle'], 1.0)
        self.assertEqual(step({'bus_temp_k': 300.0, 'battery_pct': 0.9})['duty_cycle'], 1.0)  # 0-1 fraction
        self.assertEqual(step({'bus_temp_k': 300.0, 'battery_pct': 10.0})['duty_cycle'], 0.3)
        out = step({'bus_temp_k': 300.0})
        self.assertEqual((out['coolant_loop'], out['auto_repair'], out['priority']), (3, True, 1))

    def test_cryocooler_keeps_propellant(self):
        # v1e ladder: the climb hydrolox must not reach the 285 kPa relief vent, on every path incl. SEL early return
        for kpa, kw in ((200.0, 0.0), (250.0, 4.0), (280.0, 8.0), (300.0, 12.0)):
            self.assertEqual(step({'lh2_ullage_kpa': kpa})['cryocooler_kw'], kw)
        self.assertEqual(step({'lox_ullage_kpa': 300.0, 'sel_latched': True})['cryocooler_kw'], 12.0)

    def test_coolant_leak_isolation(self):
        # live alert on lifter-2: Loop-A leak 15.6 kPa/tick, advice coolant_loop=2. Stateless: no latch to strand on.
        mem = {}
        seq = [(250, 250, 3), (234.4, 250, 2), (218.8, 250, 2), (0, 250, 2), (250, 250, 3), (250, 100, 1),
               (100, 100, 3), (230, 232, 3), (None, 250, 3)]
        for la, lb, want in seq:
            got = step({'loop_a_kpa': la, 'loop_b_kpa': lb, 'bus_temp_k': 300.0}, mem)['coolant_loop']
            self.assertEqual(got, want, (la, lb))

    def test_hazards(self):
        out = step({'sel_latched': True, 'bus_temp_k': 300.0})
        self.assertTrue(out['avionics_power_cycle'])
        self.assertEqual(out['duty_cycle'], 0.0)
        self.assertLessEqual(step({'flare_active': True, 'bus_temp_k': 300.0})['duty_cycle'], 0.2)
        self.assertLessEqual(step({'cme_eta_ticks': 1, 'bus_temp_k': 300.0})['duty_cycle'], 0.2)
        self.assertTrue(step({'edac_seu_count': 10})['edac_scrub'])  # live SEU counts 9..15
        self.assertNotIn('edac_scrub', step({'edac_seu_count': 9}))
        self.assertTrue(step({'in_conjunction': True})['evade_conjunction'])
        self.assertFalse(step({'collision_risk_pct': 35.0}).get('evade_conjunction', False))  # LEO background band
        self.assertTrue(step({'collision_risk_pct': 45.1})['evade_conjunction'])
        self.assertEqual(step({'bus_temp_k': 380.0})['duty_cycle'], 0.0)
        self.assertGreater(step({'bus_temp_k': 230.0})['heater_kw'], 0.0)

    def test_sim_short_runs(self):
        for ticks in (1, 10, 59, 60, 72):  # used to crash below 60 ticks (empty randint range)
            self.assertTrue(run_site(SRC, 'nominal', ticks, 0)['success'], ticks)

    def test_scenarios(self):
        for sc in SCENARIOS:
            for seed in range(5):
                r = run_site(SRC, sc, 400, seed)
                s = r['stats']
                self.assertTrue(r['success'], (sc, seed, r['reason']))
                self.assertLess(s['max_ops'], vmcheck.SITE_OPS)
                self.assertLess(s['mem_bytes'], vmcheck.SITE_MEM)
                self.assertGreater(s['min_batt_pct'], 5.0, (sc, seed))  # v1 browns out in lunar_night
                self.assertGreater(s['min_health'], 0.5, (sc, seed))

    def test_v1_fails_coolant_leak(self):
        # the gap v2 closes: v1 keeps pumping the drained Loop-A
        self.assertFalse(run_site(V1, 'coolant_leak', 400, 0)['success'])
        self.assertTrue(run_site(SRC, 'coolant_leak', 400, 0)['success'])


if __name__ == '__main__':
    unittest.main()
