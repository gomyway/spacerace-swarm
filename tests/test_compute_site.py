"""python3 -m tests.test_compute_site  — 400-tick site runs over every hazard scenario + random seeds."""
import os
import random

from sim.site import SCENARIOS, run_site
from sr import vmcheck

SRC = open(os.path.join(os.path.dirname(__file__), "..", "gnc", "compute_site.py")).read()
SEEDS = [42, 1, 2, 3] + [random.Random(7).randrange(1 << 30) for _ in range(4)]


def test_grammar():
    assert vmcheck.check(SRC, "step_site") == [], vmcheck.check(SRC, "step_site")


def test_missing_keys():
    rng = random.Random(0)
    full = run_site(SRC, "cme_storm", 3, 0)["trace"]  # just to make sure sim runs
    assert full
    cases = [{}, {"sel_latched": None, "bus_temp_k": None, "battery_kwh": None, "health": None},
             {"bus_temp_k": 200.0}, {"bus_temp_k": 400.0, "flare_active": True},
             {"in_conjunction": True, "collision_risk_pct": 9.0}, {"sel_latched": True}]
    keys = ["bus_temp_k", "battery_kwh", "battery_cap_kwh", "solar_gen_kw", "heat_reject_kw",
            "ambient_temp_k", "env_temp_k", "health", "edac_seu_count", "cme_eta_ticks",
            "ticks_to_lighting_change", "full_duty_draw_kw", "heat_gen_kw", "collision_risk_pct"]
    for _ in range(200):
        cases.append({k: rng.choice([None, rng.uniform(-50, 500)]) for k in keys if rng.random() < 0.5})
    for t in cases:
        out = vmcheck.run(SRC, "step_site", t, {})
        assert 0.0 <= out["duty_cycle"] <= 1.5 and 0.0 <= out.get("heater_kw", 0.0) <= 150.0, (t, out)


def test_scenarios():
    rows, fails = [], []
    for sc in SCENARIOS:
        for seed in SEEDS:
            r = run_site(SRC, sc, 400, seed)
            s = r["stats"]
            rows.append((sc, seed, s))
            if not r["success"]:
                fails.append((sc, seed, r["reason"]))
            assert not s["vm_errors"], (sc, seed, s["vm_errors"][:3])
            assert s["max_ops"] < vmcheck.SITE_OPS, (sc, seed, s["max_ops"])
            assert s["mem_bytes"] < vmcheck.SITE_MEM
            assert 238.0 <= s["tmin"] and s["tmax"] <= 345.0, (sc, seed, s["tmin"], s["tmax"])
            assert s["min_batt_pct"] > 5.0, (sc, seed, s["min_batt_pct"])
    print(f"{'scenario':22s} duty  PFLOPs  Tmin   Tmax   batt%min health_min ops")
    for sc in SCENARIOS:
        ss = [s for c, _, s in rows if c == sc]
        n = len(ss)
        print(f"{sc:22s} {sum(s['avg_delivered_duty'] for s in ss) / n:.3f} "
              f"{sum(s['avg_pflops'] for s in ss) / n:6.2f} {min(s['tmin'] for s in ss):6.1f} "
              f"{max(s['tmax'] for s in ss):6.1f} {min(s['min_batt_pct'] for s in ss):7.1f} "
              f"{min(s['min_health'] for s in ss):9.3f} {max(s['max_ops'] for s in ss)}")
    print("failures (wreck/out of band):", fails or "none")
    assert not fails, fails


if __name__ == "__main__":
    test_grammar()
    test_missing_keys()
    test_scenarios()
    print("OK")
