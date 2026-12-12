"""One end-to-end LOCAL mission sim with full logs and VM op metering. Offline only: no network, $0.

Same phases and gates as scripts/sweep.py (ascent sim+sim_ref, booster landing, orbit ops, reentry), but every
flight program runs through spacerace.vmcheck.run, so per-step op/depth/mem budgets are enforced and the
12,000,000 ops/flight budget is checked. Defaults reproduce the paid stand run conditions (wind 6.16 m/s,
nominal, no payload) unless overridden.

  python3 scripts/sim_e2e.py [--seed N] [--wind 6.16] [--payload 0] [--scenario nominal]
-> data/e2e/<run>/{ascent,landing,orbit,reentry}.jsonl + summary.json; prints a phase table. Exit 0 iff all pass.
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sweep import PROGRAMS, ROOT, gate, load_programs, trial  # noqa: E402

FLIGHT_OPS_TOTAL = 12000000  # docs/flight-vm.md: ops/flight


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--seed", type=int, default=None, help="dispersion seed (default: nominal, as the stand run)")
    ap.add_argument("--wind", type=float, default=6.16)
    ap.add_argument("--payload", type=float, default=0.0)
    ap.add_argument("--azimuth", type=float, default=90.0)
    ap.add_argument("--scenario", default="nominal")
    ap.add_argument("--site-ticks", type=int, default=400)
    for ph in PROGRAMS:
        ap.add_argument("--" + ph, help="program path (default: newest in programs/)")
    ap.add_argument("--out", default=os.path.join(ROOT, "data", "e2e", time.strftime("%Y%m%d-%H%M%S")))
    a = ap.parse_args(argv)

    progs = load_programs({ph: getattr(a, ph) for ph in PROGRAMS})
    if "ascent" not in progs:
        print("no ascent program")
        return 2
    problems = gate(progs)
    if problems:
        print("VM gate FAILED:\n  " + "\n  ".join(problems))
        return 2
    cfg = {"progs": progs, "payload_t": a.payload, "azimuth": a.azimuth, "site_ticks": a.site_ticks, "fill": None}
    row, traces = trial(cfg, a.seed, meter=True, keep_traces=True, wind=a.wind, scenario=a.scenario)
    for ph, o in row.get("ops", {}).items():
        if ph != "site" and o["total"] > FLIGHT_OPS_TOTAL:
            row["fail"].append("%s_ops_total %d > %d" % (ph, o["total"], FLIGHT_OPS_TOTAL))

    os.makedirs(a.out, exist_ok=True)
    for ph, tr in traces.items():
        with open(os.path.join(a.out, ph + ".jsonl"), "w") as f:
            for r in tr:
                f.write(json.dumps(r, default=str) + "\n")
    row["programs"] = {ph: os.path.relpath(p, ROOT) for ph, (p, _, _) in progs.items()}
    with open(os.path.join(a.out, "summary.json"), "w") as f:
        json.dump(row, f, indent=1, default=str)

    print("# E2E mission sim (seed %s, wind %.2f m/s, payload %.1f t, scenario %s, offline)"
          % (a.seed, a.wind, a.payload, a.scenario))
    print("| phase | program | result | reason | max ops/step | log rows |\n|---|---|---|---|---|---|")
    for ph, key in (("ascent", "ascent"), ("landing", "landing"), ("site", "orbit"), ("reentry", "reentry")):
        r = row.get(key)
        prog = row["programs"].get(ph, "-")
        if r is None:
            why = next((s for s in row["skip"] if s.startswith(key)), "not run")
            print("| %s | %s | SKIP | %s | - | 0 |" % (key, prog, why))
            continue
        o = row.get("ops", {}).get(ph, {})
        print("| %s | %s | %s | %s | %s | %d |" % (key, prog, "PASS" if r["ok"] else "FAIL", r["reason"],
                                                  o.get("max", "-"), len(traces.get(key, []))))
    a_ = row.get("ascent", {})
    if a_:
        print("ascent: %.1f x %.1f km, Max-Q %.1f kPa, peak %.2f g, SECO T+%.1f, S2 left %.2f t, S1 sep fuel %.2f t"
              % (a_["peri_km"], a_["apo_km"], a_["peak_q_kpa"], a_["peak_g"], a_["seco_t"], a_["s2_left_t"],
                 a_["s1_sep_fuel_t"]))
    for x in row["fail"] + row["info"]:
        print("  -", x)
    print("logs:", a.out)
    return 0 if not row["fail"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
