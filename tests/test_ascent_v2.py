"""ascent_v2 = ascent_v1 + Stage-1 landing reserve. Offline only (local sims + twin).

python3 -m unittest discover -s tests -p test_ascent_v2.py -v   (ASCENT_V2_N=<seeds> changes the 200-seed Monte Carlo)
"""
import os
import random
import unittest

from spacerace import twin, vm_lint, vmcheck
from spacerace.sim import ascent as sim
from spacerace.sim_ref import ascent as ref

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
V1 = open(os.path.join(ROOT, 'programs', 'ascent_v1.py')).read()
V2 = open(os.path.join(ROOT, 'programs', 'ascent_v2.py')).read()
N = int(os.environ.get('ASCENT_V2_N', '200'))
PERI_FLOOR_KM = 145.0


def wind(seed):
    return random.Random(1000 + seed).uniform(0.0, 30.0)


def summary(mod, r):
    """-> periapsis km, S1 fuel at sep t, S2 fuel left t (both sims, their own result shapes)."""
    f = r['final']
    if mod is sim:
        return f['periapsis_m'] / 1000.0, f['s1_fuel_at_sep_t'], f['remaining_fuel_t']
    sep = f['booster_sep_state']
    return f['periapsis_m'] / 1000.0, sep['fuel_t'] if sep else None, f['stage_fuel_t'][-1]


class AscentV2(unittest.TestCase):
    def test_vm_legal(self):
        self.assertEqual(vmcheck.check(V2, 'step'), [])
        self.assertEqual(vm_lint.lint(V2), [])
        self.assertLessEqual(len(V2.encode()), 24576)

    def test_matches_v1_except_staging(self):
        """Every command v2 flies equals what qualified v1 would command on the same telemetry, except the
        early stage_sep tick (S1 kept for landing). Both see identical telem; each keeps its own mem."""
        s1, s2 = sim.load_step(V1), sim.load_step(V2)
        mem1, diffs = {}, []

        def both(tel, mem):
            out = s2(tel, mem)
            ref_out = s1(dict(tel), mem1)
            if out != ref_out:
                diffs.append((tel['t'], tel['stage_idx'], out, ref_out))
            return out

        r = sim.run_ascent(both, payload_t=0.0, wind_shear_ms=6.16)
        self.assertTrue(r['success'], r['reason'])
        self.assertEqual(len(diffs), 1, diffs[:3])
        self.assertTrue(diffs[0][2].get('stage_sep'))
        self.assertGreater(r['final']['s1_fuel_at_sep_t'], 30.0)

    def test_monte_carlo_both_sims(self):
        for mod in (sim, ref):
            for payload in (0.0, 12.0):
                for seed in range(N):
                    r = mod.run_ascent(V2, payload_t=payload, seed=seed, wind_shear_ms=wind(seed))
                    peri, s1, s2 = summary(mod, r)
                    tag = (mod.__name__, payload, seed)
                    self.assertTrue(r['success'], (tag, r['reason']))
                    self.assertGreaterEqual(peri, 174.0, tag)
                    self.assertGreater(s1, 30.0, tag)  # booster_landing needs > 0.1 t; keep the whole reserve
                    self.assertGreater(s2, 5.0, tag)

    def test_twin(self):
        for seed in range(50):
            r = twin.simulate_ascent(V2, seed)
            self.assertTrue(r['seco'], (seed, r))
            self.assertGreaterEqual(r['periapsis_km'], PERI_FLOOR_KM + 25.0, (seed, r))

    def test_booster_lands_from_v2_separation(self):
        path = os.path.join(ROOT, 'programs', 'booster_landing_v1.py')
        if not os.path.exists(path):
            self.skipTest('no booster_landing_v1.py')
        from spacerace.sim.landing import load_step, run_booster_landing
        land = load_step(path)
        for payload in (0.0, 12.0):
            for seed in range(20):
                f = sim.run_ascent(V2, payload_t=payload, seed=seed, wind_shear_ms=wind(seed))['final']
                s = f['separations'][0]
                r = run_booster_landing(land, seed=seed, alt_m=s['alt_m'], downrange_m=s['downrange_m'],
                                        v_r=s['v_r'], v_t_rel=s['v_t'] - f['v_rot_ms'], fuel_t=s['fuel_t'])
                self.assertTrue(r['success'], (payload, seed, r['reason']))


if __name__ == '__main__':
    unittest.main()
