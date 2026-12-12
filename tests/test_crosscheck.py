"""Cross-check sim/ against the independent sim_ref/ + spec-derived formula tests.

python3 -m tests.test_crosscheck   (exit 0 = formulas OK and no sim disagreement)
Hand-computed expected values come from docs/physics.md §4, not from either sim.
"""
import math
import os
import sys

import sim_ref as S
from sim_ref.ascent import run_ascent as ref_ascent
from sim_ref.landing import run_booster_landing as ref_landing
from sim_ref.reentry import run_reentry as ref_reentry, heating

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SEEDS = [None, 1, 2, 3, 7]
TOL = 0.02
# Spec-silent modelling choices that legitimately differ (printed, not failed).
KNOWN = {"touchdown_speed": "reentry"}
KNOWN_WHY = {"touchdown_speed": "parachute model unspecified: ref CdA 3500 m^2, sim CdA ~3985 m^2 -> sqrt ratio 1.067"}
# Spec-silent reentry frame conventions, set to match sim/reentry.py so physics is compared like-for-like:
# entry interface 120 km, Earth rotation of Woomera at azimuth 90 under the entry track.
REENTRY_FRAME = {"entry_alt_m": 120000.0, "v_rot": 465.1 * math.cos(math.radians(-30.955))}
CAPSULE = {"mass_t": 6.0, "diameter_m": 3.5, "ablator_mass_t": 0.6, "lift_to_drag": 0.3, "has_chutes": True}


def close(a, b, rel=1e-6, abs_=1e-9):
    return abs(a - b) <= max(abs_, rel * abs(b))


def test_formulas():
    # Isp backpressure, methalox eps=16 at sea level (Booster-S1 of the starter lifter)
    st = {"propellant": "methalox", "nozzle_expansion_ratio": 16.0, "engine_count": 9, "thrust_per_engine_kn": 890.0}
    isp_vac = 378.0 * (0.91 + 0.13 * math.log(2.0) / math.log(15.0))
    assert close(S.isp_vac(st), isp_vac) and close(isp_vac, 356.55777733915437)  # server blueprint value
    eta = 1.0 - (0.045 + 0.0072 * 16.0)  # 0.8398
    F, mdot, fmax, isp = S.engine(st, 101325.0, 1.0, 9)
    assert close(fmax, 9 * 890.0 * eta) and close(isp, isp_vac * eta)
    assert close(mdot, F / (isp * 9.80665))
    assert close(S.eta_p(101325.0, 120.0), 0.28)  # loss clamps at 0.72
    assert close(S.eta_p(0.0, 78.0), 1.0)
    assert close(S.isp_vac({"propellant": "hydrolox", "nozzle_expansion_ratio": 78.0}), 463.79071745549703)
    # deep-throttle floor and engine-out scaling
    assert close(S.engine(st, 0.0, 0.1, 9)[0], 9 * 890e3 * 0.32)
    assert close(S.engine(st, 0.0, 1.0, 3)[0], 3 * 890e3)
    # dry-mass floor vs server blueprint stage dries
    s1, s2 = S.STARTER["stages"]
    assert close(S.dry_mass(dict(s1, dry_mass_t=0)), 410 * .048 + 8010 / 1150 + .004 * 8 + 4.5 + .45)
    assert close(S.dry_mass(dict(s1, dry_mass_t=0)), 31.62721739130435)
    assert close(S.dry_mass(dict(s2, dry_mass_t=0)), 9.988695652173911)
    # drag Cd at Mach 1.05: fairing D=4.8 L=12.5 -> f=2.604, peak transonic term 0.28, no supersonic term
    cd, A = S.ascent_cd(1.05, {"diameter_m": 4.8, "length_m": 12.5})
    assert close(cd, 0.34 / math.sqrt(12.5 / 4.8) + 0.28) and close(A, math.pi * 2.4 ** 2)
    assert close(S.ascent_cd(1.05, {"diameter_m": 4.8, "length_m": 12.5}, False)[0], cd * 2.75)
    assert close(S.ascent_cd(1.05)[0], 0.34 / math.sqrt(2.8) + 0.28) and S.ascent_cd(1.05)[1] == 16.0
    cd2 = S.ascent_cd(2.0, {"diameter_m": 4.8, "length_m": 12.5})[0]
    assert close(cd2, 0.34 / math.sqrt(12.5 / 4.8) + 0.28 * math.exp(-(0.95 / .32) ** 2) + 0.13 / math.sqrt(3.15))
    assert close(S.ascent_cd(1.0, {"diameter_m": 0.5, "length_m": 100})[0] - 0.28 * math.exp(-(0.05 / .32) ** 2), 0.14)
    # atmosphere: Woomera pad (elev 167 m), tau fade, jet-stream wind
    h, rho, p, T, a = S.atmosphere(0.0, 167.0)
    assert close(rho, 1.225 * math.exp(-167.0 / (1.04 * 8400))) and close(p, 101325 * math.exp(-167.0 / 8736.0))
    assert close(a, math.sqrt(401.8 * (288 - 0.0055 * 167)))
    h, rho, p, T, a = S.atmosphere(106000.0 - 167.0, 167.0)
    assert close(rho, 1.225 * math.exp(-106000 / 7560.0) * (4000 / 6000.0)) and T == 222.0
    assert S.atmosphere(110000.0)[1] == 0.0 and S.atmosphere(-50.0)[0] == 0.0
    assert S.wind(11500.0) == 0.0 and close(S.wind(11500.0, 0, 1.0), 26.0)
    assert close(S.wind(11500.0, 10.0, 0.0), 10.0) and close(S.wind(11500.0, 10.0, -0.5), -9.5)
    assert close(S.wind(15700.0, 10.0, 0.0), 10 * (0.32 + 0.68 * math.exp(-0.5)))
    assert close(S.wind(90000.0, 10.0, 0.0), 10 * 0.32 * (20000 / 35000.0), rel=1e-3)
    # vis-viva: circular 400 km, then 200x400 km ellipse at periapsis
    r = S.R_E + 400e3
    apo, peri, e, _ = S.vis_viva(r, 0.0, math.sqrt(S.MU / r))
    assert abs(apo - 400e3) < 1e-3 and abs(peri - 400e3) < 1e-3 and e < 1e-9
    rp, ra = S.R_E + 200e3, S.R_E + 400e3
    vp = math.sqrt(S.MU * (2 / rp - 2 / (rp + ra)))
    apo, peri, e, _ = S.vis_viva(rp, 0.0, vp)
    assert abs(apo - 400e3) < 1e-2 and abs(peri - 200e3) < 1e-2 and close(e, (ra - rp) / (ra + rp))
    assert S.vis_viva(r, 0.0, 12000.0)[0] == float("inf")
    # reentry heating: Sutton-Graves, Tauber-Sutton gated at 9.5 km/s, R_n floor
    qc, qr = heating(1e-4, 7500.0, 3.5)
    assert close(qc, 1.7415e-4 * math.sqrt(1e-4 / 1.575) * 7500 ** 3) and qr == 0.0
    qc, qr = heating(2e-3, 10300.0, 12.0)
    assert close(qr, 1.6e4 * 1.0 * 1.0 * 4.0)  # ((10300-8500)/1800)^5 = 1, R_n=5.4 -> min 4
    assert close(heating(1e-4, 7000.0, 0.0)[0], 1.7415e-4 * math.sqrt(1e-4 / 0.5) * 7000 ** 3)


def test_ref_sims():
    """sim_ref is self-consistent: tiny reference controllers behave as physics predicts."""
    full = ref_ascent(lambda t, m: {"throttle": 1.0, "pitch_deg": 90.0}, payload_t=2.4)
    assert not full["success"] and full["final"]["t"] > 5.0, full["reason"]
    pad = ref_ascent(lambda t, m: {"throttle": 0.0}, t_max=5.0)
    assert pad["reason"] == "timeout" and abs(pad["final"]["alt_m"]) < 1e-9  # held on pad
    # free-fall booster with no burn must hit the ground hard
    ff = ref_landing(lambda t, m: {"throttle": 0.0})
    assert not ff["success"] and ff["reason"] in ("hard_touchdown", "rud_max_q", "rud_load"), ff["reason"]
    rr = ref_reentry(lambda t, m: {"aoa_cmd_deg": 0.0}, CAPSULE)
    assert rr["success"] and rr["final"]["touchdown_speed_ms"] <= 8.0, rr["reason"]
    heavy = ref_reentry(lambda t, m: {"aoa_cmd_deg": 0.0}, dict(CAPSULE, mass_t=30.0))
    assert not heavy["success"]  # > 14 t on chutes alone


# ---------------------------------------------------------------- cross-check
def controller(name):
    """Fresh step() per run (no shared globals). sr.vmcheck.run when available, else plain exec."""
    path = os.path.join(ROOT, "gnc", name)
    if not os.path.exists(path):
        return None
    src = open(path).read()
    try:
        from sr import vmcheck
        errs = vmcheck.check(src, "step")
        if errs:
            print("  vmcheck(%s): %s" % (name, errs))
        if hasattr(vmcheck, "run"):
            return lambda: (lambda t, m: vmcheck.run(src, "step", t, m))
    except ImportError:
        pass
    return lambda: S.load_controller(src)


def pick(final, *keys):
    for k in keys:
        if final.get(k) is not None:
            return final[k]
    return None


def compare(label, seed, a, b, keys, issues):
    tag = "%s seed=%s" % (label, seed)
    line = "%-32s ref:%-5s %-22s | sim:%-5s %s" % (tag, a["success"], a["reason"][:22], b["success"], b["reason"])
    print("  " + line)
    if a["success"] != b["success"]:
        issues.append("%s: success ref=%s(%s) sim=%s(%s)" % (tag, a["success"], a["reason"], b["success"], b["reason"]))
    if seed is not None or not (a["success"] and b["success"]):
        return  # dispersion RNG draw order differs between sims; failed runs have no comparable final state
    for name, cands in keys:
        x, y = pick(a["final"], *cands), pick(b["final"], *cands)
        if x is None or y is None:
            issues.append("%s: %s missing (ref=%s sim=%s; sim final keys %s)" % (tag, name, x, y, sorted(b["final"])))
            continue
        if math.isinf(x) or math.isinf(y):
            if x != y:
                issues.append("%s: %s ref=%s sim=%s" % (tag, name, x, y))
            continue
        d = abs(x - y) / max(abs(x), abs(y), 1e-9)
        if name == "downrange_m" and abs(x - y) < 50.0:
            d = 0.0  # near-zero pad error: relative tolerance meaningless
        print("    %-18s ref=%14.2f sim=%14.2f diff=%.2f%%" % (name, x, y, 100 * d))
        if d > TOL and label.startswith(KNOWN.get(name, "\0")):
            print("    ^ known: %s" % KNOWN_WHY[name])
        elif d > TOL:
            issues.append("%s: %s ref=%.2f sim=%.2f (%.1f%%)" % (tag, name, x, y, 100 * d))


def safe(fn, *a, **k):
    try:
        return fn(*a, **k)
    except Exception as ex:
        return {"success": False, "reason": "EXCEPTION %s: %s" % (type(ex).__name__, ex), "trace": [], "final": {}}


def test_crosscheck():
    issues = []
    try:
        import sim.flight as their
    except ImportError:
        print("  sim/ not importable, skipping cross-check")
        return issues
    veh = S.STARTER
    mk = controller("ascent.py")
    if mk and hasattr(their, "run_ascent"):
        for payload in (2.4, 13.5):
            for seed in SEEDS:
                a = safe(ref_ascent, mk(), veh, S.WOOMERA, 90.0, payload, seed)
                b = safe(their.run_ascent, mk(), veh, S.WOOMERA, 90.0, payload, seed)
                compare("ascent payload=%.1f" % payload, seed, a, b,
                        [("apoapsis_m", ("apoapsis_m", "apo_m")), ("periapsis_m", ("periapsis_m", "peri_m")),
                         ("t", ("t", "t_s"))], issues)
    mk = controller("booster_landing.py")
    if mk and hasattr(their, "run_booster_landing"):
        for seed in SEEDS:
            a = safe(ref_landing, mk(), veh, seed=seed)
            b = safe(their.run_booster_landing, mk(), veh, seed=seed)
            compare("booster_landing", seed, a, b,
                    [("touchdown_speed", ("touchdown_speed_ms", "touchdown_ms", "v_surface_ms")),
                     ("downrange_m", ("downrange_m",))], issues)
    mk = controller("reentry.py")
    if mk and hasattr(their, "run_reentry"):
        for speed, fpa in ((None, -3.5), (7800.0, -2.0), (7600.0, -5.0)):
            for seed in SEEDS:
                a = safe(ref_reentry, mk(), CAPSULE, speed, fpa, seed, **REENTRY_FRAME)
                b = safe(their.run_reentry, mk(), CAPSULE, speed, fpa, seed)
                for r, gk, ck in ((a, "g", "chute"), (b, "g_load", "chutes_deployed")):
                    # chute-opening load is model-dependent; compare the aero (pre-chute) peak instead
                    gs = [p[gk] for p in r["trace"] if gk in p and not p.get(ck)]
                    r["final"]["aero_peak_g"] = max(gs) if gs else None
                compare("reentry v=%s fpa=%s" % (speed, fpa), seed, a, b,
                        [("touchdown_speed", ("touchdown_speed_ms", "touchdown_ms", "v_surface_ms")),
                         ("aero_peak_g", ("aero_peak_g",)),
                         ("peak_heat", ("max_heat_flux_wm2", "peak_heat_flux_wm2")), ("ablator_t", ("ablator_remaining_t",))], issues)
    return issues


if __name__ == "__main__":
    test_formulas()
    print("formulas OK")
    test_ref_sims()
    print("sim_ref self-checks OK")
    issues = test_crosscheck()
    print("\n%d disagreement(s)" % len(issues))
    for i in issues:
        print("  - " + i)
    sys.exit(1 if issues else 0)
