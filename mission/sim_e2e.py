"""One end-to-end LOCAL mission simulation with complete logs. Spends $0.

Phases: ascent (12 t compute kit) -> booster landing from the real sep state ->
orbit ops (compute_site, 400 ticks) -> return reentry. Live weather is read once from the
free whoami endpoint (skipped if no token / --offline); no metered telemetry pulls.

  python3 -m mission.sim_e2e [--seed N] [--offline]   -> logs/e2e/<run>/*.jsonl + report.md
"""
import argparse, json, math, os, time

from sim.ascent import run_ascent, STARTER_LIFTER, WOOMERA
from sim.landing import run_booster_landing, load_step as load_landing
from sim.reentry import run_reentry, load_step as load_reentry
from sim.site import run_site

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAYLOAD_T, AZIMUTH, ORBIT_TICKS = 12.0, 90.0, 400
# Return capsule sized by the reentry agent: 12 t kit + frame/heatshield/thruster, chutes + retro.
CAPSULE = {"mass_t": 18.7, "diameter_m": 4.5, "ablator_mass_t": 0.3, "lift_to_drag": 0.3, "has_chutes": True,
           "max_thrust_kn": 480.0, "engine_count": 1, "isp_s": 450.0, "fuel_t": 0.8}
ENTRY_FPA = -4.0


def live_wind():
    tok = os.environ.get("SPACERACE_API_TOKEN")
    if not tok:
        return None, "no token"
    from sr.client import Client
    w = Client(tok).whoami()  # $0 endpoint
    wx = w["home_spaceport"]["weather"]
    return wx, "whoami tick %s" % w.get("tick")


def dump(path, rows):
    with open(path, "w") as f:
        for r in rows:
            f.write(json.dumps(r, default=str) + "\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--offline", action="store_true")
    a = ap.parse_args()
    out = os.path.join(ROOT, "logs", "e2e", time.strftime("%Y%m%d-%H%M%S"))
    os.makedirs(out)

    wx, src = (None, "offline") if a.offline else live_wind()
    shear = wx["wind_shear_ms"] if wx else 6.16
    res = {"seed": a.seed, "weather": wx, "weather_source": src, "wind_shear_ms": shear}

    # 1. ascent
    asc = run_ascent(open(os.path.join(ROOT, "gnc/ascent.py")).read(), STARTER_LIFTER, WOOMERA, AZIMUTH,
                     PAYLOAD_T, seed=a.seed, wind_shear_ms=shear, trace_every=1)
    dump(os.path.join(out, "ascent.jsonl"), asc["trace"])
    res["ascent"] = {"success": asc["success"], "reason": asc["reason"], "final": asc["final"]}

    # 2. booster landing from the actual separation state
    sep = (asc["final"].get("separations") or [None])[0]
    if sep:
        v_rot = asc["final"]["v_rot_ms"]
        land = run_booster_landing(load_landing(os.path.join(ROOT, "gnc/booster_landing.py")), seed=a.seed,
                                   alt_m=sep["alt_m"], downrange_m=sep["downrange_m"], v_r=sep["v_r"],
                                   v_t_rel=sep["v_t"] - v_rot, fuel_t=sep["fuel_t"])
        dump(os.path.join(out, "booster_landing.jsonl"), land["trace"])
        res["booster_landing"] = {"success": land["success"], "reason": land["reason"], "final": land["final"],
                                  "init": sep}
    else:
        res["booster_landing"] = {"success": False, "reason": "no stage separation"}

    # 3. orbit ops
    site = run_site(open(os.path.join(ROOT, "gnc/compute_site.py")).read(), "nominal", ORBIT_TICKS, a.seed)
    dump(os.path.join(out, "orbit_ops.jsonl"), site["trace"])
    res["orbit_ops"] = {k: site[k] for k in ("success", "reason", "final", "stats") if k in site}

    # 4. return
    ent = run_reentry(load_reentry(os.path.join(ROOT, "gnc/reentry.py")), CAPSULE, entry_fpa_deg=ENTRY_FPA, seed=a.seed)
    dump(os.path.join(out, "reentry.jsonl"), ent["trace"])
    res["reentry"] = {"success": ent["success"], "reason": ent["reason"], "final": ent["final"], "capsule": CAPSULE}

    json.dump(res, open(os.path.join(out, "summary.json"), "w"), indent=1, default=str)
    lines = ["# E2E mission sim (seed %d, local, $0)" % a.seed, "",
             "Weather: %s, wind shear %.2f m/s" % (src, shear), "",
             "| phase | result | reason | log rows |", "|---|---|---|---|"]
    for ph in ("ascent", "booster_landing", "orbit_ops", "reentry"):
        p = os.path.join(out, ph + ".jsonl")
        rows = sum(1 for _ in open(p)) if os.path.exists(p) else 0
        lines.append("| %s | %s | %s | %d |" % (ph, "PASS" if res[ph]["success"] else "FAIL", res[ph]["reason"], rows))
    open(os.path.join(out, "report.md"), "w").write("\n".join(lines) + "\n")
    print("\n".join(lines))
    print("\nlogs:", out)
    return 0 if all(res[p]["success"] for p in ("ascent", "booster_landing", "orbit_ops", "reentry")) else 1


if __name__ == "__main__":
    raise SystemExit(main())
