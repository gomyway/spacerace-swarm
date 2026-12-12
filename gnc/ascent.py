# VM-legal ascent flight software: def step(telem, mem) -> dict  (docs/flight-vm.md).
# No `is`, try, lambda, class, //=, %=, **=; math via VM builtins only. Vehicle facts come from telem.
# Strategy: vertical rise -> reference-FPA gravity turn with Q / Q-alpha / g limiting ->
# stage 1 cutoff with a landing reserve -> closed-loop radial-velocity guidance to an insertion altitude ->
# explicit SECO (throttle 0.0) once periapsis clears the safe floor. Fairing goes once the air is gone.

KICK_V = 55.0           # air speed (m/s) that ends the vertical rise
H_TURN = 20000.0        # m, reference FPA profile 90/(1+h/H_TURN) for stage 1
K_FPA = 1.0             # FPA-tracking gain (deg pitch per deg FPA error)
Q_FRAC = 0.62           # throttle back to hold Q under this fraction of max_q_limit_pa
QA_FRAC = 0.18          # keep Q*sin(aoa) under this fraction of max_q_limit_pa (RUD at 0.30)
G_MAX = 5.5             # axial g cap via throttle
S1_RESERVE = 0.085      # fraction of stage-1 propellant kept for booster landing
H_INS = 185000.0        # insertion altitude target (m)
PERI_SECO = 152000.0    # SECO once periapsis altitude >= this (server floor is 145 km)
VR_T = 150.0           # s, altitude-error time constant of the radial-velocity guidance
PITCH_MIN = 10.0       # deg below horizontal the upper stage may point


def step(telem, mem):
    t = telem["t"]
    if len(mem) == 0:
        mem["s1_fuel0"] = telem["stage_fuel_t"]
        mem["thr"] = 1.0
        mem["seco"] = 0
    if mem["seco"] == 1:
        return {"throttle": 0.0, "pitch_deg": 0.0}

    mu = telem["body_mu_m3_s2"]
    r = telem["r_m"]
    R = telem["body_radius_m"]
    vr = telem["v_radial_ms"]
    vt = telem["v_tangential_ms"]
    alt = telem["alt_m"]
    si = telem["stage_idx"]
    q = telem["dyn_pressure_pa"]
    qlim = telem["max_q_limit_pa"]
    m = telem["mass_t"]
    fmax = telem["max_thrust_kn"]

    # vis-viva elements
    en = 0.5 * (vr * vr + vt * vt) - mu / r
    h = r * vt
    e = sqrt(max(0.0, 1.0 + 2.0 * en * h * h / (mu * mu)))
    peri = -1.0e9
    apo = 1.0e12
    if en < 0.0:
        a = -mu / (2.0 * en)
        peri = a * (1.0 - e) - R
        apo = a * (1.0 + e) - R

    out = {}
    # staging: stage 0 keeps a landing reserve, later stages burn dry
    nst = telem.get("stage_count", 2)
    if si < nst - 1:
        fuel = telem["stage_fuel_t"]
        if (si == 0 and fuel <= S1_RESERVE * mem["s1_fuel0"]) or (si > 0 and fuel <= 0.001):
            out["stage_sep"] = True
            mem["thr"] = 1.0
            mem["sep_t"] = t
    if telem["fairing_attached"] and telem["atm_pressure_pa"] < 1.0 and alt > 50000.0:
        out["fairing_jettison"] = True

    # SECO
    # SECO: periapsis clear, or last stage dry (spec has no auto-SECO; a dry tank in a valid orbit still needs it)
    if peri >= PERI_SECO or (si >= nst - 1 and telem["stage_fuel_t"] <= 0.0):
        mem["seco"] = 1
        out["throttle"] = 0.0
        out["pitch_deg"] = 0.0
        return out

    # air-relative flight path angle (deg)
    v_air_t = vt - telem["rot_vel_ms"] * r / R - telem["wind_shear_ms"]
    v_air = hypot(vr, v_air_t)
    fpa = 90.0
    if v_air > 15.0:
        fpa = degrees(atan2(vr, v_air_t))

    acc = fmax * 1000.0 / (m * 1000.0 + 1e-9)   # m/s^2 at full throttle
    if si == 0:
        # gravity turn: track a reference air-relative flight-path angle 90/(1+h/H_TURN) using AoA
        if v_air < KICK_V:
            pitch = 90.0
        else:
            fr = 90.0 / (1.0 + alt / H_TURN)
            pitch = fr + K_FPA * (fr - fpa)
    else:
        # closed-loop radial-velocity guidance
        g_eff = mu / (r * r) - vt * vt / r
        vr_des = clamp((H_INS - alt) / VR_T, -150.0, 1800.0)
        if acc > 0.1:
            s = clamp((g_eff + (vr_des - vr) / 15.0) / acc, -0.9, 0.97)
        else:
            s = 0.0
        pitch = degrees(asin(s))

    # Q-alpha limit: keep commanded pitch near the air-relative velocity vector while Q is significant
    if q > 1000.0 and v_air > 40.0:
        amax = degrees(asin(clamp(QA_FRAC * qlim / q, 0.0, 1.0)))
        pitch = clamp(pitch, fpa - amax, fpa + amax)
    pitch = clamp(pitch, -PITCH_MIN, 90.0)

    # throttle: Q hold + g cap
    thr = mem["thr"]
    qt = Q_FRAC * qlim
    if q > qt:
        thr = thr - 0.08 * (q - qt) / qt - 0.02
    else:
        thr = thr + 0.05
    if acc > 0.1:
        thr = min(thr, G_MAX * 9.80665 / acc)
    thr = clamp(thr, 0.32, 1.0)
    mem["thr"] = thr
    out["throttle"] = thr
    out["pitch_deg"] = pitch
    return out
