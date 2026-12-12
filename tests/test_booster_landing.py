"""booster_landing: VM legality, nominal standalone, 200+ seeded dispersions, stage-sep fuel sweep.
Run: python3 -m tests.test_booster_landing   (add --sweep-only to just print the reserve sweep)
"""
import os
import random
import sys

from sim.landing import DEFAULT_S1, load_step, run_booster_landing
from sr import vmcheck

PATH = os.path.join(os.path.dirname(__file__), "..", "gnc", "booster_landing.py")
SRC = open(PATH).read()
STEP = load_step(PATH)
CAP = DEFAULT_S1["prop_capacity_t"]
OPS_HEADROOM = 2500  # vmcheck op count is an estimate; keep real margin under the 4000 ops/step budget


def vm_step():
    """Step wrapper that runs through the VM checker (op budget + mem limit enforced)."""
    peak = [0]

    def f(telem, mem):
        out = vmcheck.run(SRC, "step", telem, mem)
        peak[0] = max(peak[0], vmcheck.last_ops)
        return out
    return f, peak


def rate(runs):
    return sum(r["success"] for r in runs) / len(runs)


def sweep(force=None, fracs=None):
    """Lowest stage-sep fuel fraction that lands nominally, per site."""
    rows = []
    for ff in fracs or [i / 1000 for i in range(5, 151, 5)]:
        r = run_booster_landing(STEP, fuel_fraction=ff, mem={"force": force} if force else {})
        rows.append((ff, r["success"], r["reason"]))
    return rows


def main():
    assert vmcheck.check(SRC, "step") == [], vmcheck.check(SRC, "step")

    # nominal standalone stand state (62 km, 95 km, +380 m/s, v_rot+1550), full tank, through the VM
    f, peak = vm_step()
    r = run_booster_landing(f)
    print("nominal full tank:", r["reason"], {k: round(v, 2) for k, v in r["final"].items()}, "peak ops", peak[0])
    assert r["success"], r["reason"]
    assert peak[0] <= OPS_HEADROOM, peak[0]

    # realistic separation reserves through the VM: RTLS at 15 %, ASDS at 3 % / 2 %
    for ff, want in [(0.15, "landed_rtls"), (0.03, "landed_asds"), (0.02, "landed_asds")]:
        f, peak = vm_step()
        r = run_booster_landing(f, fuel_fraction=ff)
        print(f"fuel {ff:.0%}:", r["reason"], "pad/dr", round(r["final"]["downrange_m"]), "peak ops", peak[0])
        assert r["reason"] == want, r["reason"]
        assert peak[0] <= OPS_HEADROOM, peak[0]

    # >= 200 seeded dispersions (atm/thrust per spec + initial-state scatter) per case
    for ff, site, need in [(1.0, None, 0.99), (0.15, None, 0.99), (0.12, None, 0.99), (0.12, "rtls", 0.97), (0.03, None, 0.99),
                           (0.025, None, 0.99)]:
        runs = []
        for seed in range(200):
            rng = random.Random(1000 + seed)
            init = {"alt_m": 62000 + rng.uniform(-3000, 3000), "downrange_m": 95000 + rng.uniform(-5000, 5000),
                    "v_r": 380 + rng.uniform(-40, 40), "v_t_rel": 1550 + rng.uniform(-80, 80)}
            runs.append(run_booster_landing(STEP, seed=seed, fuel_fraction=ff,
                                            mem={"force": site} if site else {}, **init))
        fails = {}
        for x in runs:
            if not x["success"]:
                fails[x["reason"]] = fails.get(x["reason"], 0) + 1
        print(f"dispersions fuel={ff:.1%} site={site or 'auto'}: {rate(runs):.1%} success, fails {fails}")
        assert rate(runs) >= need

    # non-reusable stage refuses cleanly
    assert run_booster_landing(STEP, vehicle={"reusable": False})["reason"] == "stage1_not_reusable"

    for site in ("asds", "rtls"):
        ok = [ff for ff, s, _ in sweep(site) if s]
        print(f"min reserve {site}: {min(ok):.1%} of {CAP:.0f} t = {min(ok) * CAP:.1f} t" if ok else f"{site}: none")
    print("OK")


if __name__ == "__main__":
    if "--sweep-only" in sys.argv:
        for site in ("asds", "rtls", None):
            print(site, [(ff, s) for ff, s, _ in sweep(site)])
    else:
        main()
