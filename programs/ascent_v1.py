# ascent_v1: bp_starter_lifter_mk1 from earth_woomera to a ~200 km parking orbit.
# Flight VM subset (/docs/flight-vm section 1): def step(telem, mem) -> command dict.
# S1: vertical rise, altitude pitch program, throttle to hold Q under the limit.
# S2: closed-loop radial-velocity guidance on a target altitude, explicit SECO (throttle 0.0)
# from vis-viva once periapsis clears PERI_CUT_M.

TARGET_ALT_M = 200000.0
PERI_CUT_M = 175000.0
Q_FRAC = 0.80


def orbit(telem):
    r = telem['r_m']
    mu = telem['body_mu_m3_s2']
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
    el = orbit(telem)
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
    mu = telem['body_mu_m3_s2']
    dv_left = sqrt(mu / r) - vt
    thr = 1.0
    if dv_left < 200.0:
        thr = 0.32
    acc = telem['max_thrust_kn'] * thr / telem['mass_t']
    vr_des = clamp((TARGET_ALT_M - alt) / 80.0, -150.0, 400.0)
    ar = (vr_des - vr) / 15.0 + mu / (r * r) - vt * vt / r
    pitch = degrees(asin(clamp(ar / max(acc, 0.1), -0.6, 0.9)))
    return {"throttle": thr, "pitch_deg": pitch}
