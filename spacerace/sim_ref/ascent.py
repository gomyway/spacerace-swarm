"""Reference ascent sim (physics.md §4.1-4.3, flight-vm.md §2)."""
import math
from spacerace.sim_ref import (G0, MU, R_E, ATM_TOP, K_SG, DT, MIN_THROTTLE, VAC_ONLY, WOOMERA, STARTER,
                     clamp, atmosphere, wind, ascent_cd, engine, dry_mass, vis_viva, dispersions,
                     rk4, load_controller, frame_mass)


def run_ascent(step, vehicle=None, pad=None, azimuth_deg=90.0, payload_t=0.0, seed=None,
               target_alt_m=220000.0, wind_shear_ms=0.0, t_max=2400.0):
    step = load_controller(step)
    veh = vehicle or STARTER
    pad = pad or WOOMERA
    stages = veh["stages"]
    fairing = veh.get("fairing")
    lat = math.radians(pad.get("lat_deg", pad.get("lat", 0.0)))
    elev = pad.get("elevation_m", pad.get("elev", 0.0))
    v_rot = 465.1 * math.cos(lat) * math.sin(math.radians(azimuth_deg))
    atm_disp, thrust_disp, wind_disp = dispersions(seed)

    dry = [dry_mass(s) for s in stages]
    m_frame = frame_mass(veh)
    fuel = [s.get("fuel_t", s["propellant_mass_t"]) for s in stages]  # partial load; tank (dry) sized by capacity
    k = 0
    fair_attached = bool(fairing)
    fair_mass = fairing.get("mass_t", 0.0) if fairing else 0.0
    max_q_lim = fairing.get("max_q_pa", 52000.0) if fairing else 52000.0
    tgt = max(target_alt_m, ATM_TOP + 35000.0)
    min_peri = ATM_TOP + 35000.0
    # frac: share of the step's full burn that the tank can still feed (1.0 unless it runs dry mid-step)
    cmd = {"throttle": 0.0, "pitch_deg": 90.0, "active_engines": stages[0]["engine_count"], "frac": 1.0}

    def struct_t():  # everything except current stage propellant
        return (sum(dry[k:]) + sum(fuel[k + 1:]) + payload_t + m_frame + (fair_mass if fair_attached else 0.0))

    def forces(y):
        r, th, vr, vt, mp = y
        h, rho, p, T, a = atmosphere(r - R_E, elev, atm_disp)
        vw = wind(h, wind_shear_ms, wind_disp)
        vat = vt - v_rot * (r / R_E) - vw
        vair = math.hypot(vr, vat)
        M = vair / a
        cd, A = ascent_cd(M, fairing, fair_attached)
        q = 0.5 * rho * vair * vair
        D = q * cd * A
        F, mdot, fmax, isp = engine(stages[k], p, cmd["throttle"], cmd["active_engines"], thrust_disp)
        F, mdot = F * cmd["frac"], mdot * cmd["frac"]
        pr = math.radians(cmd["pitch_deg"])
        Fr, Ft = F * math.sin(pr), F * math.cos(pr)
        Dr, Dt = (-D * vr / vair, -D * vat / vair) if vair > 0 else (0.0, 0.0)
        m = (struct_t() + max(mp, 0.0)) * 1000.0
        fpa = math.atan2(vr, vat) if vair > 15.0 else math.pi / 2
        aoa = min(math.pi, abs(pr - fpa)) if vair > 40.0 else 0.0
        aux = dict(h=h, rho=rho, p=p, vw=vw, vat=vat, vair=vair, M=M, q=q, aoa=aoa, m=m,
                   g=math.hypot(Fr + Dr, Ft + Dt) / m / G0, fmax=fmax, isp=isp,
                   qdot=(0.0 if fair_attached else K_SG * math.sqrt(rho / 1.5) * vair ** 3))
        d = [vr, vt / r - v_rot / R_E, (Fr + Dr) / m - MU / r ** 2 + vt * vt / r,
             (Ft + Dt) / m - vr * vt / r, -mdot / 1000.0]
        return d, aux

    def telem(y, aux, t):
        r, th, vr, vt, mp = y
        s = stages[k]
        return {
            "phase": "ascent", "body_id": "earth", "t": t, "alt_m": r - R_E, "r_m": r,
            "body_radius_m": R_E, "body_mu_m3_s2": MU, "body_g_ms2": G0, "gravity_ms2": G0,
            "local_g_ms2": MU / r ** 2, "rot_vel_ms": v_rot, "escape_vel_ms": math.sqrt(2 * MU / r),
            "target_alt_m": target_alt_m, "downrange_m": th * R_E, "pad_error_m": abs(th * R_E),
            "v_radial_ms": vr, "v_tangential_ms": vt, "v_rel_tangential_ms": vt - v_rot * r / R_E,
            "v_surface_ms": math.hypot(vr, vt - v_rot * r / R_E), "v_air_ms": aux["vair"],
            "wind_shear_ms": aux["vw"], "orbital_speed_ms": math.hypot(vr, vt),
            "speed_ms": math.hypot(vr, vt), "mach": aux["M"], "dyn_pressure_pa": aux["q"],
            "max_q_limit_pa": max_q_lim, "aoa_deg": math.degrees(aux["aoa"]),
            "atm_pressure_pa": aux["p"], "heat_flux_wm2": aux["qdot"], "g_load": aux["g"],
            "mass_t": aux["m"] / 1000.0, "stage_idx": k, "stage_fuel_t": mp,
            "engine_count": s["engine_count"],
            "single_engine_thrust_kn": aux["fmax"] / s["engine_count"],
            "min_throttle": MIN_THROTTLE, "max_thrust_kn": aux["fmax"], "isp_eff_s": aux["isp"],
            "nozzle_eps": s.get("nozzle_expansion_ratio", 8.0), "fairing_attached": fair_attached,
            "stage_count": len(stages),
        }

    y = [R_E, 0.0, 0.0, v_rot, fuel[0]]
    mem, trace, t, lifted, peak_q = {}, [], 0.0, False, 0.0
    sep_state = None

    def done(ok, reason):
        apo, peri, e, _ = vis_viva(y[0], y[2], y[3])
        fuel[k] = max(0.0, y[4])
        return {"success": ok, "reason": reason, "trace": trace, "final": {
            "t": t, "alt_m": y[0] - R_E, "apoapsis_m": apo, "periapsis_m": peri, "e": e,
            "v_radial_ms": y[2], "v_tangential_ms": y[3], "downrange_m": y[1] * R_E,
            "mass_t": struct_t() + fuel[k], "stage_idx": k, "stage_fuel_t": list(fuel),
            "max_q_pa": peak_q, "fairing_attached": fair_attached, "booster_sep_state": sep_state}}

    _, aux = forces(y)
    while t < t_max:
        tm = telem(y, aux, t)
        try:
            c = step(tm, mem) or {}
        except Exception as ex:  # runtime error in flight software
            return done(False, "script_error: %r" % ex)
        thr = float(c.get("throttle", 0.0))
        cmd["throttle"] = 0.0 if thr <= 0 else clamp(thr, MIN_THROTTLE, 1.0)
        cmd["pitch_deg"] = clamp(float(c.get("pitch_deg", 90.0)), -90.0, 90.0)
        if c.get("stage_sep") and k < len(stages) - 1:
            fuel[k] = max(0.0, y[4])
            sep_state = {"t": t, "r": y[0], "theta": y[1], "v_r": y[2], "v_t": y[3],
                         "v_rot": v_rot, "fuel_t": fuel[k], "elev": elev}
            k += 1
            y[4] = fuel[k]
        if c.get("fairing_jettison") and fair_attached:
            fair_attached = False
            if aux["h"] < ATM_TOP:
                max_q_lim = 14000.0
        cmd["active_engines"] = int(c.get("active_engines", stages[k]["engine_count"]))
        if cmd["throttle"] > 0 and y[4] > 0 and stages[k]["propellant"] in VAC_ONLY and aux["p"] > 1000.0:
            return done(False, "rud_engine_atmospheric_block")

        # Depletion inside a step: scale the whole step's thrust so it burns exactly what is left (the real
        # stand run separated S1 at T+179.0 with 0.0 t). Gating thrust per RK4 substep on mp > 0 instead
        # left ~0.14 t of dregs and a 0.5 s late separation (docs/calibration.md).
        cmd["frac"] = 1.0
        if cmd["throttle"] > 0:
            mdot0 = engine(stages[k], aux["p"], cmd["throttle"], cmd["active_engines"], thrust_disp)[1]
            need = mdot0 / 1000.0 * DT
            cmd["frac"] = 0.0 if y[4] <= 0 else min(1.0, y[4] / need)
        y = rk4(lambda s: forces(s)[0], y)
        y[4] = 0.0 if y[4] < 1e-6 else y[4]
        t += DT
        if y[0] - R_E > 0.5:
            lifted = True
        if y[0] < R_E:
            if lifted:
                return done(False, "impact")
            y[0], y[1], y[2], y[3] = R_E, 0.0, max(0.0, y[2]), v_rot
        _, aux = forces(y)
        peak_q = max(peak_q, aux["q"])
        apo, peri, e, _ = vis_viva(y[0], y[2], y[3])
        trace.append({"t": t, "alt_m": y[0] - R_E, "v_r": y[2], "v_t": y[3], "q": aux["q"],
                      "mach": aux["M"], "g": aux["g"], "mass_t": aux["m"] / 1000.0, "stage": k,
                      "throttle": cmd["throttle"], "pitch": cmd["pitch_deg"], "apo": apo, "peri": peri})
        if aux["q"] > max_q_lim:
            return done(False, "rud_max_q")
        if aux["q"] > 5000.0 and aux["q"] * math.sin(aux["aoa"]) > 0.30 * max_q_lim:
            return done(False, "rud_aero_aoa")
        if aux["qdot"] > 280000.0:
            return done(False, "rud_unfaired_heating")
        if aux["g"] > 13.0:
            return done(False, "rud_axial_load")
        if cmd["throttle"] < 0.01 and peri >= min_peri and e < 0.22 and apo < 4 * tgt:
            return done(True, "orbit_insertion")
    return done(False, "timeout")
