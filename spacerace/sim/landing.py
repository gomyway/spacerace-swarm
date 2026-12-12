"""booster_landing local twin: 0.5 s polar 2D RK4 per docs/physics.md §4 (Earth only).

run_booster_landing(step, vehicle=None, seed=None, **init) -> {"success", "reason", "trace", "final"}
init (standalone stand defaults, docs/flight-vm.md §4.1): alt_m=62000, downrange_m=95000,
v_r=380, v_t_rel=1550 (v_t = v_rot + v_t_rel), fuel_t=None (-> fuel_fraction * capacity), fuel_fraction=1.0,
lat_deg/elevation_m (Woomera), t_max=1200, mem={} (pre-seeded controller mem/knobs).
"""
import math
import random

G0, MU, R = 9.80665, 3.986004418e14, 6371000.0
RHO0, HSCALE, ATM_TOP, T0, K_SG = 1.225, 8400.0, 110000.0, 288.0, 1.7415e-4
DT = 0.5
Q_LIMIT, G_LIMIT, V_TD = 72000.0, 14.5, 3.5
WOOMERA = {"lat_deg": -30.955, "elevation_m": 167.0}

def dry_floor(prop_t, thrust_kn, n_eng, eps, reusable=True, tank_frac=0.048):
    """physics.md dry-mass floor (used only for hypothetical variants)."""
    m_eng = max(thrust_kn / 1150.0, 0.08 * n_eng)
    m_reu = min(4.5, 0.6 + 0.012 * prop_t) if reusable else 0.0
    return max(0.6, prop_t * tank_frac + m_eng + 0.004 * (eps - 8) + m_reu + 0.45)


def stage1_from_blueprint(path=None):
    """Stage 1 of bp_starter_lifter_mk1 (docs/starter_lifter.json): methalox base Isp 378 s."""
    import json, os
    path = path or os.path.join(os.path.dirname(__file__), "..", "..", "fixtures", "starter_lifter.json")
    st = json.load(open(path))["stages"][0]
    return {"prop_capacity_t": st["propellant_mass_t"], "engine_count": st["engine_count"],
            "thrust_per_engine_kn": st["thrust_per_engine_kn"], "isp_base_s": 378.0,
            "eps": st["nozzle_expansion_ratio"], "reusable": st["reusable"], "dry_t": st["dry_mass_t"]}


DEFAULT_S1 = stage1_from_blueprint()


def load_step(path, entry="step"):
    """Exec a VM-legal controller file with the VM builtins (clamp, hypot, ...) and return its entry fn."""
    from spacerace.vmcheck import BUILTINS
    ns = dict(BUILTINS)
    exec(compile(open(path).read(), path, "exec"), ns)
    return ns[entry]


def _atm(alt, elev, atm_disp):
    h = max(0.0, alt) + max(0.0, elev)
    if h >= ATM_TOP:
        return 0.0, 0.0, 300.0
    heff = 1.04 * HSCALE if h < 12000.0 else 0.90 * HSCALE
    f = math.exp(-h / heff) * min(1.0, max(0.0, (ATM_TOP - h) / 6000.0)) * atm_disp
    temp = max(190.0, T0 - 0.0055 * min(h, 12000.0))
    return RHO0 * f, 101325.0 * f, max(180.0, math.sqrt(401.8 * temp))


def run_booster_landing(step, vehicle=None, seed=None, **init):
    v = dict(DEFAULT_S1, **(vehicle or {}))
    if not v.get("reusable", False):
        return {"success": False, "reason": "stage1_not_reusable", "trace": [], "final": {}}
    rng = random.Random(seed)
    atm_disp = rng.uniform(0.985, 1.015) if seed is not None else 1.0
    thrust_disp = rng.uniform(0.990, 1.010) if seed is not None else 1.0
    lat = init.get("lat_deg", WOOMERA["lat_deg"])
    elev = init.get("elevation_m", WOOMERA["elevation_m"])
    v_rot = 465.1 * math.cos(math.radians(lat))
    n_eng, cap, dry = v["engine_count"], v["prop_capacity_t"], v["dry_t"]
    fuel = init.get("fuel_t")
    if fuel is None:
        fuel = cap * init.get("fuel_fraction", 1.0)
    if fuel <= 0.1:
        return {"success": False, "reason": "no_fuel_at_sep", "trace": [], "final": {}}
    eps_norm = min(1.0, max(0.0, math.log(v["eps"] / 8.0) / math.log(15.0)))
    isp_vac = v["isp_base_s"] * (0.91 + 0.13 * eps_norm)
    f_vac = n_eng * v["thrust_per_engine_kn"] * 1000.0
    a_ref = min(28.0, max(7.0, 6.5 + 0.045 * cap))
    cda = 1.15 * a_ref

    def env(s, thr, eng, pitch):
        r, th, vr, vt, m = s
        alt = r - R
        rho, p, a_snd = _atm(alt, elev, atm_disp)
        vat = vt - v_rot * (r / R)
        vair = math.hypot(vr, vat)
        q = 0.5 * rho * vair * vair
        eta = max(0.20, 1.0 - min(0.72, max(0.0, (p / 101325.0) * (0.045 + 0.0072 * v["eps"]))))
        fmax = f_vac * eta
        f = fmax * thrust_disp * min(1.0, max(0.32, thr)) * (eng / n_eng) if thr > 0 and m > dry else 0.0
        d = q * cda
        fr, ft = f * math.sin(pitch), f * math.cos(pitch)
        dr, dt_ = (-d * vr / vair, -d * vat / vair) if vair > 1e-9 else (0.0, 0.0)
        return {"alt": alt, "rho": rho, "p": p, "a": a_snd, "vat": vat, "vair": vair, "q": q, "eta": eta,
                "fmax": fmax, "f": f, "fr": fr + dr, "ft": ft + dt_, "isp": isp_vac * eta,
                "load": math.hypot(fr + dr, ft + dt_) / (m * G0)}

    def deriv(s, thr, eng, pitch):
        r, th, vr, vt, m = s
        e = env(s, thr, eng, pitch)
        return [vr, vt / r - v_rot / R, e["fr"] / m - MU / (r * r) + vt * vt / r,
                e["ft"] / m - vr * vt / r, -e["f"] / (e["isp"] * G0)]

    m0 = (dry + fuel) * 1000.0
    s = [R + init.get("alt_m", 62000.0), init.get("downrange_m", 95000.0) / R,
         init.get("v_r", 380.0), v_rot + init.get("v_t_rel", 1550.0), m0]
    dry *= 1000.0
    mem, trace, t = dict(init.get("mem", {})), [], 0.0
    thr, eng, pitch = 0.0, n_eng, math.pi / 2
    reason, success = "timeout", False
    while t < init.get("t_max", 1200.0):
        e = env(s, thr, eng, pitch)
        r = s[0]
        telem = {
            "phase": "booster_landing", "body_id": "earth", "t": t, "alt_m": e["alt"], "r_m": r,
            "body_radius_m": R, "body_mu_m3_s2": MU, "body_g_ms2": G0, "gravity_ms2": G0,
            "local_g_ms2": MU / (r * r), "rot_vel_ms": v_rot, "escape_vel_ms": math.sqrt(2 * MU / r),
            "target_alt_m": 0.0, "downrange_m": s[1] * R, "pad_error_m": abs(s[1] * R),
            "v_radial_ms": s[2], "v_tangential_ms": s[3], "v_rel_tangential_ms": e["vat"],
            "v_surface_ms": e["vair"], "v_air_ms": e["vair"], "wind_shear_ms": 0.0,
            "orbital_speed_ms": math.hypot(s[2], s[3]), "speed_ms": e["vair"],
            "mach": e["vair"] / e["a"], "dyn_pressure_pa": e["q"], "max_q_limit_pa": Q_LIMIT,
            "aoa_deg": 0.0, "atm_pressure_pa": e["p"],
            "heat_flux_wm2": K_SG * math.sqrt(e["rho"] / 2.0) * e["vair"] ** 3,
            "g_load": e["load"], "mass_t": s[4] / 1000.0, "stage_idx": 0,
            "stage_fuel_t": (s[4] - dry) / 1000.0, "engine_count": n_eng,
            "single_engine_thrust_kn": e["fmax"] / n_eng / 1000.0, "min_throttle": 0.32,
            "max_thrust_kn": e["fmax"] / 1000.0, "isp_eff_s": e["isp"], "nozzle_eps": v["eps"],
            "fairing_attached": False, "max_touchdown_speed_ms": V_TD,
        }
        try:
            cmd = step(telem, mem) or {}
        except Exception as ex:  # VmError / runtime error in flight software = failed flight, not a crash
            reason = "script_error: %s" % ex
            break
        thr = float(cmd.get("throttle", 0.0))
        thr = 0.0 if thr <= 0.0 else min(1.0, max(0.32, thr))
        eng = int(min(n_eng, max(1, cmd.get("active_engines", n_eng))))
        pitch = math.radians(min(180.0, max(-180.0, float(cmd.get("pitch_deg", 90.0)))))
        k1 = deriv(s, thr, eng, pitch)
        k2 = deriv([a + 0.5 * DT * b for a, b in zip(s, k1)], thr, eng, pitch)
        k3 = deriv([a + 0.5 * DT * b for a, b in zip(s, k2)], thr, eng, pitch)
        k4 = deriv([a + DT * b for a, b in zip(s, k3)], thr, eng, pitch)
        s_prev = s
        s = [a + DT / 6 * (b + 2 * c + 2 * d + f) for a, b, c, d, f in zip(s, k1, k2, k3, k4)]
        s[4] = max(s[4], dry)
        t += DT
        e = env(s, thr, eng, pitch)
        trace.append({"t": t, "alt": e["alt"], "dr": s[1] * R, "vr": s[2], "vx": e["vat"], "q": e["q"],
                      "g": e["load"], "fuel": (s[4] - dry) / 1000.0, "thr": thr, "eng": eng,
                      "pitch": math.degrees(pitch), "mode": mem.get("mode")})
        if e["q"] > Q_LIMIT:
            reason = "rud_max_q"
            break
        if e["load"] > G_LIMIT:
            reason = "rud_g_load"
            break
        if e["alt"] <= 0.0:
            # interpolate the state to the alt = 0 crossing (end-of-step state is already below ground)
            a0 = s_prev[0] - R
            f = a0 / (a0 - e["alt"]) if a0 > e["alt"] else 1.0
            s = [x + f * (y - x) for x, y in zip(s_prev, s)]
            e = env(s, thr, eng, pitch)
            trace[-1].update({"alt": e["alt"], "dr": s[1] * R, "vr": s[2], "vx": e["vat"]})
            dr = s[1] * R
            if e["vair"] > V_TD:
                reason = "rud_hard_touchdown"
            elif abs(dr) <= 1500.0:
                success, reason = True, "landed_rtls"
            elif 20000.0 <= dr <= 680000.0:
                success, reason = True, "landed_asds"
            else:
                reason = "landed_off_target"
            break
    final = {"t": t, "alt_m": s[0] - R, "downrange_m": s[1] * R, "v_surface_ms": env(s, 0, 1, 0)["vair"],
             "fuel_t": (s[4] - dry) / 1000.0, "max_q_pa": max([p["q"] for p in trace] or [0]),
             "max_g": max([p["g"] for p in trace] or [0]), "atm_disp": atm_disp, "thrust_disp": thrust_disp}
    return {"success": success, "reason": reason, "trace": trace, "final": final, "mem": mem}
