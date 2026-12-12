"""Independent reference sim (Earth only) written straight from docs/physics.md §4.

Shared formulas + controller loader. Not derived from sim/ — bugs should not correlate.
Vehicle format = actions.md StageSpec / FairingSpec / HeatshieldSpec:
  {"stages": [StageSpec, ...], "fairing": FairingSpec|None, "heatshield": HeatshieldSpec|None}
"""
import json
import math
import os
import random

G0 = 9.80665
MU = 3.986004418e14
R_E = 6371000.0
RHO0 = 1.225
P0 = 101325.0
H_SCALE = 8400.0
ATM_TOP = 110000.0
T0_K = 288.0
GAMMA_R = 401.8
K_SG = 1.7415e-4
DT = 0.5
MIN_THROTTLE = 0.32
# propellant: (base vac Isp, tank_mass_frac)
PROP = {"kerolox": (342.0, 0.042), "methalox": (378.0, 0.048), "hydrolox": (455.0, 0.075),
        "lh2_ntp": (880.0, 0.115), "xenon_hall": (2900.0, 0.110)}
VAC_ONLY = ("lh2_ntp", "xenon_hall")
WOOMERA = {"id": "earth_woomera", "lat_deg": -30.955, "elevation_m": 167.0,
           "min_azimuth_deg": -15.0, "max_azimuth_deg": 185.0}

# Real bp_starter_lifter_mk1 blueprint as served by the API (docs/starter_lifter.json).
STARTER = json.load(open(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                                      "fixtures", "starter_lifter.json")))


def frame_mass(vehicle):
    """Blueprint dry_mass_t minus stage dries and fairing (frame/avionics, ~4.2 t on the starter).
    Assumed to ride with the last stage to orbit (spec silent)."""
    if not vehicle.get("dry_mass_t"):
        return 0.0
    fair = (vehicle.get("fairing") or {}).get("mass_t", 0.0)
    return max(0.0, vehicle["dry_mass_t"] - sum(dry_mass(s) for s in vehicle["stages"]) - fair)


def clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def atmosphere(alt_m, elev_m=0.0, atm_disp=1.0):
    """-> (h_asl, rho, p_amb, T, a_sound)"""
    h = max(0.0, alt_m) + max(0.0, elev_m)
    T = max(190.0, T0_K - 0.0055 * min(h, 12000.0))
    a = max(180.0, math.sqrt(GAMMA_R * T))
    if h >= ATM_TOP:
        return h, 0.0, 0.0, T, a
    he = (1.04 if h < 12000.0 else 0.90) * H_SCALE
    tau = clamp((ATM_TOP - h) / 6000.0, 0.0, 1.0)
    f = math.exp(-h / he) * tau * atm_disp
    return h, RHO0 * f, P0 * f, T, a


def wind(h_asl, live_ms=0.0, wind_disp=0.0):
    z = (h_asl - 11500.0) / 4200.0
    g = math.exp(-0.5 * z * z)
    if live_ms != 0:
        sign = -1.0 if wind_disp < -0.15 else 1.0
        fade = clamp((ATM_TOP - h_asl) / 35000.0, 0.0, 1.0)
        return sign * live_ms * (0.32 + 0.68 * g) * fade * (1.0 + 0.10 * wind_disp)
    return wind_disp * 26.0 * g


def ascent_cd(mach, fairing=None, attached=True):
    """-> (C_d, A_ref). No fairing spec = unfaired 16 m^2, f=2.8."""
    if fairing and fairing.get("diameter_m", 0) > 0:
        d = fairing["diameter_m"]
        A = math.pi * (max(1.0, d) / 2.0) ** 2
        f = clamp(fairing.get("length_m", d) / d, 1.5, 12.0)
    else:
        A, f = 16.0, 2.8
    base = clamp(0.34 / math.sqrt(f), 0.14, 0.34)
    trans = 0.28 * math.exp(-((mach - 1.05) / 0.32) ** 2)
    sup = 0.13 / math.sqrt(max(0.3, mach * mach - 0.85)) if mach > 1.25 else 0.0
    return (base + trans + sup) * (1.0 if attached else 2.75), A


def isp_vac(stage):
    eps = stage.get("nozzle_expansion_ratio", 8.0)
    eps_norm = clamp(math.log(eps / 8.0) / math.log(15.0), 0.0, 1.0)
    return PROP[stage["propellant"]][0] * (0.91 + 0.13 * eps_norm)


def eta_p(p_amb, eps):
    loss = clamp((p_amb / 101325.0) * (0.045 + 0.0072 * eps), 0.0, 0.72)
    return max(0.20, 1.0 - loss)


def engine(stage, p_amb, throttle, active, thrust_disp=1.0):
    """-> (F_N, mdot_kg_s, F_max_kN, isp_eff_s)."""
    eps = stage.get("nozzle_expansion_ratio", 8.0)
    n = stage["engine_count"]
    eta = eta_p(p_amb, eps)
    fmax = n * stage["thrust_per_engine_kn"] * eta * thrust_disp
    isp = isp_vac(stage) * eta
    if throttle <= 0:
        return 0.0, 0.0, fmax, isp
    F = fmax * clamp(throttle, MIN_THROTTLE, 1.0) * (clamp(active, 1, n) / n) * 1000.0
    return F, F / (isp * G0), fmax, isp


def dry_mass(stage):
    if stage.get("dry_mass_t"):
        return stage["dry_mass_t"]
    prop, frac = stage["propellant_mass_t"], PROP[stage["propellant"]][1]
    ftot = stage["engine_count"] * stage["thrust_per_engine_kn"]
    p = stage["propellant"]
    if p == "lh2_ntp":
        me = 3.2 + ftot / 95.0
    elif p == "xenon_hall":
        me = 0.8 + 0.45 * ftot
    else:
        me = max(ftot / 1150.0, 0.08 * stage["engine_count"])
    reuse = min(4.5, 0.6 + 0.012 * prop) if stage.get("reusable") else 0.0
    eps = stage.get("nozzle_expansion_ratio", 8.0)
    return max(0.6, prop * frac + me + 0.004 * (eps - 8.0) + reuse + 0.45)


def vis_viva(r, vr, vt, mu=MU, R=R_E):
    """-> (apoapsis_m, periapsis_m, e, energy). apo = inf when unbound."""
    E = 0.5 * (vr * vr + vt * vt) - mu / r
    h = r * vt
    e = math.sqrt(max(0.0, 1.0 + 2.0 * E * h * h / (mu * mu)))
    if E >= 0:
        return float("inf"), (h * h / mu) / (1.0 + e) - R, e, E
    a = -mu / (2.0 * E)
    return a * (1 + e) - R, a * (1 - e) - R, e, E


def dispersions(seed):
    if seed is None:
        return 1.0, 1.0, 0.0
    rnd = random.Random(seed)
    return rnd.uniform(0.985, 1.015), rnd.uniform(0.990, 1.010), rnd.uniform(-1.0, 1.0)


def rk4(f, y, dt=DT):
    k1 = f(y)
    k2 = f([a + 0.5 * dt * b for a, b in zip(y, k1)])
    k3 = f([a + 0.5 * dt * b for a, b in zip(y, k2)])
    k4 = f([a + dt * b for a, b in zip(y, k3)])
    return [a + dt / 6.0 * (b + 2 * c + 2 * d + e) for a, b, c, d, e in zip(y, k1, k2, k3, k4)]


def _vm_namespace():
    ns = {"math": math, "clamp": clamp, "fabs": math.fabs, "isnan": math.isnan, "isinf": math.isinf}
    for k in ("sqrt", "sin", "cos", "tan", "asin", "acos", "atan", "atan2", "hypot", "exp", "log",
              "log10", "floor", "ceil", "radians", "degrees"):
        ns[k] = getattr(math, k)
    return ns


def load_controller(src_or_path, entry="step"):
    """Callable/source/path -> step(telem, mem). Plain exec with VM builtins
    (sr.vmcheck has only check(); its grammar check is run by tests, not here)."""
    if callable(src_or_path):
        return src_or_path
    src = src_or_path
    if "\n" not in src and os.path.exists(src):
        src = open(src).read()
    ns = _vm_namespace()
    exec(compile(src, "<controller>", "exec"), ns)
    return ns[entry]


def interp_touchdown(prev, cur, key_alt="alt_m"):
    """Linear interpolation to alt=0 between two telem-like dicts -> fraction."""
    a0, a1 = prev[key_alt], cur[key_alt]
    return clamp(a0 / (a0 - a1), 0.0, 1.0) if a0 != a1 else 1.0
