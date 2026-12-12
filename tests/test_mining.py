"""Offline checks for spacerace/mining.py, scripts/mining.py and programs/mine_site_v1.py.

python3 -m unittest discover -s tests -p test_mining.py -v   (stdlib only, no network)
"""
import json
import os
import unittest

from spacerace import mining, vm_lint, vmcheck

ROOT = os.path.join(os.path.dirname(__file__), '..')
CAT = json.load(open(os.path.join(ROOT, 'fixtures', 'v1_catalog.json')))
SRC = open(os.path.join(ROOT, 'programs', 'mine_site_v1.py')).read()


class Numbers(unittest.TestCase):
    def test_chain_matches_the_recipe(self):
        # 2.4 t/tick of pure ore is 1.5 recipe runs, but one processor does 1.0 run per tick -> 0.48 t
        self.assertAlmostEqual(mining.chain_per_tick(CAT, 1.0), 0.48)
        # 10 % ore: 0.24 t ore -> 0.15 runs -> 0.072 t refined
        self.assertAlmostEqual(mining.chain_per_tick(CAT, 0.10), 0.072)
        self.assertAlmostEqual(mining.earth_price(CAT, 'refined_rare'), 58500.0)

    def test_design_fits_the_frame_and_the_lifter(self):
        d = mining.miner_design(CAT)
        self.assertLessEqual(d['slots_used'], d['slots'])
        self.assertLessEqual(d['dry_t'], mining.LIFT_CAPACITY_T)
        self.assertGreater(d['reject_kw'], d['heat_kw'])

    def test_moon_is_out_of_reach_of_one_launch(self):
        dv = mining.lunar_landing_dv_ms()
        self.assertTrue(5500 < dv['total'] < 6200, dv)
        dl = mining.delivery(mining.miner_design(CAT), dv['total'])
        self.assertTrue(dl['ok'])
        self.assertGreaterEqual(dl['launches'], 2)
        self.assertGreaterEqual(dl['prop_have_t'], dl['prop_need_t'])

    def test_plan_is_no_go_and_says_why(self):
        p = mining.plan(CAT, 6000)
        self.assertFalse(p['go'])
        self.assertTrue(any('way home' in b for b in p['blockers']))
        self.assertTrue(any('deposit' in b for b in p['blockers']))
        self.assertTrue(0.0 < p['breakeven_grade'] < 0.05)
        self.assertIsNone(mining.plan(CAT, 10)['breakeven_grade'])   # no time left: never pays

    def test_script_has_no_paid_path(self):
        src = open(os.path.join(ROOT, 'scripts', 'mining.py')).read()
        for word in ('add_argument(\'--execute', '/v1/company/actions', 'method=\'POST\'', 'Authorization'):
            self.assertNotIn(word, src)


class MineSite(unittest.TestCase):
    def run_site(self, telem, mem=None):
        return vmcheck.run(SRC, 'step_site', telem, {} if mem is None else mem)

    def test_vm_legal(self):
        self.assertEqual(vmcheck.check(SRC, 'step_site'), [])
        self.assertEqual([p for p in vm_lint.lint(SRC) if 'def step(telem, mem)' not in p], [])

    def test_op_budget_on_every_path(self):
        # the real VM counted >= 2.6x our local counter on beam_site_v1; stay v1e-sized (issue #5)
        everything = {'sel_latched': True, 'tick': 5, 'auger_glaze_mm': 2, 'stack_fouling': 0.9, 'solar_dust_coat': 0.5,
                      'edac_seu_count': 9, 'bus_temp_k': 380, 'dep_rare_earths': 0.05, 'inv_rare_earths': 1.0,
                      'inv_regolith': 2.0, 'storage_used_t': 9.5, 'storage_cap_t': 10, 'drill_bit_temp_k': 700}
        for telem in ({}, {'bus_temp_k': None, 'solar_flux': None}, everything, dict(everything, inv_regolith=5.0)):
            self.run_site(telem)
            self.assertLessEqual(vmcheck.last_ops, 310, telem)

    def test_sleeps_in_the_dark_and_backs_off_when_hot(self):
        night = self.run_site({'solar_flux': 0.0, 'bus_temp_k': 200.0})
        self.assertEqual((night['duty_cycle'], night['drill_rpm'], night['heater_kw']), (0.0, 0.0, 0.0))
        self.assertEqual(self.run_site({'solar_flux': 1.0})['duty_cycle'], 1.0)
        self.assertEqual(self.run_site({'solar_flux': 1.0, 'bus_temp_k': 340.0})['duty_cycle'], 0.55)
        self.assertEqual(self.run_site({'solar_flux': 1.0, 'bus_temp_k': 380.0})['duty_cycle'], 0.05)

    def test_targets_and_recipes(self):
        self.assertEqual(self.run_site({})['extract_target'], 'regolith')
        rich = self.run_site({'dep_rare_earths': 0.05, 'inv_rare_earths': 2.0, 'inv_regolith': 9.0})
        self.assertEqual((rich['extract_target'], rich['recipe']), ('rare_earths', 'refine_rare_earths'))
        self.assertEqual(self.run_site({'inv_regolith': 4.0})['recipe'], 'smelt_regolith')

    def test_vents_waste_rock_only_when_full(self):
        full = {'storage_used_t': 9.5, 'storage_cap_t': 10.0, 'inv_regolith': 2.0}
        self.assertEqual(self.run_site(full)['vent'], {'regolith': 2.0})
        self.assertNotIn('vent', self.run_site(dict(full, storage_used_t=5.0)))
        self.assertNotIn('vent', self.run_site(dict(full, inv_regolith=4.0)))   # enough to smelt: keep it

    def test_fault_reflexes(self):
        mem = {}
        cmd = self.run_site({'sel_latched': True, 'tick': 10}, mem)
        self.assertTrue(cmd['avionics_power_cycle'])
        self.assertEqual(cmd['duty_cycle'], 0.0)
        self.assertNotIn('avionics_power_cycle', self.run_site({'sel_latched': True, 'tick': 11}, mem))
        glazed = self.run_site({'auger_glaze_mm': 2.0})
        self.assertEqual((glazed['drill_rpm'], glazed['bakeout_kw']), (40.0, 20.0))
        self.assertTrue(self.run_site({'stack_fouling': 0.9})['purge_valve_open'])
        self.assertTrue(self.run_site({'edac_seu_count': 3})['edac_scrub'])


if __name__ == '__main__':
    unittest.main()
