"""Offline checks for programs/zerog_site_v1.py (zero-g factory site autonomy).

PYTHONPATH=. python3 tests/test_zerog_site.py   (standard library only, no network)
"""
import os
import unittest

from spacerace import vm_lint, vmcheck

PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'programs', 'zerog_site_v1.py')
with open(PATH) as _f:
    SOURCE = _f.read()
OPS_MAX = 300


def telem(**over):
    t = {'tick': 100, 'node_id': 'leo_freeflyer', 'battery_pct': 80.0, 'bus_temp_k': 295.0,
         'loop_a_kpa': 250.0, 'loop_b_kpa': 250.0, 'edac_seu_count': 0, 'sel_latched': False,
         'has_active_fault': False, 'anomaly_code': None, 'in_conjunction': False, 'collision_risk_pct': 34.5,
         'orbital_debris_t': 0.0, 'cme_eta_ticks': None, 'storage_used_t': 4.0, 'storage_cap_t': 50.0,
         'flare_active': False, 'inv_refined_rare': 0.75, 'inv_silicon': 0.6, 'inv_water_ice': 2.4}
    t.update(over)
    return t


def num(lo, hi):
    return lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and lo <= v <= hi


def is_bool(v):
    return isinstance(v, bool)


LEGAL = {  # flight-vm.md return actuator keys
    'duty_cycle': num(0.0, 1.0), 'enabled': is_bool, 'priority': num(1, 5), 'recipe': lambda v: isinstance(v, str) and v,
    'auto_repair': is_bool, 'repair_kw': num(0.0, 1e9), 'heater_kw': num(0.0, 150.0), 'cryocooler_kw': num(0.0, 120.0),
    'coolant_loop': lambda v: v in (0, 1, 2, 3) and not isinstance(v, bool),
    'edac_scrub': is_bool, 'avionics_power_cycle': is_bool, 'evade_conjunction': is_bool,
}

HAZARDS = {'in_conjunction': True, 'collision_risk_pct': 80.0, 'orbital_debris_t': 9.0, 'flare_active': True,
           'cme_eta_ticks': 0, 'sel_latched': True, 'edac_seu_count': 12, 'anomaly_code': 'avionics_seu',
           'has_active_fault': True, 'loop_a_kpa': 120.0, 'loop_b_kpa': 150.0, 'bus_temp_k': 390.0, 'battery_pct': 3.0,
           'lox_ullage_kpa': 300.0, 'storage_used_t': 50.0, 'inv_water_ice': 0.0}


class Run(unittest.TestCase):
    def step(self, t, mem=None):
        cmd = vmcheck.run(SOURCE, 'step_site', t, {} if mem is None else mem)
        self.assertLessEqual(vmcheck.last_ops, OPS_MAX)
        for k, v in cmd.items():
            self.assertIn(k, LEGAL, k)
            self.assertTrue(LEGAL[k](v), f'{k}={v!r}')
        return cmd


class StaticTest(unittest.TestCase):
    def test_vmcheck(self):
        self.assertEqual(vmcheck.check(SOURCE, 'step_site'), [])

    def test_vm_lint(self):
        self.assertEqual(vm_lint.lint(SOURCE, 'step_site'), [])
        # flight-entry lint differs only by the 'def step' note
        self.assertEqual([p for p in vm_lint.lint(SOURCE) if 'def step' not in p], [])


class BehaviourTest(Run):
    def test_nominal(self):
        c = self.step(telem())
        self.assertEqual((c['duty_cycle'], c['recipe'], c['coolant_loop'], c['heater_kw']), (1.0, 'zero_g_biopharma', 3, 0.0))
        self.assertIs(c['evade_conjunction'], False)

    def test_thermal_ramp(self):
        for temp, duty in ((320.0, 1.0), (330.0, 0.8), (340.0, 0.55), (360.0, 0.3), (380.0, 0.05)):
            self.assertEqual(self.step(telem(bus_temp_k=temp))['duty_cycle'], duty, temp)

    def test_policy_recipe(self):
        self.assertEqual(self.step(telem(), {'recipe': 'zblan_optical_fiber'})['recipe'], 'zblan_optical_fiber')
        self.assertEqual(self.step(telem(), {'recipe': None})['recipe'], 'zero_g_biopharma')
        self.assertEqual(self.step(telem(), {'recipe': ''})['recipe'], 'zero_g_biopharma')

    def test_vibration_pauses(self):
        for over in ({'in_conjunction': True}, {'flare_active': True}, {'cme_eta_ticks': 1},
                     {'cme_eta_ticks': 0}, {'collision_risk_pct': 45.1}):
            self.assertEqual(self.step(telem(**over))['duty_cycle'], 0.0, over)
        self.assertEqual(self.step(telem(collision_risk_pct=45.0, cme_eta_ticks=5))['duty_cycle'], 1.0)

    def test_evade(self):
        for over in ({'in_conjunction': True}, {'collision_risk_pct': 50.0}, {'orbital_debris_t': 4.5}):
            c = self.step(telem(**over))
            self.assertIs(c.get('evade_conjunction'), True, over)
            self.assertEqual(c['duty_cycle'], 0.0)
        self.assertIs(self.step(telem(orbital_debris_t=4.0, flare_active=True))['evade_conjunction'], False)

    def test_sel_reflex_cooldown(self):
        mem = {}
        fired = [bool(self.step(telem(sel_latched=True, tick=k), mem).get('avionics_power_cycle')) for k in range(100, 106)]
        self.assertEqual(fired, [True, False, True, False, True, False])
        self.assertEqual(self.step(telem(sel_latched=True, tick=200), {})['duty_cycle'], 0.0)

    def test_edac_scrub(self):
        self.assertIs(self.step(telem(edac_seu_count=3)).get('edac_scrub'), True)
        self.assertIs(self.step(telem(edac_seu_count=2, flare_active=True)).get('edac_scrub'), True)
        self.assertNotIn('edac_scrub', self.step(telem(edac_seu_count=2)))

    def test_coolant_isolation(self):
        self.assertEqual(self.step(telem(loop_a_kpa=150.0))['coolant_loop'], 2)
        self.assertEqual(self.step(telem(loop_b_kpa=150.0))['coolant_loop'], 1)
        self.assertEqual(self.step(telem(loop_a_kpa=None, loop_b_kpa=None))['coolant_loop'], 3)
        self.assertEqual(self.step(telem(loop_a_kpa=None, loop_b_kpa=150.0))['coolant_loop'], 1)
        self.assertEqual(self.step(telem(loop_a_kpa=0.0))['coolant_loop'], 2)  # 0 kPa is a real reading

    def test_cold(self):
        mem = {}
        c = self.step(telem(bus_temp_k=236.0), mem)
        self.assertEqual((c['heater_kw'], c['coolant_loop']), (25.0, 0))
        self.assertLessEqual(c['duty_cycle'], 0.5)
        self.assertEqual(self.step(telem(bus_temp_k=247.0), mem)['coolant_loop'], 0)  # hysteresis
        self.assertEqual(self.step(telem(bus_temp_k=258.0), mem)['coolant_loop'], 3)
        self.assertEqual(self.step(telem(bus_temp_k=220.0, battery_pct=5.0))['heater_kw'], 40.0)

    def test_battery(self):
        self.assertEqual(self.step(telem(battery_pct=12.0))['duty_cycle'], 0.25)
        self.assertEqual(self.step(telem(battery_pct=0.12))['duty_cycle'], 0.25)
        self.assertEqual(self.step(telem(battery_pct=0.0))['duty_cycle'], 0.0)

    def test_repair_only_from_full_battery(self):
        self.assertIs(self.step(telem(has_active_fault=True, battery_pct=95.0))['auto_repair'], True)
        self.assertIs(self.step(telem(has_active_fault=True, battery_pct=50.0))['auto_repair'], False)


class BudgetTest(Run):
    def test_all_hazards(self):
        c = self.step(telem(**HAZARDS))
        self.assertEqual(c['duty_cycle'], 0.0)
        self.assertTrue(c['evade_conjunction'] and c['edac_scrub'] and c['avionics_power_cycle'])

    def test_empty_and_all_none(self):
        self.assertEqual(self.step({})['recipe'], 'zero_g_biopharma')
        self.step({k: None for k in list(telem()) + list(HAZARDS)})

    def test_every_hazard_combination(self):
        # 2^13 hazard subsets x thermal/battery corners x fresh/stale mem: op budget and legality on every path.
        keys = [k for k in HAZARDS if k not in ('bus_temp_k', 'battery_pct')]
        worst = 0
        for n in range(1 << len(keys)):
            over = {k: HAZARDS[k] for i, k in enumerate(keys) if n >> i & 1}
            for temp in (215.0, 230.0, 245.0, 300.0, 340.0, 390.0):
                for batt in (3.0, 20.0, 95.0):
                    c = self.step(telem(bus_temp_k=temp, battery_pct=batt, **over), {'stow': True, 'pc': n & 1 == 1})
                    worst = max(worst, vmcheck.last_ops)
                    if temp > 375.0:
                        self.assertLessEqual(c['duty_cycle'], 0.05)
                    if len(over) > 0 and keys[0] in over:
                        self.assertEqual(c['duty_cycle'], 0.0)
        print(f'\nworst-case ops {worst} / {OPS_MAX}')

    def test_sel_rearms_after_clear(self):
        mem = {}
        self.assertTrue(self.step(telem(sel_latched=True), mem).get('avionics_power_cycle'))
        self.step(telem(), mem)
        self.assertTrue(self.step(telem(sel_latched=True), mem).get('avionics_power_cycle'))

if __name__ == '__main__':
    unittest.main(verbosity=1)
