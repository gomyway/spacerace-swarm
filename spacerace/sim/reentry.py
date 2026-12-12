"""Local white-box Earth `atmospheric_reentry` sim (docs/physics.md §4.1-4.3), 0.5 s RK4.

run_reentry(step, capsule, entry_speed_ms, entry_fpa_deg, seed=None, **kw)
  -> {"success", "reason", "trace", "final"}

capsule dict (HeatshieldSpec + mass/prop; missing keys use DEFAULT_CAPSULE):
  mass_t (total at entry interface, incl. ablator + fuel), diameter_m, ablator_mass_t,
  lift_to_drag (0..0.65), has_chutes, max_thrust_kn, engine_count, isp_s, fuel_t, nozzle_eps

GUESSES (not in the spec, documented here, tune once HITL data exists):
  * Entry interface altitude = atm_top + 10 km = 120 km; entry_speed_ms is INERTIAL speed,
    entry_fpa_deg is inertial flight-path angle there. Flight plane heads east (rotation assist
    = 465.1*cos(lat), lat default Woomera).
  * Lift acts perpendicular to the air-relative velocity in the 2-D plane; drag uses C_D_belly
    on A_s = pi*(D/2)^2. The sin(bank) (cross-range) lift component is discarded.
  * Retro thrust (when throttle > 0) points opposite the air-relative velocity; nozzle
    backpressure & 0.32 throttle floor per §4.2.
  * ponytail: GUESS, unvalidated. Parachutes: auto-deploy (no command key exists) when has_chutes, alt_m < 10 km and
    v_air < 250 m/s. Canopy CdA sized so a 14.0 t capsule descends at 7.5 m/s at sea level
    (=> "parachutes alone land <= 14 t"); heavier masses descend faster and need retro.
    Inflation is load-limited to 4 g (idealised reefing) and full after 6 s.
  * g_load = |aero + thrust accel| / g0 (sensed acceleration).
  * Skip-out = climbing above entry interface + 5 km -> failure.
  * Seeded dispersions: spec's atm_disp [0.985,1.015], wind_disp [-1,1], thrust_disp
    [0.99,1.01] PLUS (conservative, not in spec) entry fpa +/-0.15 deg and speed +/-15 m/s.
"""
import math
import random

G0 = 9.80665
MU = 3.986004418e14
R_E = 6371000.0
RHO0, H_SCALE, ATM_TOP, T0 = 1.225, 8400.0, 110000.0, 288.0
K_SG = 1.7415e-4
V_CIRC = 7772.5
DT = 0.5
ENTRY_ALT = ATM_TOP + 10000.0
G_LIMIT, TD_LIMIT, CHUTE_MAX_T = 14.5, 8.0, 14.0
CHUTE_CDA = 2.0 * CHUTE_MAX_T * 1000.0 * G0 / (RHO0 * 7.5 ** 2)  # ~3985 m^2
CHUTE_ALT, CHUTE_VAIR, CHUTE_G, CHUTE_FILL_S = 10000.0, 250.0, 4.0, 6.0
WOOMERA_LAT, WOOMERA_ELEV = -30.955, 167.0
ENTRY_FPA_DEG = -4.0  # recommended launch_transit entry_fpa_deg: mid-corridor in sim and sim_ref (docs/return.md)

DEFAULT_CAPSULE = {"mass_t": 8.0, "diameter_m": 4.0, "ablator_mass_t": 0.6, "lift_to_drag": 0.3,
                   "has_chutes": True, "max_thrust_kn": 0.0, "engine_count": 1, "isp_s": 300.0,
                   "fuel_t": 0.0, "nozzle_eps": 20.0}


def load_step(path):
    """Exec a VM-legal gnc file with VM builtins (fast, no op metering) and return step()."""
    from spacerace.vmcheck import BUILTINS, check
    src = open(path).read()
    errs = check(src, "step")
    if errs:
        raise ValueError("; ".join(errs))
    ns = {"__builtins__": dict(BUILTINS, __import__=__import__)}
    exec(compile(src, path, "exec"), ns)
    return ns["step"]


def atmosphere(h_asl, atm_disp):
    if h_asl >= ATM_TOP:
        return 0.0, 0.0, 300.0
    h_eff = (1.04 if h_asl < 12000.0 else 0.90) * H_SCALE
    tau = min(1.0, max(0.0, (ATM_TOP - h_asl) / 6000.0))
    e = math.exp(-h_asl / h_eff) * tau * atm_disp
    temp = max(190.0, T0 - 0.0055 * min(h_asl, 12000.0))
    return RHO0 * e, 101325.0 * e, max(180.0, math.sqrt(401.8 * temp))


def wind(h_asl, wind_disp):
    z = (h_asl - 11500.0) / 4200.0
    return wind_disp * 26.0 * math.exp(-0.5 * z * z)


def run_reentry(step, capsule, entry_speed_ms=None, entry_fpa_deg=-3.5, seed=None,
                lat_deg=WOOMERA_LAT, elevation_m=WOOMERA_ELEV, max_time_s=4000.0, keep_trace=True):
    cap = dict(DEFAULT_CAPSULE, **(capsule or {}))
    v0 = 1.03 * V_CIRC if entry_speed_ms is None else entry_speed_ms
    fpa0 = entry_fpa_deg
    atm_d, wind_d, thr_d = 1.0, 0.0, 1.0
    if seed is not None:
        rng = random.Random(seed)
        atm_d, wind_d, thr_d = rng.uniform(0.985, 1.015), rng.uniform(-1, 1), rng.uniform(0.99, 1.01)
        fpa0 += rng.uniform(-0.15, 0.15)
        v0 += rng.uniform(-15.0, 15.0)

    D = cap["diameter_m"]
    a_s = math.pi * (D / 2.0) ** 2
    r_n = max(0.5, 0.45 * D)
    ld = min(0.65, max(0.0, cap["lift_to_drag"]))
    v_rot = 465.1 * math.cos(math.radians(lat_deg))
    eps = cap["nozzle_eps"]
    eps_norm = min(1.0, max(0.0, math.log(eps / 8.0) / math.log(15.0)))
    isp_vac = cap["isp_s"] * (0.91 + 0.13 * eps_norm)
    chute_max = CHUTE_MAX_T if cap["has_chutes"] else 0.0

    fpa = math.radians(fpa0)
    # state: r, theta, v_r, v_t, mass_kg, ablator_kg, fuel_kg
    s = [R_E + ENTRY_ALT, 0.0, v0 * math.sin(fpa), v0 * math.cos(fpa),
         cap["mass_t"] * 1000.0, cap["ablator_mass_t"] * 1000.0, cap["fuel_t"] * 1000.0]
    mem, trace = {}, []
    chute_t = -1.0  # time chutes deployed (<0 = stowed)
    t = 0.0
    peak = {"g_load": 0.0, "heat_flux_wm2": 0.0, "dyn_pressure_pa": 0.0}

    def env(st, cmd, ct):
        """Forces/rates for state st under held command cmd. ct = time since chute deploy (<0 none)."""
        r, _, vr, vt, m, abl, fuel = st
        alt = r - R_E
        h = max(0.0, alt) + max(0.0, elevation_m)
        rho, p, a_snd = atmosphere(h, atm_d)
        v_air_t = vt - v_rot * (r / R_E) - wind(h, wind_d)
        v_air = math.hypot(vr, v_air_t)
        q = 0.5 * rho * v_air * v_air
        aoa = cmd["aoa"]
        cd = 1.35 + 0.95 * abs(aoa) / 30.0
        drag = q * cd * a_s
        lift = drag * ld * (aoa / 30.0) * math.cos(math.radians(cmd["bank"]))
        if ct >= 0.0:
            full = CHUTE_CDA * min(1.0, ct / CHUTE_FILL_S + 0.02)
            cda = min(full, CHUTE_G * G0 * m / q) if q > 0 else full
            drag += q * cda
        ur, ut = (vr / v_air, v_air_t / v_air) if v_air > 1e-6 else (-1.0, 0.0)
        # drag opposite v_air; lift = v_air rotated +90 deg toward "up"
        fr = -drag * ur + lift * ut
        ft = -drag * ut - lift * ur
        thrust = mdot = 0.0
        thr = cmd["throttle"]
        if thr > 0.0 and fuel > 0.0 and cap["max_thrust_kn"] > 0.0:
            loss = min(0.72, max(0.0, (p / 101325.0) * (0.045 + 0.0072 * eps)))
            eta = max(0.20, 1.0 - loss)
            thrust = cap["max_thrust_kn"] * 1000.0 * eta * thr_d * min(1.0, max(0.32, thr)) \
                * (cmd["engines"] / cap["engine_count"])
            mdot = thrust / (isp_vac * eta * G0)
            fr -= thrust * ur
            ft -= thrust * ut
        qc = K_SG * math.sqrt(rho / r_n) * v_air ** 3
        qr = 0.0
        if v_air > 9500.0:
            qr = 1.6e4 * (rho / 0.002) ** 1.2 * ((v_air - 8500.0) / 1800.0) ** 5 * min(4.0, r_n)
        qd = qc + qr
        abl_rate = ((qd - 140000.0) * a_s) / 1.8e7 if (qd > 140000.0 and abl > 0) else 0.0
        deriv = [vr, vt / r - v_rot / R_E,
                 fr / m - MU / (r * r) + vt * vt / r,
                 ft / m - vr * vt / r,
                 -mdot - abl_rate, -abl_rate, -mdot]
        aux = {"alt": alt, "rho": rho, "p": p, "a_snd": a_snd, "v_air": v_air, "v_air_t": v_air_t,
               "q": q, "qc": qc, "qr": qr, "g": math.hypot(fr, ft) / m / G0, "thrust": thrust}
        return deriv, aux

    cmd = {"aoa": 0.0, "bank": 0.0, "throttle": 0.0, "engines": cap["engine_count"]}
    reason, success = "timeout", False
    while t < max_time_s:
        _, ax = env(s, cmd, chute_t if chute_t < 0 else t - chute_t)
        r, th, vr, vt, m, abl, fuel = s
        alt = ax["alt"]
        v_surf_t = vt - v_rot * (r / R_E)
        if cap["has_chutes"] and chute_t < 0 and alt < CHUTE_ALT and ax["v_air"] < CHUTE_VAIR:
            chute_t = t
        telem = {
            "phase": "atmospheric_reentry", "body_id": "earth", "t": t, "alt_m": alt, "r_m": r,
            "body_radius_m": R_E, "body_mu_m3_s2": MU, "body_g_ms2": G0, "gravity_ms2": G0,
            "local_g_ms2": MU / (r * r), "rot_vel_ms": v_rot, "escape_vel_ms": math.sqrt(2 * MU / r),
            "downrange_m": th * R_E, "v_radial_ms": vr, "v_tangential_ms": vt,
            "v_rel_tangential_ms": v_surf_t, "v_surface_ms": math.hypot(vr, v_surf_t),
            "speed_ms": math.hypot(vr, v_surf_t), "v_air_ms": ax["v_air"],
            "orbital_speed_ms": math.hypot(vr, vt), "wind_shear_ms": 0.0,
            "mach": ax["v_air"] / ax["a_snd"], "dyn_pressure_pa": ax["q"], "max_q_limit_pa": 72000.0,
            "aoa_deg": cmd["aoa"], "atm_pressure_pa": ax["p"],
            "heat_flux_wm2": ax["qc"] + ax["qr"], "convective_heat_wm2": ax["qc"],
            "radiative_heat_wm2": ax["qr"], "ablator_remaining_t": abl / 1000.0,
            "g_load": ax["g"], "mass_t": m / 1000.0, "stage_idx": 0, "stage_fuel_t": fuel / 1000.0,
            "engine_count": cap["engine_count"],
            "single_engine_thrust_kn": cap["max_thrust_kn"] / cap["engine_count"],
            "min_throttle": 0.32, "max_thrust_kn": cap["max_thrust_kn"], "isp_eff_s": isp_vac,
            "nozzle_eps": eps, "fairing_attached": False,
            "max_touchdown_speed_ms": TD_LIMIT, "chutes_deployed": chute_t >= 0,
            "chute_max_mass_t": chute_max,
        }
        for k in peak:
            peak[k] = max(peak[k], telem[k])
        if keep_trace:
            trace.append({k: telem[k] for k in ("t", "alt_m", "v_air_ms", "v_radial_ms", "g_load",
                                               "heat_flux_wm2", "ablator_remaining_t", "mass_t",
                                               "chutes_deployed")})
        if ax["g"] > G_LIMIT:
            reason = "rud_g_load %.2f g" % ax["g"]
            break
        if abl <= 0.0 and telem["heat_flux_wm2"] > 220000.0:
            reason = "rud_burn_through"
            break
        if alt > ENTRY_ALT + 5000.0 and vr > 0:
            reason = "skip_out"
            break
        out = step(telem, mem) or {}
        cmd = {"aoa": min(30.0, max(-30.0, float(out.get("aoa_cmd_deg", 0.0)))),
               "bank": min(180.0, max(-180.0, float(out.get("bank_deg", 0.0)))),
               "throttle": float(out.get("throttle", 0.0)),
               "engines": int(out.get("active_engines", cap["engine_count"]))}
        if 0.0 < cmd["throttle"] < 0.32:
            cmd["throttle"] = 0.32
        ct0 = chute_t if chute_t < 0 else t - chute_t
        k1, _ = env(s, cmd, ct0)
        k2, _ = env([a + 0.5 * DT * b for a, b in zip(s, k1)], cmd, ct0 if ct0 < 0 else ct0 + DT / 2)
        k3, _ = env([a + 0.5 * DT * b for a, b in zip(s, k2)], cmd, ct0 if ct0 < 0 else ct0 + DT / 2)
        k4, _ = env([a + DT * b for a, b in zip(s, k3)], cmd, ct0 if ct0 < 0 else ct0 + DT)
        s = [a + DT / 6.0 * (b + 2 * c + 2 * d + e) for a, b, c, d, e in zip(s, k1, k2, k3, k4)]
        s[5] = max(0.0, s[5])
        s[6] = max(0.0, s[6])
        t += DT
        if s[0] - R_E <= 0.0:
            vs = math.hypot(s[2], s[3] - v_rot)
            success = vs <= TD_LIMIT
            reason = "touchdown %.2f m/s" % vs if success else "hard_landing %.2f m/s" % vs
            break

    r, th, vr, vt, m, abl, fuel = s
    final = {"t": t, "alt_m": r - R_E, "v_surface_ms": math.hypot(vr, vt - v_rot * r / R_E),
             "downrange_m": th * R_E, "mass_t": m / 1000.0, "ablator_remaining_t": abl / 1000.0,
             "ablator_used_t": cap["ablator_mass_t"] - abl / 1000.0, "fuel_t": fuel / 1000.0,
             "peak_g_load": peak["g_load"], "peak_heat_flux_wm2": peak["heat_flux_wm2"],
             "peak_q_pa": peak["dyn_pressure_pa"], "chutes_deployed": chute_t >= 0}
    return {"success": success, "reason": reason, "trace": trace, "final": final}
