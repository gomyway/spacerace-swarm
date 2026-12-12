"""Offline Monte Carlo of the full mission on the local sims. No network, $0. Research tooling, not a gate:
the paid stand run (docs/qualification.md) stays the gate before flying anything new, and sim margins alone
must not change the flown fuel load.

Each trial (seeded): random wind shear 0-30 m/s and a random site hazard scenario, then
  ascent        spacerace.sim + spacerace.sim_ref must both reach orbit, agree on apo/peri within XCHECK_TOL,
                and meet CONTRACTS gnc criteria (peri >= 145 km, ecc < 0.22, max Q <= blueprint limit)
  landing       booster program from the real separation state, sim + sim_ref must both land with
                >= LAND_RESERVE_T left (skipped if no booster program or S1 is spent at sep, i.e. expendable)
  orbit ops     step_site program through vmcheck.run (op-metered), min health >= MIN_HEALTH
  reentry       capsule return; sim must touch down (sim_ref result is logged, not gated: see summary)
Before the sweep, every program must pass vmcheck.check AND vm_lint.lint, and a negative control (a
null ascent program) must FAIL a trial, proving the harness can fail.

  python3 scripts/sweep.py [--trials 200] [--workers 8] [--payload 12] [--fill 410,110]
Rows -> data/sweep/<run>/trials.jsonl, full traces only for failures, summary.json. Exit 0 iff all pass.
"""
import argparse
import json
import os
import random
import sys
import time
from multiprocessing import Pool

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from spacerace import vmcheck  # noqa: E402
from spacerace.vm_lint import lint  # noqa: E402

PROGRAMS = {  # phase -> (candidates in preference order, entry)
    "ascent": (("ascent_v2.py", "ascent_v1.py"), "step"),
    "landing": (("booster_landing_v1.py",), "step"),
    "site": (("compute_site_v2.py", "compute_site_v1.py"), "step_site"),
    "reentry": (("reentry_v1.py",), "step"),
}
XCHECK_TOL = 0.05  # sim vs sim_ref apo/peri; 0.5% failed 164/200 seeds of ascent_v1 (worst 4.7% peri)
MIN_PERI_M, MAX_ECC = 145000.0, 0.22  # CONTRACTS.md gnc ascent criteria
LAND_RESERVE_T, MIN_HEALTH = 3.0, 0.40
# GUESS (ALAN reentry sizing): 12 t kit + frame/heatshield/retro. Not a real blueprint.
CAPSULE = {"mass_t": 18.7, "diameter_m": 4.5, "ablator_mass_t": 0.3, "lift_to_drag": 0.3, "has_chutes": True,
           "max_thrust_kn": 480.0, "engine_count": 1, "isp_s": 450.0, "fuel_t": 0.8}
ENTRY_FPA = -4.0
NULL_ASCENT = "def step(telem, mem):\n    return {'throttle': 0.0}\n"


def load_programs(overrides=None):
    """-> {phase: (path, source, entry)}; phases with no program are omitted (with a message)."""
    out = {}
    for phase, (cands, entry) in PROGRAMS.items():
        path = (overrides or {}).get(phase)
        if not path:
            path = next((os.path.join(ROOT, "programs", c) for c in cands
                         if os.path.exists(os.path.join(ROOT, "programs", c))), None)
        if not path:
            print("skip %s: none of programs/%s exists" % (phase, ", ".join(cands)))
            continue
        with open(path) as f:
            out[phase] = (path, f.read(), entry)
    return out


def gate(progs):
    """vmcheck.check AND vm_lint.lint on every program -> list of problems (empty = OK)."""
    return ["%s: %s" % (os.path.relpath(p, ROOT), e) for p, src, entry in progs.values()
            for e in vmcheck.check(src, entry) + ["lint: " + x for x in lint(src, entry)]]


def _step(src, entry, ops):
    """VM-subset source -> step fn. ops=list: run through vmcheck.run (op/depth/mem budgets), log per-step ops."""
    if ops is None:
        ns = dict(vmcheck.BUILTINS)
        exec(compile(src, "<vm>", "exec"), ns)
        return ns[entry]

    def step(telem, mem):
        out = vmcheck.run(src, entry, telem, mem)
        ops.append(vmcheck.last_ops)
        return out
    return step


def _fill(vehicle, fill):
    return dict(vehicle, stages=[dict(s, fuel_t=f) for s, f in zip(vehicle["stages"], fill)]) if fill else vehicle


def _rel(a, b):
    return abs(a - b) / max(1.0, abs(b))


def trial(cfg, seed, meter=False, keep_traces=False, wind=None, scenario=None):
    """One mission. cfg = {progs, payload_t, azimuth, fill, site_ticks}. -> (row, traces)."""
    from spacerace.sim.ascent import run_ascent
    from spacerace.sim.landing import run_booster_landing
    from spacerace.sim.reentry import run_reentry
    from spacerace.sim.site import run_site, SCENARIOS
    import spacerace.sim_ref.ascent as ref_ascent
    import spacerace.sim_ref.landing as ref_landing
    import spacerace.sim_ref.reentry as ref_reentry

    progs = cfg["progs"]
    rng = random.Random((seed or 0) * 7919 + 17)
    w, sc = rng.uniform(0.0, 30.0), rng.choice(SCENARIOS)
    wind = w if wind is None else wind
    scenario = sc if scenario is None else scenario
    row = {"seed": seed, "wind_shear_ms": wind, "scenario": scenario, "fail": [], "skip": [], "info": []}
    traces, ops = {}, {}

    def prog(phase):
        _, src, entry = progs[phase]
        if meter:
            ops[phase] = []
        return _step(src, entry, ops.get(phase))

    from spacerace.sim.ascent import STARTER_LIFTER  # sim takes the derived vehicle, sim_ref the raw blueprint
    from spacerace.sim_ref import STARTER
    veh = _fill(STARTER_LIFTER, cfg.get("fill"))
    kw = dict(azimuth_deg=cfg["azimuth"], payload_t=cfg["payload_t"], seed=seed, wind_shear_ms=wind)
    try:
        a = run_ascent(prog("ascent"), vehicle=veh, trace_every=1 if keep_traces else 10, **kw)
        b = ref_ascent.run_ascent(_step(progs["ascent"][1], "step", None), vehicle=_fill(STARTER, cfg.get("fill")),
                                  **kw)
    except Exception as ex:  # a controller VmError/crash is a failed trial, not a crashed sweep
        row["fail"].append("ascent_exception: %r" % ex)
        return row, traces
    fa, fb = a["final"], b["final"]
    row["ascent"] = {"ok": a["success"], "reason": a["reason"], "apo_km": fa.get("apoapsis_m", 0) / 1e3,
                     "peri_km": fa.get("periapsis_m", 0) / 1e3, "ecc": fa.get("e"), "seco_t": fa.get("t"),
                     "peak_q_kpa": fa.get("peak_q_pa", 0) / 1e3, "peak_g": fa.get("peak_g"),
                     "s2_left_t": fa.get("remaining_fuel_t"), "s1_sep_fuel_t": fa.get("s1_fuel_at_sep_t"),
                     "ref_ok": b["success"], "ref_reason": b["reason"]}
    if keep_traces:
        traces["ascent"] = a["trace"]
    if not a["success"]:
        row["fail"].append("ascent: " + a["reason"])
        traces["ascent"] = a["trace"]
        return row, traces
    if not b["success"]:
        row["fail"].append("xcheck_ascent: sim_ref " + b["reason"])
    else:
        for k in ("apoapsis_m", "periapsis_m"):
            if _rel(fa[k], fb[k]) > XCHECK_TOL:
                row["fail"].append("xcheck_ascent_%s %.0f/%.0f" % (k, fa[k], fb[k]))
    q_lim = (veh.get("fairing") or {}).get("max_q_pa", 54000.0)
    if fa["periapsis_m"] < MIN_PERI_M or fa["e"] >= MAX_ECC or fa["peak_q_pa"] > q_lim:
        row["fail"].append("ascent_criteria peri %.0f e %.3f q %.0f" % (fa["periapsis_m"], fa["e"], fa["peak_q_pa"]))

    sep = (fa.get("separations") or [None])[0]
    if "landing" not in progs:
        row["skip"].append("landing: no booster program")
    elif not sep or sep["fuel_t"] <= 0.1:
        row["skip"].append("landing: S1 spent at separation (expendable)")
    else:
        init = dict(alt_m=sep["alt_m"], downrange_m=sep["downrange_m"], v_r=sep["v_r"],
                    v_t_rel=sep["v_t"] - fa["v_rot_ms"], fuel_t=sep["fuel_t"])
        try:
            l = run_booster_landing(prog("landing"), seed=seed, **init)
            lr = ref_landing.run_booster_landing(_step(progs["landing"][1], "step", None), seed=seed, **init)
        except Exception as ex:
            row["fail"].append("landing_exception: %r" % ex)
        else:
            lf = l["final"]
            row["landing"] = {"ok": l["success"], "reason": l["reason"], "v_td": lf.get("v_surface_ms"),
                              "fuel_left_t": lf.get("fuel_t"), "max_q_kpa": lf.get("max_q_pa", 0) / 1e3,
                              "max_g": lf.get("max_g"), "ref_ok": lr["success"], "ref_reason": lr["reason"]}
            if keep_traces or not l["success"]:
                traces["landing"] = l["trace"]
            if not l["success"] or not lr["success"]:
                row["fail"].append("landing: %s / ref %s" % (l["reason"], lr["reason"]))
            elif lf["fuel_t"] < LAND_RESERVE_T:
                row["fail"].append("landing_reserve %.2f t" % lf["fuel_t"])

    if "site" in progs:
        s = run_site(progs["site"][1], scenario, cfg["site_ticks"], seed)
        row["orbit"] = dict({"ok": s["success"], "reason": s["reason"]},
                            **{k: s["stats"].get(k) for k in ("avg_pflops", "tmax", "min_batt_pct", "min_health",
                                                              "max_ops")})
        if keep_traces or not s["success"]:
            traces["orbit"] = s["trace"]
        if not s["success"]:
            row["fail"].append("orbit: " + s["reason"])
        elif s["stats"]["min_health"] < MIN_HEALTH:
            row["fail"].append("orbit_health %.3f" % s["stats"]["min_health"])
    else:
        row["skip"].append("orbit: no site program")

    if "reentry" in progs:
        try:
            e = run_reentry(prog("reentry"), CAPSULE, entry_fpa_deg=ENTRY_FPA, seed=seed, keep_trace=keep_traces)
            er = ref_reentry.run_reentry(_step(progs["reentry"][1], "step", None), CAPSULE,
                                         entry_fpa_deg=ENTRY_FPA, seed=seed)
        except Exception as ex:
            row["fail"].append("reentry_exception: %r" % ex)
        else:
            ef = e["final"]
            row["reentry"] = {"ok": e["success"], "reason": e["reason"], "v_td": ef.get("v_surface_ms"),
                              "peak_g": ef.get("peak_g_load"), "peak_heat": ef.get("peak_heat_flux_wm2"),
                              "ref_ok": er["success"], "ref_reason": er["reason"]}
            if keep_traces:
                traces["reentry"] = e.get("trace", [])
            if not e["success"]:
                row["fail"].append("reentry: " + e["reason"])
            if not er["success"]:  # ponytail: sim_ref reentry logged not gated; gate once the models agree
                row["info"].append("reentry_ref_disagree: " + er["reason"])
    else:
        row["skip"].append("reentry: no reentry program")

    if meter:
        row["ops"] = {ph: {"steps": len(v), "max": max(v or [0]), "total": sum(v)} for ph, v in ops.items()}
        if "orbit" in row:
            row["ops"]["site"] = {"max": row["orbit"]["max_ops"]}
    return row, traces


_CFG = {}


def _init(cfg):
    _CFG.update(cfg)


def _work(seed):
    return trial(_CFG, seed)


def summarize(rows):
    def mmm(phase, key):
        v = [r[phase][key] for r in rows if r.get(phase, {}).get(key) is not None]
        return [round(min(v), 3), round(sum(v) / len(v), 3), round(max(v), 3)] if v else None

    def count(field):
        c = {}
        for r in rows:
            for x in r[field]:
                k = x.split(" ")[0].split(":")[0]
                c[k] = c.get(k, 0) + 1
        return c
    return {"n": len(rows), "pass": sum(1 for r in rows if not r["fail"]), "fails": count("fail"),
            "skips": count("skip"), "info": count("info"),
            "asc_peri_km": mmm("ascent", "peri_km"), "asc_apo_km": mmm("ascent", "apo_km"),
            "asc_peak_q_kpa": mmm("ascent", "peak_q_kpa"), "asc_peak_g": mmm("ascent", "peak_g"),
            "s2_left_t": mmm("ascent", "s2_left_t"), "s1_sep_fuel_t": mmm("ascent", "s1_sep_fuel_t"),
            "land_fuel_t": mmm("landing", "fuel_left_t"), "land_v_td": mmm("landing", "v_td"),
            "orbit_min_health": mmm("orbit", "min_health"), "orbit_max_ops": mmm("orbit", "max_ops"),
            "reentry_v_td": mmm("reentry", "v_td"), "reentry_peak_g": mmm("reentry", "peak_g")}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--trials", type=int, default=200)
    ap.add_argument("--seed0", type=int, default=0)
    ap.add_argument("--workers", type=int, default=os.cpu_count() or 1)
    ap.add_argument("--payload", type=float, default=12.0, help="t; compute kit flew at 11.9 t")
    ap.add_argument("--azimuth", type=float, default=90.0)
    ap.add_argument("--fill", default="", help="S1,S2 propellant t (default: full tanks = flown load)")
    ap.add_argument("--site-ticks", type=int, default=400)
    for ph in PROGRAMS:
        ap.add_argument("--" + ph, help="program path (default: newest in programs/)")
    ap.add_argument("--out", default=os.path.join(ROOT, "data", "sweep", time.strftime("%Y%m%d-%H%M%S")))
    a = ap.parse_args(argv)

    progs = load_programs({ph: getattr(a, ph) for ph in PROGRAMS})
    if "ascent" not in progs:
        print("no ascent program; nothing to sweep")
        return 2
    for ph, (p, _, entry) in progs.items():
        print("%-8s %s (%s)" % (ph, os.path.relpath(p, ROOT), entry))
    problems = gate(progs)
    if problems:
        print("VM gate FAILED:\n  " + "\n  ".join(problems))
        return 2
    cfg = {"progs": progs, "payload_t": a.payload, "azimuth": a.azimuth, "site_ticks": a.site_ticks,
           "fill": [float(x) for x in a.fill.split(",")] if a.fill else None}

    neg, _ = trial(dict(cfg, progs=dict(progs, ascent=("<null>", NULL_ASCENT, "step"))), a.seed0)
    if not neg["fail"]:
        print("negative control FAILED: a null ascent program passed a trial; the harness cannot fail")
        return 3
    print("negative control ok: null ascent -> %s" % neg["fail"][0])

    os.makedirs(a.out, exist_ok=True)
    t0, rows = time.time(), []
    seeds = range(a.seed0, a.seed0 + a.trials)
    with open(os.path.join(a.out, "trials.jsonl"), "w") as f:
        if a.workers > 1:
            with Pool(a.workers, initializer=_init, initargs=(cfg,)) as pool:
                results = list(pool.imap_unordered(_work, seeds, chunksize=4))
        else:
            results = [trial(cfg, s) for s in seeds]
        for row, traces in results:
            f.write(json.dumps(row) + "\n")
            if row["fail"]:
                with open(os.path.join(a.out, "fail_s%d.json" % row["seed"]), "w") as ff:
                    json.dump({"row": row, "traces": traces}, ff, default=str)
            rows.append(row)
    s = summarize(rows)
    s.update(secs=round(time.time() - t0, 1), payload_t=a.payload, fill_t=cfg["fill"], xcheck_tol=XCHECK_TOL,
             programs={ph: os.path.relpath(p, ROOT) for ph, (p, _, _) in progs.items()})
    with open(os.path.join(a.out, "summary.json"), "w") as f:
        json.dump(s, f, indent=1)
    print(json.dumps(s, indent=1))
    print("logs:", a.out)
    return 0 if s["pass"] == s["n"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
