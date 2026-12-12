"""python3 -m tests.test_ascent [--full]  — ascent sim + gnc/ascent.py checks (plain asserts, exit 0 = pass).
--full: 200-seed Monte Carlo on every payload case (~2 min); default runs 200 seeds only on the mission payloads."""
import os
import random
import sys

from sim.ascent import run_ascent, load_step, STARTER_LIFTER, WOOMERA

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = open(os.path.join(ROOT, "gnc", "ascent.py")).read()
STEP = load_step(SRC)


def mc(payload_t, n, az=90.0, wmax=30.0):
    ok, fails, s1 = 0, {}, []
    for seed in range(n):
        w = random.Random(1000 + seed).uniform(0.0, wmax)  # live-like synoptic wind shear
        r = run_ascent(STEP, STARTER_LIFTER, WOOMERA, az, payload_t, seed=seed, wind_shear_ms=w, trace_every=0)
        ok += r["success"]
        if not r["success"]:
            fails[r["reason"]] = fails.get(r["reason"], 0) + 1
        s1.append(r["final"]["s1_fuel_at_sep_t"] or 0.0)
    return ok / n, fails, min(s1)


def main():
    full = "--full" in sys.argv

    # VM legality (+ per-step op budget on a real flight) when the checker exists
    try:
        from sr import vmcheck
    except ImportError:
        vmcheck = None
    if vmcheck:
        assert vmcheck.check(SRC, "step") == [], vmcheck.check(SRC, "step")
        peak = [0]

        def vm_step(telem, mem):
            out = vmcheck.run(SRC, "step", telem, mem)
            peak[0] = max(peak[0], vmcheck.last_ops)
            return out
        r = run_ascent(vm_step, payload_t=12.0, trace_every=0)
        assert r["success"], r["reason"]
        assert peak[0] < 4000, peak[0]
        print(f"vmcheck: OK, peak ~{peak[0]} ops/step")

    # nominal
    r = run_ascent(STEP, payload_t=12.0)
    f = r["final"]
    assert r["success"], (r["reason"], f)
    assert f["periapsis_m"] >= 145000.0 and f["e"] < 0.22
    assert f["s1_fuel_at_sep_t"] > 0.1  # booster landing needs > 0.1 t
    print(f"nominal 12 t: {f['periapsis_m']/1e3:.0f} x {f['apoapsis_m']/1e3:.0f} km at T+{f['t']:.0f}s, "
          f"maxQ {f['peak_q_pa']:.0f} Pa, peak {f['peak_g']:.1f} g, S1 fuel at sep {f['s1_fuel_at_sep_t']:.1f} t, "
          f"S2 left {f['remaining_fuel_t']:.1f} t")

    # sim sanity: refusing SECO never counts as orbit; out-of-corridor azimuth refused
    burn_forever = lambda telem, mem: {"throttle": 1.0, "pitch_deg": 90.0, "stage_sep": telem["stage_fuel_t"] <= 0}
    assert not run_ascent(burn_forever, payload_t=0.0, trace_every=0)["success"]
    assert run_ascent(STEP, azimuth_deg=200.0)["reason"] == "azimuth_outside_corridor"

    # Monte Carlo
    cases = [(0.0, 40), (2.0, 40), (5.0, 40), (10.0, 40), (12.0, 200), (13.5, 200), (24.5, 40)]
    if full:
        cases = [(p, 200) for p, _ in cases]
    print("payload_t  runs  success  min_S1_fuel_at_sep_t  failures")
    for p, n in cases:
        rate, fails, s1 = mc(p, n)
        print(f"{p:9.1f} {n:5d}  {rate:7.1%}  {s1:20.1f}  {fails}")
        assert rate == 1.0, (p, rate, fails)

    # azimuth corridor sweep at the mission payload
    for az in (-15.0, 0.0, 45.0, 90.0, 135.0, 185.0):
        r = run_ascent(STEP, azimuth_deg=az, payload_t=12.0, trace_every=0)
        assert r["success"], (az, r["reason"])
    print("azimuth sweep -15..185 @ 12 t: all reach orbit")
    print("PASS")


if __name__ == "__main__":
    main()
