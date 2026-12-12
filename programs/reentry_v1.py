# reentry_v1: atmospheric_reentry flight program for the zero-g return capsule.
# Author: Alan. Ported unchanged in logic from origin/design-alan:gnc/reentry.py
# (only this header was rewritten; the credit is kept in comments, like ascent_v1, because
# the flight VM grammar in /docs/flight-vm does not list string-expression statements).
# Flight VM subset (/docs/flight-vm section 1): def step(telem, mem) -> command dict.
# Entry: max-|aoa| lifting flight; bank modulates the vertical lift fraction u = cos(bank).
#   u tracks a sink-rate reference (prevents skip-out, flattens the dive); g/heat overrides force lift-up.
# Terminal: if mass > chute_max_mass_t (or no chutes) fire retro, tracking a braking-curve
#   descent-rate reference so touchdown <= max_touchdown_speed_ms.

def step(telem, mem):
    g0 = 9.80665
    vr = telem["v_radial_ms"]
    gl = telem["g_load"]
    alt = telem["alt_m"]
    mass = telem["mass_t"]

    # --- entry lift control ---
    vr_ref = mem.get("vr_ref", -30.0)
    u = clamp((vr_ref - vr) / 20.0, -1.0, 1.0)
    g_cap = mem.get("g_cap", 9.0)
    if gl > g_cap - 3.0:
        u = max(u, clamp((gl - (g_cap - 3.0)) / 3.0, 0.0, 1.0))
    if telem["heat_flux_wm2"] > mem.get("q_cap", 2.5e6):
        u = 1.0
    bank = degrees(acos(u))
    cmd = {"aoa_cmd_deg": 30.0, "bank_deg": bank, "throttle": 0.0}

    # --- terminal retro-propulsion ---
    f_max = telem["max_thrust_kn"]
    need_retro = mass > telem["chute_max_mass_t"]
    if need_retro and f_max > 0.0 and telem["stage_fuel_t"] > 0.0 and alt < 8000.0 and telem["v_air_ms"] < 400.0:
        a_max = f_max / mass  # kN / t = m/s^2 (vacuum; backpressure margin below)
        g = telem["local_g_ms2"]
        v_td = 0.5 * telem["max_touchdown_speed_ms"]
        sink = -vr
        # descent-rate reference: braking curve with 50% of thrust authority, aimed 2 m above ground
        # (linear branch keeps the slow chute-descent case from being skipped until too late)
        h = max(0.0, alt - 2.0)
        v_ref = min(sqrt(v_td * v_td + 2.0 * 0.5 * a_max * h), v_td + 0.15 * h)
        a_thr_prev = mem.get("a_thr", 0.0)
        a_aero = max(0.0, gl * g0 - a_thr_prev)
        # dead-beat over one 0.5 s step; fire only if coasting would overshoot the reference
        a_req = g - a_aero + (sink - v_ref) / 0.5
        thr = a_req / (0.85 * a_max)
        if sink + (g - a_aero) * 0.5 <= v_ref:
            thr = 0.0
        else:
            thr = clamp(thr, telem["min_throttle"], 1.0)
        mem["a_thr"] = thr * 0.85 * a_max
        cmd["throttle"] = thr
    else:
        mem["a_thr"] = 0.0
    return cmd
