"""Zero-g return capsule reentry sweep (local sim only, no network).

Flies programs/reentry_v1.py through spacerace/sim/reentry.py at the planned capsule masses
x seeds x live wind shear x entry FPA; prints P(touchdown <= 8 m/s), touchdown p50/p95/max,
peak g and peak heat per cell.

Live wind shear: spacerace/sim/reentry.py only has the seeded jet stream, so its `wind` is
swapped for the physics.md:108 live-shear formula (module global, looked up at call time).
Note the formula keeps 0.32 x shear at ground level, so the capsule drifts with the surface
wind under chutes and touchdown speed = hypot(sink, drift) grows with shear.

    PYTHONPATH=. python3 scripts/reentry_sweep.py [--seeds 20]
"""
import argparse
import math
import os

from spacerace.sim import reentry as R

PROG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'programs', 'reentry_v1.py')
SHIELD = {'diameter_m': 4.5, 'ablator_mass_t': 0.25, 'lift_to_drag': 0.3, 'has_chutes': True}
# entry masses (t, at the interface): est. 6.1 t capsule + cargo
CASES = {
    'plan 9.7t (3.6t product)': dict(SHIELD, mass_t=9.7),
    'worst 13.4t': dict(SHIELD, mass_t=13.4),
    # est. deorbit stage (25 kN methalox, isp ~360 s est.) keeping 1.0 t: the program only fires
    # retro above chute_max_mass_t (14 t), so here the fuel is dead mass under chutes.
    'retro 10.7t (+1.0t fuel)': dict(SHIELD, mass_t=10.7, max_thrust_kn=25.0, isp_s=360.0, fuel_t=1.0,
                                     nozzle_eps=16.0),
}
SHEARS = (0.0, 6.16, 13.0, 26.0, 39.0, 52.0)
FPAS = (-3.5, -4.0, -5.0)
TD_LIMIT = 8.0
_orig_wind = R.wind   # seeded jet stream (shear 0 case)


def live_wind(shear):
    """physics.md:108 live synoptic shear (Earth jet stream 11500 m, width 4200 m)."""
    def wind(h_asl, wind_disp):
        if shear == 0.0:
            return _orig_wind(h_asl, wind_disp)
        z = (h_asl - 11500.0) / 4200.0
        sign = -1.0 if wind_disp < -0.15 else 1.0
        fade = min(1.0, max(0.0, (R.ATM_TOP - h_asl) / 35000.0))
        return sign * shear * (0.32 + 0.68 * math.exp(-0.5 * z * z)) * fade * (1.0 + 0.10 * wind_disp)
    return wind


def run_cell(step, cap, fpa, shear, seeds):
    """Fly `seeds` seeded reentries; return summary dict (touchdown inf = never reached the ground)."""
    R.wind = live_wind(shear)
    try:
        runs = [R.run_reentry(step, cap, None, fpa, seed=s, keep_trace=False) for s in range(seeds)]
    finally:
        R.wind = _orig_wind
    td = sorted(r['final']['v_surface_ms'] if r['final']['alt_m'] <= 0.0 else math.inf for r in runs)
    ok = sum(1 for r in runs if r['success'])
    return {'p_ok': ok / seeds, 'td_p50': td[len(td) // 2], 'td_p95': td[min(len(td) - 1, int(0.95 * len(td)))],
            'td_max': td[-1], 'peak_g': max(r['final']['peak_g_load'] for r in runs),
            'peak_heat_kw': max(r['final']['peak_heat_flux_wm2'] for r in runs) / 1000.0,
            'fails': sorted({r['reason'].split()[0] for r in runs if not r['success']})}


def sweep(seeds=20, cases=CASES, fpas=FPAS, shears=SHEARS):
    step = R.load_step(PROG)
    return [(name, fpa, sh, run_cell(step, cap, fpa, sh, seeds))
            for name, cap in cases.items() for fpa in fpas for sh in shears]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--seeds', type=int, default=20)
    a = ap.parse_args()
    print(f'{"case":26s} {"fpa":>5s} {"shear":>6s} {"P(ok)":>6s} {"td50":>6s} {"td95":>6s} {"tdmax":>6s} '
          f'{"peak_g":>6s} {"heat_kW":>8s} fails')
    for name, fpa, sh, c in sweep(a.seeds):
        print(f'{name:26s} {fpa:5.1f} {sh:6.2f} {c["p_ok"]:6.2f} {c["td_p50"]:6.2f} {c["td_p95"]:6.2f} '
              f'{c["td_max"]:6.2f} {c["peak_g"]:6.2f} {c["peak_heat_kw"]:8.0f} {",".join(c["fails"])}')


if __name__ == '__main__':
    main()
