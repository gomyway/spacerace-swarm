"""Local white-box twin of the Space Race 0.5 s polar RK4 ascent engine (docs/physics.md §4.1-4.3).

run_ascent(step, vehicle, pad, azimuth_deg, payload_t, seed=None, ...) -> {"success", "reason", "trace", "final"}
`step` is a python callable `step(telem, mem) -> dict` or VM source text (see load_step).
`vehicle` uses the design_parametric_vehicle shape: {"stages": [StageSpec...], "fairing": FairingSpec|None, "frame_mass_t": t}.
"""
import math
import random

G0 = 9.80665
MU = 3.986004418e14
R_E = 6371000.0
RHO0, P0, H_SCALE, ATM_TOP, TEMP0, GAMMA_R, K_SG = 1.225, 101325.0, 8400.0, 110000.0, 288.0, 401.8, 1.7415e-4
JET = (11500.0, 4200.0, 26.0)  # Earth (peak_alt_m, width_m, amp_ms)
DT = 0.5

PROP = {  # base vac Isp, tank_mass_frac
    "kerolox": (342.0, 0.042), "methalox": (378.0, 0.048), "hydrolox": (455.0, 0.075),
    "lh2_ntp": (880.0, 0.115), "xenon_hall": (2900.0, 0.110),
}
WOOMERA = {"id": "earth_woomera", "lat_deg": -30.955, "elevation_m": 167.0,
           "min_azimuth_deg": -15.0, "max_azimuth_deg": 185.0}



def load_blueprint(path=None):
    """design_parametric_vehicle-shaped dict from the server's bp_starter_lifter_mk1 dump (fixtures/starter_lifter.json).
    GUESS: blueprint dry_mass_t minus stage dries minus fairing (~4.21 t: frame/avionics) rides to orbit on the last stage."""
    import json
    import os
    path = path or os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "fixtures", "starter_lifter.json")
    with open(path) as f:
        bp = json.load(f)
    fair = bp.get("fairing") or None
    if fair and not fair.get("diameter_m"):
        fair = None
    rest = bp["dry_mass_t"] - sum(s["dry_mass_t"] for s in bp["stages"]) - (fair.get("mass_t", 0.0) if fair else 0.0)
    return {"name": bp["name"], "frame_mass_t": max(0.0, rest), "stages": bp["stages"], "fairing": fair,
            "cargo_capacity_t": bp.get("cargo_capacity_t")}


STARTER_LIFTER = load_blueprint()


def clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def dry_mass_floor(st, vacuum_built=False):
    if st.get("dry_mass_t", 0.0) > 0.0:
        return st["dry_mass_t"]
    mp, n, eps = st["propellant_mass_t"], st["engine_count"], st["nozzle_expansion_ratio"]
    ft = n * st["thrust_per_engine_kn"]
    p = st["propellant"]
    if p == "lh2_ntp":
        me = 3.2 + ft / 95.0
    elif p == "xenon_hall":
        me = 0.8 + 0.45 * ft
    else:
        me = max(ft / 1150.0, 0.08 * n)
    mr = min(4.5, 0.6 + 0.012 * mp) if st.get("reusable") else 0.0
    return max(0.6, mp * PROP[p][1] * (0.82 if vacuum_built else 1.0) + me + 0.004 * (eps - 8) + mr + 0.45)


def isp_vac(st):
    eps_norm = clamp(math.log(st["nozzle_expansion_ratio"] / 8.0) / math.log(15.0), 0.0, 1.0)
    return PROP[st["propellant"]][0] * (0.91 + 0.13 * eps_norm)


def atmosphere(h_asl, atm_disp):
    """-> rho, p_amb, a_sound"""
    if h_asl >= ATM_TOP:
        return 0.0, 0.0, max(180.0, math.sqrt(GAMMA_R * 190.0))
    h_eff = (1.04 if h_asl < 12000.0 else 0.90) * H_SCALE
    tau = clamp((ATM_TOP - h_asl) / 6000.0, 0.0, 1.0)
    f = math.exp(-h_asl / h_eff) * tau * atm_disp
    temp = max(190.0, TEMP0 - 0.0055 * min(h_asl, 12000.0))
    return RHO0 * f, P0 * f, max(180.0, math.sqrt(GAMMA_R * temp))


def wind(h_asl, live_ms, wind_disp):
    z = (h_asl - JET[0]) / JET[1]
    if live_ms != 0.0:
        sign = -1.0 if wind_disp < -0.15 else 1.0
        fade = clamp((ATM_TOP - h_asl) / 35000.0, 0.0, 1.0)
        return sign * live_ms * (0.32 + 0.68 * math.exp(-0.5 * z * z)) * fade * (1.0 + 0.10 * wind_disp)
    return wind_disp * JET[2] * math.exp(-0.5 * z * z)


def _vm_import(name, *args, **kwargs):
    if name != "math":
        raise ImportError("import %s is not allowed" % name)
    return math


def load_step(source, entry="step"):
    """Gate VM source the way the uploader does, then exec it sandboxed and return its entry fn.
    Gate: vmcheck grammar for `entry`, plus vm_lint for flight `step` programs. Sandbox: only the VM builtins
    and a math-only __import__ (a bare exec would hand the program CPython's real builtins).
    Raises ValueError when the program does not pass."""
    from spacerace.vmcheck import BUILTINS, check
    problems = list(check(source, entry))
    if entry == "step":
        from spacerace.vm_lint import lint
        problems += lint(source)
    if problems:
        raise ValueError("flight program does not lint: " + "; ".join(problems))
    ns = {"__builtins__": dict(BUILTINS, __import__=_vm_import)}
    exec(compile(source, "<flight_software>", "exec"), ns)
    return ns[entry]


def orbit(r, vr, vt):
    """-> apoapsis_alt, periapsis_alt, e (apo = inf when unbound)"""
    en = 0.5 * (vr * vr + vt * vt) - MU / r
    h = r * vt
    e = math.sqrt(max(0.0, 1.0 + 2.0 * en * h * h / (MU * MU)))
    if en >= 0.0:
        return float("inf"), (h * h / MU) / (1.0 + e) - R_E, e
    a = -MU / (2.0 * en)
    return a * (1.0 + e) - R_E, a * (1.0 - e) - R_E, e


def run_ascent(step, vehicle=None, pad=None, azimuth_deg=90.0, payload_t=0.0, seed=None,
               wind_shear_ms=0.0, target_alt_m=220000.0, t_max=1500.0, trace_every=10):
    vehicle = vehicle or STARTER_LIFTER
    pad = pad or WOOMERA
    if isinstance(step, str):
        step = load_step(step)
    if not (pad.get("min_azimuth_deg", -360) <= azimuth_deg <= pad.get("max_azimuth_deg", 360)):
        return {"success": False, "reason": "azimuth_outside_corridor", "trace": [], "final": {}}

    if seed is None:
        atm_disp, thrust_disp, wind_disp = 1.0, 1.0, 0.0
    else:
        rng = random.Random(seed)
        atm_disp, thrust_disp, wind_disp = rng.uniform(0.985, 1.015), rng.uniform(0.990, 1.010), rng.uniform(-1.0, 1.0)

    lat = math.radians(pad["lat_deg"])
    elev = max(0.0, pad.get("elevation_m", 0.0))
    v_rot = 465.1 * math.cos(lat) * math.sin(math.radians(azimuth_deg))

    stages = [dict(s, dry=dry_mass_floor(s), fuel=float(s.get("fuel_t", s["propellant_mass_t"])), isp_vac=isp_vac(s))
              for s in vehicle["stages"]]
    fair = vehicle.get("fairing")
    fairing_attached = bool(fair)
    fair_mass = fair.get("mass_t", 0.0) if fair else 0.0
    d_f = fair["diameter_m"] if fair else 0.0
    a_ref = math.pi * (max(1.0, d_f) / 2.0) ** 2 if fair else 16.0
    fin = clamp(fair["length_m"] / fair["diameter_m"], 1.5, 12.0) if fair else 2.8
    cd_base = clamp(0.34 / math.sqrt(fin), 0.14, 0.34)
    max_q = fair.get("max_q_pa", 52000.0) if fair else 52000.0
    target_alt = max(target_alt_m, ATM_TOP + 35000.0)
    min_safe_peri = ATM_TOP + 35000.0
    frame_t = vehicle.get("frame_mass_t")
    if frame_t is None and "dry_mass_t" in vehicle:  # raw server blueprint: derive the non-stage dry mass
        frame_t = vehicle["dry_mass_t"] - sum(s["dry_mass_t"] for s in vehicle["stages"]) - fair_mass
    fixed_t = max(0.0, frame_t or 0.0) + payload_t

    def mass_t():
        return fixed_t + fair_mass + sum(s["dry"] + s["fuel"] for s in stages[si:])

    si = 0
    r, th, vr, vt = R_E, 0.0, 0.0, v_rot
    t = 0.0
    mem = {}
    trace = []
    peak = {"q": 0.0, "g": 0.0, "mach": 0.0, "qaoa": 0.0, "heat": 0.0}
    lifted = False
    sep_log = []
    cmd = {}
    throttle = 0.0
    n_active = stages[0]["engine_count"]

    def env(r_, vr_, vt_):
        alt = r_ - R_E
        h_asl = max(0.0, alt) + elev
        rho, p_amb, a_s = atmosphere(h_asl, atm_disp)
        vw = wind(h_asl, wind_shear_ms, wind_disp)
        v_air_t = vt_ - v_rot * (r_ / R_E) - vw
        return alt, h_asl, rho, p_amb, a_s, vw, v_air_t, math.hypot(vr_, v_air_t)

    def thrust_n(st, p_amb):
        """F_max (N), Isp_eff (s)"""
        eps = st["nozzle_expansion_ratio"]
        loss = clamp((p_amb / 101325.0) * (0.045 + 0.0072 * eps), 0.0, 0.72)
        eta = max(0.20, 1.0 - loss)
        return st["engine_count"] * st["thrust_per_engine_kn"] * 1000.0 * eta * thrust_disp, st["isp_vac"] * eta

    def cd(mach):
        c = cd_base + 0.28 * math.exp(-((mach - 1.05) / 0.32) ** 2)
        if mach > 1.25:
            c += 0.13 / math.sqrt(max(0.3, mach * mach - 0.85))
        return c * (1.0 if fairing_attached else 2.75)

    def deriv(s, thr_frac, pitch):
        r_, th_, vr_, vt_, m_ = s
        alt, h_asl, rho, p_amb, a_s, vw, v_air_t, v_air = env(r_, vr_, vt_)
        st = stages[si] if si < len(stages) else None
        f = mdot = 0.0
        if st and thr_frac > 0.0:
            fmax, isp_e = thrust_n(st, p_amb)
            f = fmax * thr_frac
            mdot = f / (isp_e * G0)
        drag = 0.5 * rho * v_air * v_air * cd(v_air / a_s) * a_ref
        dr = dt_ = 0.0
        if v_air > 1e-9:
            dr, dt_ = -drag * vr_ / v_air, -drag * v_air_t / v_air
        mkg = m_ * 1000.0
        ar = (f * math.sin(pitch) + dr) / mkg - MU / (r_ * r_) + vt_ * vt_ / r_
        at = (f * math.cos(pitch) + dt_) / mkg - vr_ * vt_ / r_
        return (vr_, vt_ / r_ - v_rot / R_E, ar, at, -mdot / 1000.0)

    def telem():
        alt, h_asl, rho, p_amb, a_s, vw, v_air_t, v_air = env(r, vr, vt)
        st = stages[si] if si < len(stages) else None
        fmax, isp_e = thrust_n(st, p_amb) if st else (0.0, 0.0)
        mach = v_air / a_s
        q = 0.5 * rho * v_air * v_air
        fpa = math.atan2(vr, v_air_t) if v_air > 15.0 else math.pi / 2
        pitch = math.radians(cmd.get("pitch_deg", 90.0))
        aoa = min(math.pi, abs(pitch - fpa)) if v_air > 40.0 else 0.0
        heat = K_SG * math.sqrt(rho / 1.5) * v_air ** 3 if not fairing_attached else 0.0
        v_rel_t = vt - v_rot * (r / R_E)
        return {
            "phase": "ascent", "body_id": "earth", "t": t, "alt_m": alt, "r_m": r, "body_radius_m": R_E,
            "body_mu_m3_s2": MU, "body_g_ms2": G0, "gravity_ms2": G0, "local_g_ms2": MU / (r * r),
            "rot_vel_ms": v_rot, "escape_vel_ms": math.sqrt(2 * MU / r), "target_alt_m": target_alt_m,
            "downrange_m": th * R_E, "pad_error_m": abs(th * R_E), "v_radial_ms": vr, "v_tangential_ms": vt,
            "v_rel_tangential_ms": v_rel_t, "v_surface_ms": math.hypot(vr, v_rel_t), "v_air_ms": v_air,
            "wind_shear_ms": vw, "orbital_speed_ms": math.hypot(vr, vt), "speed_ms": math.hypot(vr, vt),
            "mach": mach, "dyn_pressure_pa": q,
            "max_q_limit_pa": max_q if (fairing_attached or not jett_in_atm) else 14000.0,
            "aoa_deg": math.degrees(aoa), "atm_pressure_pa": p_amb, "heat_flux_wm2": heat,
            "convective_heat_wm2": heat, "radiative_heat_wm2": 0.0, "ablator_remaining_t": 0.0,
            "g_load": g_load, "mass_t": mass_t(), "stage_idx": si, "stage_fuel_t": st["fuel"] if st else 0.0,
            "engine_count": st["engine_count"] if st else 0,
            "single_engine_thrust_kn": fmax / 1000.0 / st["engine_count"] if st else 0.0,
            "min_throttle": 0.32, "max_thrust_kn": fmax / 1000.0, "isp_eff_s": isp_e,
            "nozzle_eps": st["nozzle_expansion_ratio"] if st else 0.0, "fairing_attached": fairing_attached,
            "stage_count": len(stages), "active_throttle": throttle,
            # EDL / docking keys: not meaningful during ascent
            "max_touchdown_speed_ms": 0.0, "chutes_deployed": False, "chute_max_mass_t": 0.0,
            "terrain_slope_deg": 0.0, "boulder_hazard": 0.0, "anchor_required_above_ms": 0.0,
            "anchor_grapple_armed": False, "rel_x_m": 0.0, "rel_y_m": 0.0, "rel_vx_ms": 0.0, "rel_vy_ms": 0.0,
            "range_m": 0.0, "closing_speed_ms": 0.0, "cone_angle_deg": 0.0, "mean_motion_rad_s": 0.0,
            "max_rcs_accel_ms2": 0.0, "rcs_fuel_t": 0.0,
        }, q, aoa, heat

    g_load = 0.0
    jett_in_atm = False

    def done(ok, reason):
        apo, peri, e = orbit(r, vr, vt)
        return {"success": ok, "reason": reason, "trace": trace,
                "final": {"t": t, "alt_m": r - R_E, "apoapsis_m": apo, "periapsis_m": peri, "e": e,
                          "mass_t": mass_t(), "stage_idx": si, "v_rot_ms": v_rot, "downrange_m": th * R_E,
                          "peak_q_pa": peak["q"], "peak_g": peak["g"], "peak_mach": peak["mach"],
                          "peak_q_sin_aoa": peak["qaoa"], "peak_heat_wm2": peak["heat"], "separations": sep_log,
                          "s1_fuel_at_sep_t": sep_log[0]["fuel_t"] if sep_log else None,
                          "remaining_fuel_t": sum(s["fuel"] for s in stages[si:]),
                          "dispersion": {"atm": atm_disp, "thrust": thrust_disp, "wind": wind_disp}}}

    while t < t_max:
        tm, q, aoa, heat = telem()
        cmd = step(tm, mem) or {}
        # --- discrete events ---
        if cmd.get("fairing_jettison") and fairing_attached:
            fairing_attached = False
            jett_in_atm = (r - R_E) + elev < ATM_TOP
            fair_mass = 0.0
        if cmd.get("stage_sep") and si < len(stages) - 1:
            sep_log.append({"t": t, "stage_idx": si, "fuel_t": stages[si]["fuel"], "alt_m": r - R_E,
                            "v_r": vr, "v_t": vt, "downrange_m": th * R_E})
            si += 1
            n_active = stages[si]["engine_count"]
        st = stages[si]
        throttle = float(cmd.get("throttle", 0.0))
        thr = 0.0 if throttle < 0.01 else clamp(throttle, 0.32, 1.0)
        n_active = int(clamp(cmd.get("active_engines", st["engine_count"]), 1, st["engine_count"]))
        thr_frac = thr * n_active / st["engine_count"]
        pitch = math.radians(clamp(float(cmd.get("pitch_deg", 90.0)), -90.0, 90.0))
        if st["propellant"] in ("lh2_ntp", "xenon_hall") and thr_frac > 0 and env(r, vr, vt)[3] > 1000.0:
            return done(False, "rud_engine_atmospheric_block")
        # don't burn more than remains
        if thr_frac > 0.0:
            if st["fuel"] <= 0.0:
                thr_frac = 0.0
            else:
                fmax, isp_e = thrust_n(st, env(r, vr, vt)[3])
                need = fmax * thr_frac / (isp_e * G0) / 1000.0 * DT
                if need > st["fuel"]:
                    thr_frac *= st["fuel"] / need
        # --- RK4 ---
        m0 = mass_t()
        s0 = (r, th, vr, vt, m0)
        k1 = deriv(s0, thr_frac, pitch)
        k2 = deriv(tuple(a + 0.5 * DT * b for a, b in zip(s0, k1)), thr_frac, pitch)
        k3 = deriv(tuple(a + 0.5 * DT * b for a, b in zip(s0, k2)), thr_frac, pitch)
        k4 = deriv(tuple(a + DT * b for a, b in zip(s0, k3)), thr_frac, pitch)
        s1 = tuple(a + DT / 6.0 * (b + 2 * c + 2 * d + e) for a, b, c, d, e in zip(s0, k1, k2, k3, k4))
        r, th, vr, vt = s1[:4]
        st["fuel"] = max(0.0, st["fuel"] - (m0 - s1[4]))
        if st["fuel"] < 1e-6:
            st["fuel"] = 0.0
        t += DT
        if r - R_E > 1.0:
            lifted = True
        if r < R_E:
            if lifted:
                return done(False, "rud_ground_impact")
            r, vr, vt = R_E, 0.0, v_rot  # held on pad
            if t > 20.0:
                return done(False, "no_liftoff")
        # --- envelope checks on new state with commanded attitude ---
        alt, h_asl, rho, p_amb, a_s, vw, v_air_t, v_air = env(r, vr, vt)
        q = 0.5 * rho * v_air * v_air
        fpa = math.atan2(vr, v_air_t) if v_air > 15.0 else math.pi / 2
        aoa = min(math.pi, abs(pitch - fpa)) if v_air > 40.0 else 0.0
        heat = K_SG * math.sqrt(rho / 1.5) * v_air ** 3 if not fairing_attached else 0.0
        fmax, _ = thrust_n(st, p_amb)
        drag = 0.5 * rho * v_air * v_air * cd(v_air / a_s) * a_ref
        mkg = mass_t() * 1000.0
        fx = fmax * thr_frac * math.cos(pitch) - (drag * v_air_t / v_air if v_air > 1e-9 else 0.0)
        fy = fmax * thr_frac * math.sin(pitch) - (drag * vr / v_air if v_air > 1e-9 else 0.0)
        g_load = math.hypot(fx, fy) / mkg / G0
        peak["q"] = max(peak["q"], q)
        peak["g"] = max(peak["g"], g_load)
        peak["mach"] = max(peak["mach"], v_air / a_s)
        peak["qaoa"] = max(peak["qaoa"], q * math.sin(aoa))
        peak["heat"] = max(peak["heat"], heat)
        qlim = max_q if (fairing_attached or not jett_in_atm) else 14000.0
        if trace_every and int(t / DT) % trace_every == 0:
            apo, peri, e = orbit(r, vr, vt)
            trace.append({"t": t, "alt_m": alt, "vr": vr, "vt": vt, "q": q, "aoa_deg": math.degrees(aoa),
                          "pitch": math.degrees(pitch), "thr": thr_frac, "m": mass_t(), "si": si,
                          "fuel": st["fuel"], "g": g_load, "apo": apo, "peri": peri})
        if q > qlim:
            return done(False, "rud_max_q")
        if q > 5000.0 and q * math.sin(aoa) > 0.30 * qlim:
            return done(False, "rud_aero_bending_q_alpha")
        if heat > 280000.0:
            return done(False, "rud_unfaired_heating")
        if g_load > 13.0:
            return done(False, "rud_overload")
        apo, peri, e = orbit(r, vr, vt)
        if throttle < 0.01 and lifted:
            if peri >= min_safe_peri and e < 0.22 and apo < 4.0 * target_alt:
                return done(True, "orbit_achieved")
        if all(s["fuel"] <= 0.0 for s in stages[si:]) and not (peri >= min_safe_peri and e < 0.22):
            return done(False, "propellant_depleted_short_of_orbit")
    return done(False, "timeout")
