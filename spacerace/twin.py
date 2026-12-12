"""Contract surface of the ascent twin (CONTRACTS.md, track gnc). Standard library only, no network.

The physics is spacerace.sim.ascent: 0.5 s polar 2D RK4 per /docs/physics, flying the server's real
bp_starter_lifter_mk1 dump (fixtures/starter_lifter.json) with the three documented seed dispersions
(atm, thrust, wind). Calibration against the paid stand run is in docs/calibration.md.
Programs load through sim.ascent.load_step: vmcheck + vm_lint gate, VM builtins only, math-only import.
"""
from spacerace.sim.ascent import load_step, run_ascent

__all__ = ['simulate_ascent', 'load_step']


def simulate_ascent(source, seed, blueprint_id='bp_starter_lifter_mk1', payload_t=0.0):  # preflight should pass 13.5 (full cargo; beam kit 13.45 t)
    """Fly `source` (def step(telem, mem)) through ascent. seco is True only for an explicit engine cutoff
    (throttle 0) into a valid orbit (periapsis >= 145 km, e < 0.22), the server's orbit_achieved test."""
    if blueprint_id != 'bp_starter_lifter_mk1':
        raise ValueError(f'unknown blueprint {blueprint_id}')
    res = run_ascent(load_step(source), payload_t=payload_t, seed=seed, trace_every=0)
    f = res['final']
    apo = f['apoapsis_m']
    return {
        'periapsis_km': round(f['periapsis_m'] / 1000.0, 6),
        'apoapsis_km': round(apo / 1000.0, 6) if apo != float('inf') else apo,
        'eccentricity': round(f['e'], 9), 'max_q_kpa': round(f['peak_q_pa'] / 1000.0, 6),
        'seco': res['reason'] == 'orbit_achieved',
        'end': res['reason'], 't_s': f['t'], 'stage_idx': f['stage_idx'],
    }
