"""Simulator test: programs/zerog_site_v1.py through spacerace/sim/site.py at leo_freeflyer, 9.05 t no-battery factory.

PYTHONPATH=. python3 tests/test_zerog_sim.py   (stdlib only, no network; prints the scenario table)

site.py runs the factory directly via its `assembly` override; a thin vmcheck shim injects the freeflyer
background collision risk (median 34.5 %, est. spread 25..50 %) and the wear model
(0.002 + 0.000155 * risk_pct per active tick), which site.py does not model, plus inv_* input telemetry drawn down 1 batch per productive tick.
"""
import os
import random
import unittest

from spacerace import vmcheck
from spacerace.sim import site

SRC = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        'programs', 'zerog_site_v1.py')).read()
E, H = 1.4, 1.15  # zero_g_biopharma energy / heat multipliers (catalog)
# frame_orbital + shipyard_core + solar_array + radiator (fixtures/v1_catalog.json); storage 50 + 40 kWh, no battery_bank
FACTORY = {
    'solar_kw': 120.0, 'battery_kwh': 90.0, 'rad_cap_kw': 6.0 + 10.0 + 180.0,
    'base_draw_kw': 4.0 + 1.5, 'base_heat_kw': 3.0 + 4.0,
    'compute_kw': 24.0 * E, 'compute_heat_kw': 22.0 * H, 'pflops': 1.0,
    'm_proxy_t': 9.05, 'heat_cap_kwh_per_k': 30.0 * 9.05 / 11.1,  # est.: scaled from the compute kit guess
}
SCENARIOS = ('nominal', 'high_heat', 'kessler_debris', 'orbital_conjunction', 'cme_storm', 'coolant_leak')
SEEDS = range(5)
TICKS = 120
OPS_MAX = 300
HEALTH_MIN = 0.80  # stow line without a tender
RECIPE_IN = {'refined_rare': 0.25, 'silicon': 0.2, 'water_ice': 0.8}
BATCHES = 8  # L1 3 + L2 5 batches of inputs, reported as inv_* telemetry (U2: key names est.)


class Shim:
    """Stands in for vmcheck inside site.py: freeflyer risk + wear in, hazard-gating checks out."""

    def __init__(self, seed):
        self.rng, self.wear, self.min_h = random.Random(1000 + seed), 0.0, 1.0
        self.bad, self.productive, self.last_ops, self.VmError = [], 0, 0, vmcheck.VmError
        self.done_before_stow = 0  # batches finished while health >= the 0.80 stow line
        self.batches = BATCHES

    def run(self, source, entry, telem, mem):
        telem['node_id'] = 'leo_freeflyer'
        if not telem['in_conjunction']:
            telem['collision_risk_pct'] = self.rng.uniform(25.0, 50.0)  # est. around the 34.5 % median
        for k, per in RECIPE_IN.items():
            telem['inv_' + k] = per * self.batches
        h = telem['health'] - self.wear
        telem['health'] = h
        self.min_h = min(self.min_h, h)
        cmd = vmcheck.run(source, entry, telem, mem)
        self.last_ops = vmcheck.last_ops
        duty = cmd.get('duty_cycle', 0.0) if isinstance(cmd, dict) else 0.0
        hazard = (telem['in_conjunction'] or telem['flare_active'] or telem['collision_risk_pct'] > 45.0
                  or telem['orbital_debris_t'] > 4.0 or telem['sel_latched'])
        if hazard and duty > 0.0:
            self.bad.append((telem['tick'], duty))
        if duty > 0.0:
            self.wear += 0.002 + 0.000155 * telem['collision_risk_pct']
            if not telem['sel_latched'] and 218.0 <= telem['bus_temp_k'] <= 335.0:
                self.productive += 1
                if self.batches > 0 and h >= HEALTH_MIN:
                    self.done_before_stow += 1
                self.batches = max(0, self.batches - 1)  # est. 1 run/tick (fab_rate 1.0, U1 unknown)
        return cmd


def run(scenario, seed):
    shim = Shim(seed)
    real, site.vmcheck = site.vmcheck, shim
    try:
        r = site.run_site(SRC, scenario, ticks=TICKS, seed=seed, assembly=FACTORY)
    finally:
        site.vmcheck = real
    s = r['stats']
    return {'tmin': s['tmin'], 'tmax': s['tmax'], 'vm_err': len(s['vm_errors']), 'ops': s['max_ops'],
            'sim_min_h': s['min_health'], 'min_h': min(shim.min_h, s['min_health'] - shim.wear),
            'wear': shim.wear, 'done_before_stow': shim.done_before_stow, 'gate_viol': len(shim.bad), 'productive': shim.productive, 'reason': r['reason']}


class ZerogSim(unittest.TestCase):
    rows = {}

    @classmethod
    def setUpClass(cls):
        cls.rows = {(sc, sd): run(sc, sd) for sc in SCENARIOS for sd in SEEDS}
        print('\nscenario              seed  Tmin   Tmax   ops vmE gateV prod  wear  simMinH minH  reason')
        for (sc, sd), x in cls.rows.items():
            print(f"{sc:21s} {sd:4d} {x['tmin']:6.1f} {x['tmax']:6.1f} {x['ops']:4d} {x['vm_err']:3d} "
                  f"{x['gate_viol']:5d} {x['productive']:4d} {x['wear']:.3f} {x['sim_min_h']:.3f}  "
                  f"{x['min_h']:.3f} {x['reason']}")

    def test_no_thermal_runaway(self):
        for k, x in self.rows.items():
            self.assertTrue(218.0 <= x['tmin'] and x['tmax'] <= 395.0, (k, x))

    def test_no_vm_fault_and_ops_budget(self):
        for k, x in self.rows.items():
            self.assertEqual(x['vm_err'], 0, (k, x))
            self.assertLessEqual(x['ops'], OPS_MAX, (k, x))

    def test_duty_zero_in_conjunction_flare_risk(self):
        for k, x in self.rows.items():
            self.assertEqual(x['gate_viol'], 0, (k, x))

    def test_kessler_never_works(self):
        for sd in SEEDS:
            self.assertEqual(self.rows[('kessler_debris', sd)]['productive'], 0)

    def test_produces_in_nominal(self):
        for sd in SEEDS:
            self.assertGreater(self.rows[('nominal', sd)]['productive'], 0)

    def test_batches_finish_before_the_stow_line(self):
        # Over 120 unstowed ticks wear at ~35 % risk takes health well under 0.80 (that is guard_v2's job: it stows
        # at 0.80 and on idle). What the plan needs is that all batches finish before health reaches the stow line.
        # kessler: sim MMOD hits (15 %/tick) are environmental; the policy answer is abort/stow, not this program.
        for (sc, sd), x in self.rows.items():
            if sc in ('nominal', 'high_heat'):
                self.assertGreaterEqual(x['done_before_stow'], BATCHES, ((sc, sd), x))


if __name__ == '__main__':
    unittest.main(verbosity=2)
