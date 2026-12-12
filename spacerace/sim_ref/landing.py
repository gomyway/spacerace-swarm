"""Reference booster_landing sim (physics.md §4.2 booster recovery drag, §4.3 limits)."""
import math
from spacerace.sim_ref import (G0, MU, R_E, K_SG, DT, MIN_THROTTLE, WOOMERA, STARTER, clamp, atmosphere,
                     engine, dry_mass, dispersions, rk4, load_controller)


def run_booster_landing(step, vehicle=None, pad=None, azimuth_deg=90.0, seed=None,
                        alt_m=62000.0, downrange_m=95000.0, v_r=380.0, v_t_rel=1550.0,
                        fuel_t=None, t_max=1200.0, **_ignored):
    """Standalone start per flight-vm §4.1. v_t_rel is added to v_rot (v_t = v_rot + 1550).
    fuel_t default = full S1 load (stand `fuel_fraction` omitted => 1.0)."""
    step = load_controller(step)
    veh = vehicle or STARTER
    s1 = veh["stages"][0]
    pad = pad or WOOMERA
    elev = pad.get("elevation_m", pad.get("elev", 0.0))
    v_rot = 465.1 * math.cos(math.radians(pad.get("lat_deg", 0.0))) * math.sin(math.radians(azimuth_deg))
    atm_disp, thrust_disp, _ = dispersions(seed)
    dry = dry_mass(s1)
    A = clamp(6.5 + 0.045 * s1["propellant_mass_t"], 7.0, 28.0)
    n = s1["engine_count"]
    cmd = {"throttle": 0.0, "pitch_deg": 90.0, "active_engines": n}
    if fuel_t is None:
        fuel_t = s1["propellant_mass_t"]

    def forces(y):
        r, th, vr, vt, mp = y
        h, rho, p, T, a = atmosphere(r - R_E, elev, atm_disp)
        vat = vt - v_rot * (r / R_E)  # zero synoptic wind
        vair = math.hypot(vr, vat)
        q = 0.5 * rho * vair * vair
        D = q * 1.15 * A
        thr = cmd["throttle"] if mp > 0 else 0.0
        F, mdot, fmax, isp = engine(s1, p, thr, cmd["active_engines"], thrust_disp)
        pr = math.radians(cmd["pitch_deg"])
        Fr, Ft = F * math.sin(pr), F * math.cos(pr)
        Dr, Dt = (-D * vr / vair, -D * vat / vair) if vair > 0 else (0.0, 0.0)
        m = (dry + max(mp, 0.0)) * 1000.0
        aux = dict(h=h, rho=rho, p=p, vat=vat, vair=vair, M=vair / a, q=q, m=m, fmax=fmax, isp=isp,
                   g=math.hypot(Fr + Dr, Ft + Dt) / m / G0,
                   qdot=K_SG * math.sqrt(rho / 2.0) * vair ** 3)
        d = [vr, vt / r - v_rot / R_E, (Fr + Dr) / m - MU / r ** 2 + vt * vt / r,
             (Ft + Dt) / m - vr * vt / r, -mdot / 1000.0]
        return d, aux

    def telem(y, aux, t):
        r, th, vr, vt, mp = y
        return {
            "phase": "booster_landing", "body_id": "earth", "t": t, "alt_m": r - R_E, "r_m": r,
            "body_radius_m": R_E, "body_mu_m3_s2": MU, "body_g_ms2": G0, "gravity_ms2": G0,
            "local_g_ms2": MU / r ** 2, "rot_vel_ms": v_rot, "escape_vel_ms": math.sqrt(2 * MU / r),
            "target_alt_m": 0.0, "downrange_m": th * R_E, "pad_error_m": abs(th * R_E),
            "v_radial_ms": vr, "v_tangential_ms": vt, "v_rel_tangential_ms": aux["vat"],
            "v_surface_ms": math.hypot(vr, aux["vat"]), "v_air_ms": aux["vair"], "wind_shear_ms": 0.0,
            "orbital_speed_ms": math.hypot(vr, vt), "speed_ms": math.hypot(vr, aux["vat"]),
            "mach": aux["M"], "dyn_pressure_pa": aux["q"], "max_q_limit_pa": 72000.0, "aoa_deg": 0.0,
            "atm_pressure_pa": aux["p"], "heat_flux_wm2": aux["qdot"], "g_load": aux["g"],
            "mass_t": aux["m"] / 1000.0, "stage_idx": 0, "stage_fuel_t": mp, "engine_count": n,
            "single_engine_thrust_kn": aux["fmax"] / n, "min_throttle": MIN_THROTTLE,
            "max_thrust_kn": aux["fmax"], "isp_eff_s": aux["isp"],
            "nozzle_eps": s1.get("nozzle_expansion_ratio", 8.0), "fairing_attached": False,
            "max_touchdown_speed_ms": 3.5,
        }

    y = [R_E + alt_m, downrange_m / R_E, v_r, v_rot + v_t_rel, fuel_t]
    mem, trace, t, peak_q, peak_g = {}, [], 0.0, 0.0, 0.0

    def done(ok, reason, vs=None, dr=None):
        dr = y[1] * R_E if dr is None else dr
        return {"success": ok, "reason": reason, "trace": trace, "final": {
            "t": t, "alt_m": y[0] - R_E, "touchdown_speed_ms": vs, "downrange_m": dr,
            "pad_error_m": abs(dr), "fuel_t": y[4], "max_q_pa": peak_q, "max_g": peak_g}}

    if s1.get("reusable") is False:
        return done(False, "stage_not_reusable")
    _, aux = forces(y)
    while t < t_max:
        try:
            c = step(telem(y, aux, t), mem) or {}
        except Exception as ex:
            return done(False, "script_error: %r" % ex)
        thr = float(c.get("throttle", 0.0))
        cmd["throttle"] = 0.0 if thr <= 0 else clamp(thr, MIN_THROTTLE, 1.0)
        cmd["pitch_deg"] = clamp(float(c.get("pitch_deg", 90.0)), -180.0, 180.0)
        cmd["active_engines"] = int(c.get("active_engines", n))
        prev = list(y)
        y = rk4(lambda s: forces(s)[0], y)
        y[4] = max(0.0, y[4])
        t += DT
        _, aux = forces(y)
        peak_q, peak_g = max(peak_q, aux["q"]), max(peak_g, aux["g"])
        trace.append({"t": t, "alt_m": y[0] - R_E, "v_r": y[2], "v_t_rel": aux["vat"], "q": aux["q"],
                      "g": aux["g"], "fuel_t": y[4], "throttle": cmd["throttle"], "pitch": cmd["pitch_deg"],
                      "downrange_m": y[1] * R_E})
        if aux["q"] > 72000.0:
            return done(False, "rud_max_q")
        if aux["g"] > 14.5:
            return done(False, "rud_load")
        if y[0] <= R_E:
            a0, a1 = prev[0] - R_E, y[0] - R_E
            f = a0 / (a0 - a1) if a0 != a1 else 1.0
            z = [p + f * (b - p) for p, b in zip(prev, y)]
            vs = math.hypot(z[2], z[3] - v_rot)
            dr = z[1] * R_E
            if vs > 3.5:
                return done(False, "hard_touchdown", vs, dr)
            if abs(dr) <= 1500.0:
                return done(True, "landed_rtls", vs, dr)
            if 20000.0 <= dr <= 680000.0:
                return done(True, "landed_asds", vs, dr)
            return done(False, "missed_landing_zone", vs, dr)
    return done(False, "timeout")
