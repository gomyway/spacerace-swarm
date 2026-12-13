# ascent_v1b: ascent_v1 (gnc-37243, flown 3x) made independent of the server version. Same guidance.
# Why: the server went from v18.4 back to v18.3, whose flight telemetry has no body_mu_m3_s2. ascent_v1 read it and
# died at T+0 (flt-68999, tick 7043: "line 14: KeyError: 'body_mu_m3_s2'"); the lifter and the tender kit were lost.
# mu now comes from body_mu_m3_s2 when the server sends it, else from local_g_ms2 * r^2 (local g = mu / r^2), checked
# against body_g_ms2 * body_radius^2. All three fallback keys are in both the v18.3 and the v18.4 telemetry lists.
# bp_starter_lifter_mk1 from earth_woomera to a ~200 km parking orbit.
# Flight VM subset (/docs/flight-vm section 1): def step(telem, mem) -> command dict.
# S1: vertical rise, altitude pitch program, throttle to hold Q under the limit.
# S2: closed-loop radial-velocity guidance on a target altitude, explicit SECO (throttle 0.0)
# from vis-viva once periapsis clears PERI_CUT_M.

TARGET_ALT_M = 200000.0
PERI_CUT_M = 175000.0
Q_FRAC = 0.80


def mu_of(telem):
    r = telem['r_m']
    rb = telem['body_radius_m']
    mu_surface = telem.get('body_g_ms2', telem.get('gravity_ms2', 9.80665)) * rb * rb
    mu_local = telem.get('local_g_ms2', 0.0) * r * r
    if abs(mu_local - mu_surface) > 0.02 * mu_surface:
        mu_local = mu_surface
    return telem.get('body_mu_m3_s2', mu_local)


def orbit(telem, mu):
    r = telem['r_m']
    rb = telem['body_radius_m']
    vr = telem['v_radial_ms']
    vt = telem['v_tangential_ms']
    en = 0.5 * (vr * vr + vt * vt) - mu / r
    h = r * vt
    e = sqrt(max(0.0, 1.0 + 2.0 * en * h * h / (mu * mu)))
    if en >= 0.0:
        return [rb * 10.0, rb * 10.0, e]
    a = -mu / (2.0 * en)
    return [a * (1.0 - e) - rb, a * (1.0 + e) - rb, e]


def q_throttle(telem):
    q = telem['dyn_pressure_pa']
    lim = telem['max_q_limit_pa']
    if q <= Q_FRAC * lim:
        return 1.0
    return clamp(1.0 - (q - Q_FRAC * lim) / (0.12 * lim), 0.32, 1.0)


def step(telem, mem):
    if mem.get('seco', 0) == 1:
        return {"throttle": 0.0, "pitch_deg": 0.0}
    alt = telem['alt_m']
    stage = telem['stage_idx']
    mu = mu_of(telem)
    el = orbit(telem, mu)
    peri = el[0]
    if stage >= 1 and peri >= PERI_CUT_M:
        mem['seco'] = 1
        return {"throttle": 0.0, "pitch_deg": 0.0}
    if stage == 0:
        if telem['stage_fuel_t'] <= 0.0:
            return {"throttle": 1.0, "pitch_deg": 20.0, "stage_sep": True}
        if alt < 800.0:
            pitch = 90.0
        else:
            pitch = 90.0 - 68.0 * sqrt(min(1.0, (alt - 800.0) / 65000.0))
        return {"throttle": q_throttle(telem), "pitch_deg": pitch}
    r = telem['r_m']
    vr = telem['v_radial_ms']
    vt = telem['v_tangential_ms']
    dv_left = sqrt(mu / r) - vt
    thr = 1.0
    if dv_left < 200.0:
        thr = 0.32
    acc = telem['max_thrust_kn'] * thr / telem['mass_t']
    vr_des = clamp((TARGET_ALT_M - alt) / 80.0, -150.0, 400.0)
    ar = (vr_des - vr) / 15.0 + mu / (r * r) - vt * vt / r
    pitch = degrees(asin(clamp(ar / max(acc, 0.1), -0.6, 0.9)))
    return {"throttle": thr, "pitch_deg": pitch}
