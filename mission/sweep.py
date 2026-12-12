"""5-round x 2000-trial LOCAL Monte Carlo of the full mission, tuning propellant load for cost. Spends $0.

Each trial (fresh seed): random live wind shear 0-30 m/s and a random orbit hazard scenario, then
  ascent (sim/)  +  ascent (sim_ref/, independent)  -> must agree on success and apo/peri within 0.5 %
  post-insertion transfer to leo_freeflyer (560 km circ, 2.46 deg plane change) -> S2 fuel must cover 1.10 x need
  booster landing (sim/ + sim_ref/) from the real separation state -> both must land, >= 3 t fuel left
  orbit ops 400 ticks (gnc/compute_site.py)        reentry of the 18.7 t return capsule at -4.0 deg
Rounds 1-4 trim S1/S2 propellant toward the worst-case margin (halfway each round, backing off on any
failure); round 5 re-validates the chosen load on fresh seeds. Every trial row -> logs/sweep/round<k>.jsonl,
full traces kept only for failures.

  python3 -m mission.sweep [--trials 2000] [--rounds 5] [--workers 10]
"""
import argparse, json, math, os, random, time
from multiprocessing import Pool

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "logs", "sweep")
PAYLOAD_T, AZ = 12.0, 90.0
MU, R_E, G0 = 3.986004418e14, 6371000.0, 9.80665
FREEFLYER_ALT, PLANE_CHANGE_DEG = 560000.0, 30.955 - 28.5
S2_DV_MARGIN, LAND_RESERVE_T, MIN_HEALTH = 1.10, 3.0, 0.40
CAPSULE = {"mass_t": 18.7, "diameter_m": 4.5, "ablator_mass_t": 0.3, "lift_to_drag": 0.3, "has_chutes": True,
           "max_thrust_kn": 480.0, "engine_count": 1, "isp_s": 450.0, "fuel_t": 0.8}
ENTRY_FPA = -4.0
SPLIT = {"methalox": ("lch4", 0.78), "hydrolox": ("lh2", 0.857)}  # same O/F split as design/vehicle.py


def transfer_need_t(apo_m, peri_m, mass_t, isp_s):
    """Fuel for: periapsis burn raising apo to 560 km, then apoapsis circularize + plane change (one burn)."""
    rp, ra, rt = R_E + peri_m, R_E + apo_m, R_E + FREEFLYER_ALT
    vp = math.sqrt(MU * (2 / rp - 2 / (rp + ra)))
    vp2 = math.sqrt(MU * (2 / rp - 2 / (rp + rt)))
    va = math.sqrt(MU * (2 / rt - 2 / (rp + rt)))
    vc = math.sqrt(MU / rt)
    di = math.radians(PLANE_CHANGE_DEG)
    dv = abs(vp2 - vp) + math.sqrt(va * va + vc * vc - 2 * va * vc * math.cos(di))
    return mass_t * (1 - math.exp(-dv / (isp_s * G0))), dv


def cost_usd(fill):
    from design.vehicle import buy_cost
    raw = json.load(open(os.path.join(ROOT, "docs", "starter_lifter.json")))
    tot = {}
    for st, f in zip(raw["stages"], fill):
        fuel, ox = SPLIT[st["propellant"]]
        tot["lox"] = tot.get("lox", 0.0) + f * ox
        tot[fuel] = tot.get(fuel, 0.0) + f * (1 - ox)
    return sum(buy_cost(k, v) for k, v in tot.items()), tot


_G = {}


def _init():
    from sim.ascent import run_ascent, STARTER_LIFTER
    from sim.landing import run_booster_landing, load_step
    from sim.reentry import run_reentry, load_step as load_re
    from sim.site import run_site, SCENARIOS
    import sim_ref.ascent as RA, sim_ref.landing as RL
    _G.update(run_ascent=run_ascent, LIFTER=STARTER_LIFTER, land=run_booster_landing, reentry=run_reentry,
              site=run_site, SCEN=SCENARIOS, RA=RA.run_ascent, RL=RL.run_booster_landing,
              raw=json.load(open(os.path.join(ROOT, "docs", "starter_lifter.json"))),
              asc_src=open(os.path.join(ROOT, "gnc/ascent.py")).read(),
              land_path=os.path.join(ROOT, "gnc/booster_landing.py"),
              land_src=open(os.path.join(ROOT, "gnc/booster_landing.py")).read(),
              land_step=load_step(os.path.join(ROOT, "gnc/booster_landing.py")),
              re_step=load_re(os.path.join(ROOT, "gnc/reentry.py")),
              site_src=open(os.path.join(ROOT, "gnc/compute_site.py")).read())


def trial(args):
    fill, seed = args
    g = _G
    rng = random.Random(seed * 7919 + 17)
    wind, scen = rng.uniform(0.0, 30.0), rng.choice(g["SCEN"])
    row = {"seed": seed, "fill": fill, "wind_shear_ms": wind, "scenario": scen, "fail": []}
    traces = {}
    veh = dict(g["LIFTER"], stages=[dict(s, fuel_t=f) for s, f in zip(g["LIFTER"]["stages"], fill)])
    raw = dict(g["raw"], stages=[dict(s, fuel_t=f) for s, f in zip(g["raw"]["stages"], fill)])
    try:
        a = g["run_ascent"](g["asc_src"], veh, None, AZ, PAYLOAD_T, seed=seed, wind_shear_ms=wind)
        b = g["RA"](g["asc_src"], raw, None, AZ, PAYLOAD_T, seed=seed, wind_shear_ms=wind)
    except Exception as ex:
        row["fail"].append("ascent_exception: %r" % ex)
        return row, traces
    fa, fb = a["final"], b["final"]
    row["ascent"] = {"ok": a["success"], "reason": a["reason"], "apo": fa.get("apoapsis_m"),
                     "peri": fa.get("periapsis_m"), "peak_q": fa.get("peak_q_pa"), "peak_g": fa.get("peak_g"),
                     "s2_left_t": fa.get("remaining_fuel_t"), "mass_t": fa.get("mass_t"),
                     "s1_sep_fuel_t": fa.get("s1_fuel_at_sep_t"), "ref_ok": b["success"], "ref_reason": b["reason"]}
    if a["success"] != b["success"]:
        row["fail"].append("crosscheck_ascent_success %s/%s" % (a["reason"], b["reason"]))
    elif a["success"]:
        for k in ("apoapsis_m", "periapsis_m"):
            if abs(fa[k] - fb[k]) > 0.005 * abs(fb[k]):
                row["fail"].append("crosscheck_ascent_%s %.0f/%.0f" % (k, fa[k], fb[k]))
    if not a["success"]:
        row["fail"].append("ascent: " + a["reason"])
        traces["ascent"] = a["trace"]
        return row, traces

    need, dv = transfer_need_t(fa["apoapsis_m"], fa["periapsis_m"], fa["mass_t"], g["raw"]["isp_s"])
    spare = fa["remaining_fuel_t"] - S2_DV_MARGIN * need
    row["transfer"] = {"dv_ms": dv, "need_t": need, "spare_t": spare}
    if spare < 0:
        row["fail"].append("transfer_fuel_short %.2f t" % spare)

    sep = fa["separations"][0]
    init = dict(alt_m=sep["alt_m"], downrange_m=sep["downrange_m"], v_r=sep["v_r"],
                v_t_rel=sep["v_t"] - fa["v_rot_ms"], fuel_t=sep["fuel_t"])
    l = g["land"](g["land_step"], seed=seed, **init)
    lr = g["RL"](g["land_src"], seed=seed, **init)
    lf = l["final"]
    row["landing"] = {"ok": l["success"], "reason": l["reason"], "v_td": lf.get("v_surface_ms"),
                      "fuel_left_t": lf.get("fuel_t"), "max_q": lf.get("max_q_pa"), "max_g": lf.get("max_g"),
                      "ref_ok": lr["success"], "ref_reason": lr["reason"]}
    if not l["success"] or not lr["success"]:
        row["fail"].append("landing: %s / ref %s" % (l["reason"], lr["reason"]))
        traces["landing"] = l["trace"]
    elif lf["fuel_t"] < LAND_RESERVE_T:
        row["fail"].append("landing_reserve %.2f t" % lf["fuel_t"])

    s = g["site"](g["site_src"], scen, 400, seed)
    row["orbit"] = {"ok": s["success"], "reason": s["reason"], **{k: s["stats"].get(k) for k in
                    ("avg_pflops", "tmin", "tmax", "min_batt_pct", "min_health", "max_ops")}}
    if not s["success"]:
        row["fail"].append("orbit: " + s["reason"])
        traces["orbit"] = s["trace"]
    elif s["stats"]["min_health"] < MIN_HEALTH:
        row["fail"].append("orbit_health %.3f" % s["stats"]["min_health"])
        traces["orbit"] = s["trace"]

    e = g["reentry"](g["re_step"], CAPSULE, entry_fpa_deg=ENTRY_FPA, seed=seed, keep_trace=False)
    ef = e["final"]
    row["reentry"] = {"ok": e["success"], "reason": e["reason"], "v_td": ef.get("v_surface_ms"),
                      "peak_g": ef.get("peak_g_load"), "peak_heat": ef.get("peak_heat_flux_wm2"),
                      "ablator_used_t": ef.get("ablator_used_t"), "fuel_left_t": ef.get("fuel_t")}
    if not e["success"]:
        row["fail"].append("reentry: " + e["reason"])
    return row, traces


def run_round(k, fill, n, workers):
    seeds = range(k * 1000003, k * 1000003 + n)
    os.makedirs(OUT, exist_ok=True)
    rows = []
    with Pool(workers, initializer=_init) as p, open(os.path.join(OUT, "round%d.jsonl" % k), "w") as f:
        for row, traces in p.imap_unordered(trial, [(fill, s) for s in seeds], chunksize=8):
            f.write(json.dumps(row) + "\n")
            if row["fail"]:
                json.dump({"row": row, "traces": traces}, open(os.path.join(OUT, "fail_r%d_s%d.json" % (k, row["seed"])), "w"))
            rows.append(row)
    return rows


def summarize(rows):
    ok = [r for r in rows if not r["fail"]]
    def mn(path):
        v = [r[path[0]][path[1]] for r in rows if path[0] in r and r[path[0]].get(path[1]) is not None]
        return (min(v), sum(v) / len(v), max(v)) if v else (None, None, None)
    fails = {}
    for r in rows:
        for x in r["fail"]:
            key = x.split(" ")[0].split(":")[0]
            fails[key] = fails.get(key, 0) + 1
    return {"n": len(rows), "pass": len(ok), "fails": fails,
            "s2_spare_t": mn(("transfer", "spare_t")), "land_fuel_t": mn(("landing", "fuel_left_t")),
            "land_v_td": mn(("landing", "v_td")), "asc_peak_q": mn(("ascent", "peak_q")),
            "asc_peak_g": mn(("ascent", "peak_g")), "reentry_v_td": mn(("reentry", "v_td")),
            "reentry_peak_g": mn(("reentry", "peak_g")), "orbit_pflops": mn(("orbit", "avg_pflops")),
            "orbit_tmax": mn(("orbit", "tmax")), "orbit_min_health": mn(("orbit", "min_health"))}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--trials", type=int, default=2000)
    ap.add_argument("--rounds", type=int, default=5)
    ap.add_argument("--workers", type=int, default=os.cpu_count())
    a = ap.parse_args()
    from sr.vmcheck import check
    for f, e in (("gnc/ascent.py", "step"), ("gnc/booster_landing.py", "step"), ("gnc/reentry.py", "step"),
                 ("gnc/compute_site.py", "step_site")):
        errs = check(open(os.path.join(ROOT, f)).read(), e)
        assert not errs, (f, errs)
    raw = json.load(open(os.path.join(ROOT, "docs", "starter_lifter.json")))
    cap = [s["propellant_mass_t"] for s in raw["stages"]]
    fill, best, history = list(cap), None, []
    for k in range(1, a.rounds + 1):
        last = k == a.rounds
        if last and best:
            fill = list(best)
        t0 = time.time()
        rows = run_round(k, [round(x, 1) for x in fill], a.trials, a.workers)
        s = summarize(rows)
        cost, tons = cost_usd(fill)
        s.update(round=k, fill_t=[round(x, 1) for x in fill], fuel_cost_usd=round(cost), fuel_tons=tons,
                 secs=round(time.time() - t0, 1), role="validate" if last else "tune")
        history.append(s)
        print(json.dumps(s, default=lambda x: round(x, 3) if isinstance(x, float) else x))
        if last:
            break
        if s["pass"] == s["n"]:
            best = list(fill)
            # trim halfway toward the worst-case margin, keeping 0.5 t granularity
            s2_cut = max(0.0, s["s2_spare_t"][0]) * 0.5
            l_cut = max(0.0, s["land_fuel_t"][0] - LAND_RESERVE_T) * 0.5
            # S1 reserve is a fixed fraction of S1 load, so 1 t less landing fuel ~= 1/0.085 t less S1 load
            fill = [max(0.5 * cap[0], fill[0] - math.floor(l_cut / 0.085 * 2) / 2),
                    max(0.5 * cap[1], fill[1] - math.floor(s2_cut * 2) / 2)]
        else:
            # back off: halfway between the failing load and the last fully passing one (or full tanks)
            ref = best or cap
            fill = [(f + r) / 2 for f, r in zip(fill, ref)]
    json.dump(history, open(os.path.join(OUT, "summary.json"), "w"), indent=1)
    return 0 if history[-1]["pass"] == history[-1]["n"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
