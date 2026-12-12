"""Reentry flight program, twin and capsule design.

python3 -m unittest tests.test_reentry -v   (standard library only; any socket connect fails the run)
"""
import os
import socket
import unittest

from spacerace import reentry_design, reentry_twin, vm_lint

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
with open(os.path.join(ROOT, 'programs', 'reentry_v1.py')) as _f:
    SOURCE = _f.read()

BALLISTIC = 'def step(telem, mem):\n    return {"aoa_cmd_deg": 0.0, "bank_deg": 0.0}\n'
STEEP = {'entry_fpa_deg': -6.0}
SEEDS = range(20)


def _no_network(*a, **k):
    raise AssertionError('network access attempted')


class ReentryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._connect, cls._create = socket.socket.connect, socket.create_connection
        socket.socket.connect = _no_network
        socket.create_connection = _no_network

    @classmethod
    def tearDownClass(cls):
        socket.socket.connect, socket.create_connection = cls._connect, cls._create

    def test_program_lints(self):
        self.assertEqual(vm_lint.lint(SOURCE), [])
        self.assertLessEqual(len(SOURCE.encode()), vm_lint.MAX_SOURCE_BYTES)

    def test_twenty_seeds_land_within_limits(self):
        capsule = reentry_design.twin_capsule(10.0)
        self.assertLessEqual(capsule['mass_t'], 14.0)
        runs = [reentry_twin.simulate_reentry(SOURCE, seed, capsule) for seed in SEEDS]
        for seed, r in zip(SEEDS, runs):
            for key in ('touchdown_ms', 'peak_g', 'peak_heat_flux_wm2', 'ablator_left_t', 'landed', 'reason'):
                self.assertIn(key, r)
            self.assertTrue(r['landed'], f'seed {seed}: {r}')
            self.assertLessEqual(r['touchdown_ms'], 8.0, f'seed {seed}')
            self.assertLessEqual(r['peak_g'], 14.5, f'seed {seed}')
            self.assertGreater(r['ablator_left_t'], 0.0, f'seed {seed}')
            self.assertLessEqual(r['mass_t'], 14.0, f'seed {seed}')
        self.assertGreater(len({r['touchdown_ms'] for r in runs}), 1, 'seeds must disperse the result')
        print('\n20-seed spread: touchdown %.2f..%.2f m/s, peak g %.2f..%.2f, peak heat %.0f..%.0f kW/m2, '
              'ablator left %.3f..%.3f t' % (
                  min(r['touchdown_ms'] for r in runs), max(r['touchdown_ms'] for r in runs),
                  min(r['peak_g'] for r in runs), max(r['peak_g'] for r in runs),
                  min(r['peak_heat_flux_wm2'] for r in runs) / 1e3, max(r['peak_heat_flux_wm2'] for r in runs) / 1e3,
                  min(r['ablator_left_t'] for r in runs), max(r['ablator_left_t'] for r in runs)))

    def test_default_capsule_and_determinism(self):
        r = reentry_twin.simulate_reentry(SOURCE, 7)
        self.assertEqual(r, reentry_twin.simulate_reentry(SOURCE, 7))
        self.assertTrue(r['landed'], r)

    def test_spec_ambiguities_do_not_flip_the_result(self):
        # lift straight up instead of across the airflow; interface at atm_top instead of +10 km
        for override in ({'lift_model': 'radial'}, {'entry_alt_m': 110000.0}):
            for seed in SEEDS:
                r = reentry_twin.simulate_reentry(SOURCE, seed, override)
                self.assertTrue(r['landed'], f'{override} seed {seed}: {r}')

    def test_bad_controller_is_detected(self):
        for seed in SEEDS:
            bad = reentry_twin.simulate_reentry(BALLISTIC, seed, STEEP)
            self.assertFalse(bad['landed'], f'seed {seed}: {bad}')
            self.assertEqual(bad['reason'], 'rud_g_load')
            self.assertIsNone(bad['touchdown_ms'])
            good = reentry_twin.simulate_reentry(SOURCE, seed, STEEP)
            self.assertTrue(good['landed'], f'seed {seed}: {good}')

    def test_failure_modes(self):
        self.assertEqual(reentry_twin.simulate_reentry(SOURCE, 0, {'has_chutes': False})['reason'], 'hard_landing')
        self.assertEqual(reentry_twin.simulate_reentry(SOURCE, 0, {'ablator_mass_t': 0.02})['reason'],
                         'rud_burn_through')
        self.assertEqual(reentry_twin.simulate_reentry(SOURCE, 0, {'entry_fpa_deg': -0.5})['reason'], 'skip_out')
        crash = 'def step(telem, mem):\n    return {"aoa_cmd_deg": telem["no_such_key"]}\n'
        self.assertEqual(reentry_twin.simulate_reentry(crash, 0)['reason'], 'vm_error')
        with self.assertRaises(ValueError):
            reentry_twin.simulate_reentry('import os\n', 0)

    def test_capsule_action(self):
        a = reentry_design.capsule_action()
        self.assertEqual(a['kind'], 'design_parametric_vehicle')
        self.assertLessEqual(set(a), {'kind', 'name', 'frame', 'stages', 'fairing', 'heatshield', 'modules',
                                      'solar_area_m2', 'radiator_area_m2', 'cargo_capacity_t', 'vacuum_only'})
        self.assertEqual(set(a['heatshield']), {'diameter_m', 'ablator_mass_t', 'lift_to_drag', 'has_chutes'})
        self.assertTrue(a['heatshield']['has_chutes'])
        self.assertTrue(0.0 <= a['heatshield']['lift_to_drag'] <= 0.65)
        self.assertEqual(a['cargo_capacity_t'], 10.0)
        for st in a['stages']:
            self.assertLessEqual(set(st), {'name', 'propellant', 'propellant_mass_t', 'engine_count',
                                           'thrust_per_engine_kn', 'nozzle_expansion_ratio', 'reusable', 'dry_mass_t'})
        self.assertLessEqual(reentry_design.mass_budget(10.0)['entry_mass_t'], 14.0)
        with self.assertRaises(ValueError):
            reentry_design.capsule_action(11.0)

    def test_return_launch_action(self):
        a = reentry_design.return_launch_action('asm_capsule_1', cargo={'zblan_fiber': 10.0})
        self.assertEqual(a['kind'], 'launch_transit')
        self.assertEqual(a['assembly_id'], 'asm_capsule_1')
        self.assertLessEqual(set(a), {'kind', 'assembly_id', 'destination_node', 'target_body', 'target_lat_deg',
                                      'target_lon_deg', 'launch_azimuth_deg', 'tof_hours', 'cargo', 'kits',
                                      'transfer_mode', 'entry_fpa_deg', 'weather_override'})
        self.assertTrue(-89.0 <= a['entry_fpa_deg'] <= -0.1)
        self.assertTrue(1.0 <= a['tof_hours'] <= 200000.0)
        self.assertEqual(a['cargo'], {'zblan_fiber': 10.0})
        self.assertNotIn('cargo', reentry_design.return_launch_action('asm_capsule_1'))
        with self.assertRaises(ValueError):
            reentry_design.return_launch_action('asm_capsule_1', entry_fpa_deg=0.0)


if __name__ == '__main__':
    unittest.main()
