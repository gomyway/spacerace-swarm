"""Reference atmospheric_reentry sim (physics.md §4.3 heating / ablation / lift).

capsule = {"mass_t": total incl. ablator, "heatshield": HeatshieldSpec, "stage"?: StageSpec (retro)}
          or flat {"mass_t", "diameter_m", "ablator_mass_t", "lift_to_drag", "has_chutes"}
Assumptions (spec silent): entry interface = atm_top (110 km); entry speed inertial, v_rot = 0 default;
retro thrust is anti-parallel to air-relative velocity; parachutes auto-deploy below 6 km & 150 m/s
with CdA reefed so chute drag <= 4 g, full CdA 3500 m^2 (=> 14 t lands at ~8 m/s at sea level).
"""
import math
from spacerace.sim_ref import (G0, MU, R_E, ATM_TOP, K_SG, DT, MIN_THROTTLE, clamp, atmosphere, wind, engine,
                     dispersions, rk4, load_controller)

V_CIRC = 7772.5
CHUTE_CDA, CHUTE_MAX_T = 3500.0, 14.0


def heating(rho, vair, d_shield):
    rn = max(0.5, 0.45 * d_shield)
    qc = K_SG * math.sqrt(rho / rn) * vair ** 3
    qr = 0.0
    if vair > 9500.0:
        qr = 1.6e4 * (rho / 0.002) ** 1.2 * ((vair - 8500.0) / 1800.0) ** 5 * min(4.0, rn)
    return qc, qr


def run_reentry(step, capsule, entry_speed_ms=None, entry_fpa_deg=-3.5, seed=None,
                v_rot=0.0, wind_shear_ms=0.0, elev_m=0.0, t_max=3000.0, entry_alt_m=ATM_TOP):
    step = load_controller(step)
    hs = capsule.get("heatshield") or capsule
    stage = capsule.get("stage")
    D = hs.get("diameter_m", 0.0)
    A = math.pi * (D / 2.0) ** 2
    ld = hs.get("lift_to_drag", 0.0)
    chutes = hs.get("has_chutes", False)
    m_other = capsule["mass_t"] - hs.get("ablator_mass_t", 0.0) - (stage["propellant_mass_t"] if stage else 0.0)
    atm_disp, thrust_disp, wind_disp = dispersions(seed)
    v0 = entry_speed_ms if entry_speed_ms is not None else 1.03 * V_CIRC
    fpa0 = math.radians(entry_fpa_deg)
    cmd = {"aoa": 0.0, "bank": 0.0, "throttle": 0.0, "ae": stage["engine_count"] if stage else 1}
    st = {"chute": False}

    def forces(y):
        r, th, vr, vt, mp, abl = y
        h, rho, p, T, a = atmosphere(r - R_E, elev_m, atm_disp)
        vw = wind(h, wind_shear_ms, wind_disp)
        vat = vt - v_rot * (r / R_E) - vw
        vair = math.hypot(vr, vat)
        q = 0.5 * rho * vair * vair
        cd = 1.35 + 0.95 * abs(cmd["aoa"]) / 30.0
        Dg = q * cd * A
        L = Dg * ld * (cmd["aoa"] / 30.0) * math.cos(math.radians(cmd["bank"]))
        m = (m_other + max(mp, 0.0) + max(abl, 0.0)) * 1000.0
        Dc = 0.0
        if st["chute"]:
            Dc = min(q * CHUTE_CDA, 4.0 * m * G0)
        F, mdot, fmax, isp = (0.0, 0.0, 0.0, 0.0)
        if stage:
            F, mdot, fmax, isp = engine(stage, p, cmd["throttle"] if mp > 0 else 0.0, cmd["ae"], thrust_disp)
        ur, ut = (vr / vair, vat / vair) if vair > 0 else (0.0, 0.0)
        drag = Dg + Dc + F  # retro thrust anti-parallel to air velocity
        ar = -drag * ur + L * ut
        at = -drag * ut - L * ur
        qc, qr = heating(rho, vair, D)
        qd = qc + qr
        dabl = ((qd - 140000.0) * A / 1.8e7) / 1000.0 if (qd > 140000.0 and abl > 0) else 0.0
        aux = dict(h=h, rho=rho, p=p, vw=vw, vat=vat, vair=vair, M=vair / a, q=q, m=m, qc=qc, qr=qr,
                   qd=qd, g=math.hypot(ar, at) / m / G0, fmax=fmax, isp=isp)
        d = [vr, vt / r - v_rot / R_E, ar / m - MU / r ** 2 + vt * vt / r, at / m - vr * vt / r,
             -mdot / 1000.0, -dabl]
        return d, aux

    def telem(y, aux, t):
        r, th, vr, vt, mp, abl = y
        n = stage["engine_count"] if stage else 0
        return {
            "phase": "atmospheric_reentry", "body_id": "earth", "t": t, "alt_m": r - R_E, "r_m": r,
            "body_radius_m": R_E, "body_mu_m3_s2": MU, "body_g_ms2": G0, "gravity_ms2": G0,
            "local_g_ms2": MU / r ** 2, "rot_vel_ms": v_rot, "escape_vel_ms": math.sqrt(2 * MU / r),
            "target_alt_m": 0.0, "downrange_m": th * R_E, "pad_error_m": abs(th * R_E),
            "v_radial_ms": vr, "v_tangential_ms": vt, "v_rel_tangential_ms": vt - v_rot * r / R_E,
            "v_surface_ms": math.hypot(vr, vt - v_rot * r / R_E), "v_air_ms": aux["vair"],
            "wind_shear_ms": aux["vw"], "orbital_speed_ms": math.hypot(vr, vt),
            "speed_ms": math.hypot(vr, vt - v_rot * r / R_E), "mach": aux["M"],
            "dyn_pressure_pa": aux["q"], "aoa_deg": cmd["aoa"], "atm_pressure_pa": aux["p"],
            "heat_flux_wm2": aux["qd"], "convective_heat_wm2": aux["qc"], "radiative_heat_wm2": aux["qr"],
            "ablator_remaining_t": max(0.0, abl), "g_load": aux["g"], "mass_t": aux["m"] / 1000.0,
            "stage_idx": 0, "stage_fuel_t": mp, "engine_count": n,
            "single_engine_thrust_kn": aux["fmax"] / n if n else 0.0, "min_throttle": MIN_THROTTLE,
            "max_thrust_kn": aux["fmax"], "isp_eff_s": aux["isp"],
            "nozzle_eps": stage.get("nozzle_expansion_ratio", 8.0) if stage else 0.0,
            "fairing_attached": False, "max_touchdown_speed_ms": 8.0, "chutes_deployed": st["chute"],
            "chute_max_mass_t": CHUTE_MAX_T if chutes else 0.0,
        }

    y = [R_E + entry_alt_m, 0.0, v0 * math.sin(fpa0), v0 * math.cos(fpa0),
         stage["propellant_mass_t"] if stage else 0.0, hs.get("ablator_mass_t", 0.0)]
    mem, trace, t = {}, [], 0.0
    peak = {"q": 0.0, "g": 0.0, "qd": 0.0}

    def done(ok, reason, vs=None):
        return {"success": ok, "reason": reason, "trace": trace, "final": {
            "t": t, "alt_m": y[0] - R_E, "touchdown_speed_ms": vs, "downrange_m": y[1] * R_E,
            "ablator_remaining_t": max(0.0, y[5]), "fuel_t": y[4], "mass_t": m_other + y[4] + max(0.0, y[5]),
            "max_q_pa": peak["q"], "max_g": peak["g"], "max_heat_flux_wm2": peak["qd"],
            "chutes_deployed": st["chute"]}}

    _, aux = forces(y)
    while t < t_max:
        try:
            c = step(telem(y, aux, t), mem) or {}
        except Exception as ex:
            return done(False, "script_error: %r" % ex)
        cmd["aoa"] = clamp(float(c.get("aoa_cmd_deg", 0.0)), -30.0, 30.0)
        cmd["bank"] = clamp(float(c.get("bank_deg", 0.0)), -180.0, 180.0)
        thr = float(c.get("throttle", 0.0))
        cmd["throttle"] = 0.0 if thr <= 0 or not stage else clamp(thr, MIN_THROTTLE, 1.0)
        if stage:
            cmd["ae"] = int(c.get("active_engines", stage["engine_count"]))
        prev = list(y)
        y = rk4(lambda s: forces(s)[0], y)
        y[4] = max(0.0, y[4])
        t += DT
        if chutes and not st["chute"] and y[0] - R_E < 6000.0 and aux["vair"] < 150.0:
            st["chute"] = True
        _, aux = forces(y)
        for k, v in (("q", aux["q"]), ("g", aux["g"]), ("qd", aux["qd"])):
            peak[k] = max(peak[k], v)
        trace.append({"t": t, "alt_m": y[0] - R_E, "v_r": y[2], "v_air": aux["vair"], "q": aux["q"],
                      "g": aux["g"], "heat": aux["qd"], "ablator_t": y[5], "aoa": cmd["aoa"],
                      "bank": cmd["bank"], "chute": st["chute"]})
        if aux["g"] > 14.5:
            return done(False, "rud_load")
        if y[5] <= 0 and aux["qd"] > 220000.0:
            return done(False, "burn_through")
        if y[0] - R_E > ATM_TOP + 50000.0 and y[2] > 0:
            return done(False, "skip_out")
        if y[0] <= R_E:
            a0, a1 = prev[0] - R_E, y[0] - R_E
            f = a0 / (a0 - a1) if a0 != a1 else 1.0
            z = [p + f * (b - p) for p, b in zip(prev, y)]
            vs = math.hypot(z[2], z[3] - v_rot)
            if vs <= 8.0:
                return done(True, "landed", vs)
            return done(False, "hard_touchdown", vs)
    return done(False, "timeout")
