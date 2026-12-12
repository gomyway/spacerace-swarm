"""Offline checks for programs/zerog_site_v1.py (zero-g factory site autonomy).

python3 -m unittest tests.test_zerog_site -v   (standard library only, no network)
"""
import os
import sys
import unittest

from spacerace import vm_lint

PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'programs', 'zerog_site_v1.py')
with open(PATH) as _f:
    SOURCE = _f.read()

RECIPES = ('zero_g_biopharma', 'zblan_optical_fiber', 'fabricate_zero_g_semiconductors')


def _clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def load():
    """Exec the program with only VM builtins visible (vm.md section 1), plus the clamp shim."""
    env = {'__builtins__': {'abs': abs, 'min': min, 'max': max, 'sum': sum, 'len': len, 'int': int,
                            'float': float, 'bool': bool, 'round': round, 'range': range, 'clamp': _clamp}}
    exec(compile(SOURCE, PATH, 'exec'), env)
    return env['step_site']


STEP = load()


def telem(**over):
    t = {'tick': 100, 'node_id': 'leo_freeflyer', 'battery_pct': 80.0, 'bus_temp_k': 295.0,
         'loop_a_kpa': 250.0, 'loop_b_kpa': 250.0, 'edac_seu_count': 0, 'sel_latched': False,
         'has_active_fault': False, 'anomaly_code': None, 'in_conjunction': False, 'collision_risk_pct': 0.0,
         'storage_used_t': 4.0, 'storage_cap_t': 50.0, 'flare_active': False,
         'inv_refined_rare': 5.0, 'inv_silicon': 8.0, 'inv_water_ice': 6.0}
    t.update(over)
    return t


# vm.md section 3 return actuator keys: validator per key.
def _num(lo, hi):
    return lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and lo <= v <= hi


def _is_bool(v):
    return isinstance(v, bool)


LEGAL = {
    'duty_cycle': _num(0.0, 1.5), 'enabled': _is_bool,
    'priority': lambda v: isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 5,
    'recipe': lambda v: v in RECIPES, 'auto_repair': _is_bool, 'repair_kw': _num(0.0, float('inf')),
    'heater_kw': _num(0.0, 150.0), 'cryocooler_kw': _num(0.0, 120.0),
    'coolant_loop': lambda v: not isinstance(v, bool) and v in (0, 1, 2, 3, 'stowed', 'loop_a', 'loop_b', 'dual'),
    'edac_scrub': _is_bool, 'avionics_power_cycle': _is_bool, 'evade_conjunction': _is_bool,
}


def count_lines(fn, *args):
    """Run fn and return (result, executed source lines) as a cheap proxy for VM ops."""
    n = [0]

    def tracer(frame, event, arg):
        if event == 'line':
            n[0] += 1
        return tracer

    old = sys.gettrace()
    sys.settrace(tracer)
    try:
        out = fn(*args)
    finally:
        sys.settrace(old)
    return out, n[0]


# name, telem overrides, mem, checks(cmd)
SCENARIOS = [
    ('nominal', {}, {},
     lambda c: c['duty_cycle'] == 1.0 and c['recipe'] == 'zero_g_biopharma' and c['coolant_loop'] == 3
     and c['heater_kw'] == 0.0 and c['enabled'] is True and 'evade_conjunction' not in c),
    ('warm bus', {'bus_temp_k': 340.0}, {},
     lambda c: 0.0 < c['duty_cycle'] <= 0.55 and c['coolant_loop'] == 3 and c['heater_kw'] == 0.0),
    ('hot bus', {'bus_temp_k': 380.0}, {},
     lambda c: c['duty_cycle'] == 0.0 and c['coolant_loop'] == 3 and c['heater_kw'] == 0.0),
    ('cold bus', {'bus_temp_k': 230.0}, {},
     lambda c: c['heater_kw'] >= 15.0 and c['coolant_loop'] == 0 and c['duty_cycle'] <= 0.5),
    ('near freeze, flat battery', {'bus_temp_k': 220.0, 'battery_pct': 5.0}, {},
     lambda c: c['heater_kw'] >= 25.0 and c['coolant_loop'] == 0 and c['duty_cycle'] == 0.0),
    ('cool bus keeps radiators', {'bus_temp_k': 247.0}, {},
     lambda c: c['heater_kw'] == 15.0 and c['coolant_loop'] == 3 and c['duty_cycle'] == 1.0),
    ('low battery', {'battery_pct': 12.0}, {},
     lambda c: 0.0 < c['duty_cycle'] <= 0.25 and c['auto_repair'] is False),
    ('battery as fraction', {'battery_pct': 0.12}, {},
     lambda c: 0.0 < c['duty_cycle'] <= 0.25),
    ('dead battery', {'battery_pct': 4.0}, {},
     lambda c: c['duty_cycle'] == 0.0 and c['heater_kw'] == 0.0),
    ('SEL latched', {'sel_latched': True}, {},
     lambda c: c.get('avionics_power_cycle') is True),
    ('SEL latched, cycled last tick', {'sel_latched': True}, {'pc': 99},
     lambda c: 'avionics_power_cycle' not in c),
    ('SEU count', {'edac_seu_count': 4}, {},
     lambda c: c.get('edac_scrub') is True and 'avionics_power_cycle' not in c),
    ('active fault, full battery', {'has_active_fault': True, 'anomaly_code': 'pump_wear', 'battery_pct': 95.0}, {},
     lambda c: c['auto_repair'] is True and c['repair_kw'] > 0.0 and c['duty_cycle'] <= 0.75),
    ('loop A leak', {'loop_a_kpa': 120.0}, {},
     lambda c: c['coolant_loop'] == 2),
    ('loop B leak', {'loop_b_kpa': 120.0}, {},
     lambda c: c['coolant_loop'] == 1),
    ('missing water ice -> zblan', {'inv_water_ice': 0.0}, {},
     lambda c: c['recipe'] == 'zblan_optical_fiber' and c['duty_cycle'] == 1.0),
    ('water ice key absent -> zblan', {'inv_water_ice': None}, {},
     lambda c: c['recipe'] == 'zblan_optical_fiber'),
    ('thin silicon -> semis not needed, zblan runs', {'inv_water_ice': 0.0, 'inv_silicon': 0.95}, {},
     lambda c: c['recipe'] == 'zblan_optical_fiber'),
    ('no inputs -> idle', {'inv_refined_rare': 0.0, 'inv_silicon': 0.0, 'inv_water_ice': 0.0}, {},
     lambda c: c['duty_cycle'] == 0.0 and 'recipe' not in c and c['enabled'] is True and c['coolant_loop'] == 3),
    ('no rare -> idle', {'inv_refined_rare': 0.0}, {},
     lambda c: c['duty_cycle'] == 0.0 and 'recipe' not in c),
    ('storage full', {'storage_used_t': 50.0}, {},
     lambda c: c['duty_cycle'] == 0.0 and c['enabled'] is True),
    ('storage cap unknown', {'storage_used_t': 9.0, 'storage_cap_t': 0.0}, {},
     lambda c: c['duty_cycle'] == 1.0),
    ('low conjunction risk: keep working', {'in_conjunction': True, 'collision_risk_pct': 0.8}, {},
     lambda c: 'evade_conjunction' not in c and c['duty_cycle'] == 1.0),
    ('high collision risk: evade, pause', {'collision_risk_pct': 7.5}, {},
     lambda c: c.get('evade_conjunction') is True and c['duty_cycle'] == 0.0),
    ('conjunction with moderate risk: evade', {'in_conjunction': True, 'collision_risk_pct': 2.5}, {},
     lambda c: c.get('evade_conjunction') is True),
    ('propellant ullage high', {'lox_ullage_kpa': 295.0}, {},
     lambda c: c['cryocooler_kw'] == 12.0),
]


class LintTest(unittest.TestCase):
    def test_lint_clean(self):
        # vm_lint only knows the flight entry point `step`; lint with a test-only alias so the
        # uploaded site program itself carries nothing but step_site.
        alias = '\n\ndef step(telem, mem):\n    return step_site(telem, mem)\n'
        self.assertEqual(vm_lint.lint(SOURCE + alias), [])

    def test_size_and_entry_point(self):
        self.assertLess(len(SOURCE.encode('utf-8')), 24576 // 2)
        self.assertIn('def step_site(telem, mem):', SOURCE)

    def test_no_unsupported_tokens(self):
        for bad in (' is ', 'lambda', 'try:', 'class ', 'with ', '//=', '%=', '**=', 'global ', 'assert '):
            code = '\n'.join(line.split('#')[0] for line in SOURCE.splitlines())
            self.assertNotIn(bad, code)


class ScenarioTest(unittest.TestCase):
    def check_legal(self, cmd):
        self.assertIsInstance(cmd, dict)
        for k, v in cmd.items():
            self.assertIn(k, LEGAL, f'unknown actuator key {k}')
            self.assertTrue(LEGAL[k](v), f'illegal value {k}={v!r}')
        self.assertLessEqual(cmd['duty_cycle'], 1.0)

    def test_scenarios(self):
        for name, over, mem, ok in SCENARIOS:
            with self.subTest(name):
                cmd, lines = count_lines(STEP, telem(**over), dict(mem))
                self.check_legal(cmd)
                self.assertTrue(ok(cmd), f'{name}: {cmd}')
                self.assertLess(lines, 300, 'too many executed lines for a 2,400 op budget')

    def test_empty_telem_is_safe(self):
        cmd = STEP({}, {})
        self.check_legal(cmd)
        self.assertEqual(cmd['duty_cycle'], 0.0)   # no inventory keys -> idle
        self.assertNotIn('recipe', cmd)

    def test_missing_risk_key_falls_back_to_conjunction_flag(self):
        t = telem(in_conjunction=True)
        del t['collision_risk_pct']
        self.assertIs(STEP(t, {}).get('evade_conjunction'), True)

    def test_recipe_hysteresis(self):
        mem = {}
        self.assertEqual(STEP(telem(inv_water_ice=0.0), mem)['recipe'], 'zblan_optical_fiber')
        # one batch of water ice back: stay on zblan (no flapping)
        self.assertEqual(STEP(telem(inv_water_ice=1.0), mem)['recipe'], 'zblan_optical_fiber')
        # comfortable margin: return to biopharma
        self.assertEqual(STEP(telem(inv_water_ice=6.0), mem)['recipe'], 'zero_g_biopharma')

    def test_radiator_stow_hysteresis(self):
        mem = {}
        self.assertEqual(STEP(telem(bus_temp_k=236.0), mem)['coolant_loop'], 0)
        self.assertEqual(STEP(telem(bus_temp_k=250.0), mem)['coolant_loop'], 0)
        self.assertEqual(STEP(telem(bus_temp_k=258.0), mem)['coolant_loop'], 3)

    def test_power_cycle_cooldown(self):
        mem = {}
        fired = [bool(STEP(telem(sel_latched=True, tick=k), mem).get('avionics_power_cycle')) for k in range(100, 106)]
        self.assertEqual(fired, [True, False, True, False, True, False])

    def test_sweep_is_always_legal(self):
        mem = {}
        for temp in range(200, 430, 7):
            for batt in (0.0, 6.0, 14.0, 29.0, 44.0, 70.0, 100.0):
                for ice in (0.0, 6.0):
                    cmd = STEP(telem(bus_temp_k=float(temp), battery_pct=batt, inv_water_ice=ice, tick=temp), mem)
                    self.check_legal(cmd)
                    if temp > 375:
                        self.assertEqual(cmd['duty_cycle'], 0.0)
                    if temp < 226:
                        self.assertGreaterEqual(cmd['heater_kw'], 25.0)
        self.assertLess(len(repr(mem)), 16384)


if __name__ == '__main__':
    unittest.main()
