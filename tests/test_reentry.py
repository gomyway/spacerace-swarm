"""programs/reentry_v1.py through spacerace/sim/reentry.py (and once through sim_ref).

PYTHONPATH=. python3 tests/test_reentry.py -v   (standard library only, no network, ~21 s)
Trimmed port of spacerace-swarm tests/test_reentry.py (full 14-fpa x 200-seed sweep took ~77 s).
"""
import os
import unittest

from spacerace import vm_lint, vmcheck
from spacerace.sim.reentry import ENTRY_FPA_DEG, V_CIRC, load_step, run_reentry

PROG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'programs', 'reentry_v1.py')
V_NOM = 1.03 * V_CIRC

# Return capsule for the ~12 t kit (docs/return.md): 12 cargo + frame_orbital 3.0 + heatshield 1.2
# + thruster 1.4 + ablator 0.3 + fuel 2.5 = 20.4 t. Above 14 t, so chutes + retro; 2.5 t fuel also
# lands it with NO chutes in both sims (the chute model is a guess).
RETURN_CAPSULE = {'mass_t': 20.4, 'diameter_m': 4.5, 'ablator_mass_t': 0.3, 'lift_to_drag': 0.3,
                  'has_chutes': True, 'max_thrust_kn': 480.0, 'isp_s': 450.0, 'fuel_t': 2.5}


def capsule(mass_t, chutes=True):
    retro = mass_t > 14.0 or not chutes
    return {'mass_t': mass_t, 'diameter_m': 4.0, 'ablator_mass_t': 0.6, 'lift_to_drag': 0.3,
            'has_chutes': chutes, 'max_thrust_kn': 480.0 if retro else 0.0, 'isp_s': 450.0,
            'fuel_t': 1.5 if retro else 0.0}


class Reentry(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = open(PROG).read()
        cls.step = staticmethod(load_step(PROG))

    def test_vm_legal_and_op_budget(self):
        self.assertEqual(vmcheck.check(self.src, 'step'), [])
        self.assertEqual(vm_lint.lint(self.src), [])
        worst = [0]

        def metered(telem, mem):
            if int(telem['t'] * 2) % 40 == 0 or telem['alt_m'] < 300:
                out = vmcheck.run(self.src, 'step', telem, mem)
                worst[0] = max(worst[0], vmcheck.last_ops)
                return out
            return self.step(telem, mem)
        r = run_reentry(metered, capsule(20.0), V_NOM, ENTRY_FPA_DEG)
        self.assertTrue(r['success'], r['reason'])
        self.assertLess(worst[0], 4000)

    def test_corridor(self):
        worst_abl = 0.0
        for fpa in (-2.0, -3.0, -4.0, -5.0, -6.0, -7.0):
            for vs in (0.98, 1.03, 1.05):
                for m in (2.0, 8.0, 14.0, 20.0):
                    r = run_reentry(self.step, capsule(m), vs * V_CIRC, fpa, keep_trace=False)
                    self.assertTrue(r['success'], (fpa, vs, m, r['reason']))
                    worst_abl = max(worst_abl, r['final']['ablator_used_t'])
        self.assertLess(worst_abl, 0.3)  # 0.3 t ablator carried by RETURN_CAPSULE

    def test_dispersions(self):
        no_chutes = dict(RETURN_CAPSULE, has_chutes=False)
        for cap in (capsule(8.0), RETURN_CAPSULE, no_chutes):
            for seed in range(50):
                r = run_reentry(self.step, cap, V_NOM, ENTRY_FPA_DEG, seed=seed, keep_trace=False)
                self.assertTrue(r['success'], (cap['mass_t'], cap['has_chutes'], seed, r['reason']))
                self.assertLess(r['final']['peak_g_load'], 6.0)

    def test_retro_only_and_skip_out(self):
        self.assertTrue(run_reentry(self.step, capsule(8.0, chutes=False), V_NOM, ENTRY_FPA_DEG)['success'])
        self.assertEqual(run_reentry(self.step, capsule(8.0), 1.05 * V_CIRC, -1.5)['reason'], 'skip_out')

    def test_reference_sim(self):
        # independent sim, different chute/entry/engine guesses (110 km EI, CdA 3500, kerolox eps 8)
        from spacerace.sim_ref.reentry import run_reentry as ref_run
        for chutes in (True, False):
            cap = {'mass_t': 20.4, 'heatshield': {'diameter_m': 4.5, 'ablator_mass_t': 0.3, 'lift_to_drag': 0.3,
                                                  'has_chutes': chutes},
                   'stage': {'engine_count': 1, 'thrust_per_engine_kn': 480.0, 'propellant': 'kerolox',
                             'propellant_mass_t': 2.5, 'nozzle_expansion_ratio': 8.0}}
            for seed in range(10):
                r = ref_run(PROG, cap, V_NOM, ENTRY_FPA_DEG, seed=seed)
                self.assertTrue(r['success'], (chutes, seed, r['reason']))


if __name__ == '__main__':
    unittest.main()
