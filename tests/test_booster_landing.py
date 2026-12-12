"""booster_landing_v1: VM legality + op budget, landings from real separation states and the stand standalone
state, in both twins (spacerace.sim.landing and the independent spacerace.sim_ref.landing).

python3 -m unittest discover -s tests -p test_booster_landing.py -v   (local sims only, no network, ~1 min)
"""
import math
import os
import random
import unittest

from spacerace import vm_lint, vmcheck
from spacerace.sim import landing as SIM
from spacerace.sim import ascent as ASC
from spacerace.sim_ref import landing as REF

ROOT = os.path.join(os.path.dirname(__file__), "..")
PATH = os.path.join(ROOT, "programs", "booster_landing_v1.py")
with open(PATH) as _fh:
    SRC = _fh.read()
STEP = SIM.load_step(PATH)
OPS_TARGET = 2500  # vmcheck ops are an estimate; keep real headroom under the 4000 ops/step flight budget
ASDS_MAX_M = 600000.0  # >= 80 km margin inside the 680 km ASDS window (physics.md 4.3)
V_ROT = 465.1 * math.cos(math.radians(SIM.WOOMERA["lat_deg"]))

# ALAN ascent (S1 reserve 8.5 %) separation, from spacerace-swarm logs/e2e/20261212-113754 summary.json (seed 1)
E2E_SEP = {"alt_m": 62547.7, "downrange_m": 86043.8, "v_r": 852.4, "v_t_rel": 2490.8 - V_ROT, "fuel_t": 34.0}


def vm_step():
    """Step wrapper that runs every call through the VM runner (op budget + mem limit enforced)."""
    peak = [0]

    def f(telem, mem):
        out = vmcheck.run(SRC, "step", telem, mem)
        peak[0] = max(peak[0], vmcheck.last_ops)
        return out
    return f, peak


def both(**kw):
    """Same start in both twins -> (sim result, ref result)."""
    return SIM.run_booster_landing(STEP, **kw), REF.run_booster_landing(STEP, **kw)


def scatter(base, rng):
    return dict(base, alt_m=base["alt_m"] + rng.uniform(-3000, 3000),
                downrange_m=base["downrange_m"] + rng.uniform(-5000, 5000),
                v_r=base["v_r"] + rng.uniform(-40, 40), v_t_rel=base["v_t_rel"] + rng.uniform(-80, 80))


def ascent_v1_sep(reserve_t):
    """MAIN's qualified ascent_v1 with the S1 separation test patched in memory to keep reserve_t."""
    with open(os.path.join(ROOT, "programs", "ascent_v1.py")) as fh:
        src = fh.read()
    src = src.replace("telem['stage_fuel_t'] <= 0.0", "telem['stage_fuel_t'] <= %r" % float(reserve_t))
    r = ASC.run_ascent(src, seed=1, wind_shear_ms=6.16)
    s = r["final"]["separations"][0]
    return r, {"alt_m": s["alt_m"], "downrange_m": s["downrange_m"], "v_r": s["v_r"],
               "v_t_rel": s["v_t"] - V_ROT, "fuel_t": s["fuel_t"]}


class BoosterLanding(unittest.TestCase):
    def test_vm_legal(self):
        self.assertEqual(vmcheck.check(SRC, "step"), [])
        self.assertEqual(vm_lint.lint(SRC), [])

    def test_vm_runner_ops(self):
        for name, kw, want in [("standalone full tank", {}, "landed_rtls"),
                               ("standalone 2.5 %", {"fuel_fraction": 0.025}, "landed_asds"),
                               ("e2e sep 34 t", E2E_SEP, "landed_asds")]:
            f, peak = vm_step()
            r = SIM.run_booster_landing(f, **kw)
            fin = r["final"]
            print("\n%s: %s dr %.0f km v %.2f m/s Q %.1f kPa g %.2f fuel %.1f t peak ops %d" % (
                name, r["reason"], fin["downrange_m"] / 1e3, fin["v_surface_ms"], fin["max_q_pa"] / 1e3,
                fin["max_g"], fin["fuel_t"], peak[0]))
            self.assertEqual(r["reason"], want, name)
            self.assertLessEqual(peak[0], OPS_TARGET, name)

    def test_real_sep_state_dispersions(self):
        """ALAN-ascent separation (34 t, ~62 km, ~86 km downrange): ASDS boostback keeps the barge <= 600 km."""
        for twin, mod, n in [("sim", SIM, 200), ("ref", REF, 50)]:
            runs = []
            for seed in range(n):
                kw = scatter(E2E_SEP, random.Random(1000 + seed))
                runs.append(mod.run_booster_landing(STEP, seed=seed, **kw))
            ok = [x for x in runs if x["reason"] == "landed_asds" and x["final"]["downrange_m"] <= ASDS_MAX_M]
            drs = [x["final"]["downrange_m"] / 1e3 for x in runs]
            print("\n%s e2e-sep dispersions: %d/%d landed_asds <= 600 km, dr %.0f-%.0f km, fails %s" % (
                twin, len(ok), n, min(drs), max(drs), sorted(set(x["reason"] for x in runs if x not in ok))))
            self.assertEqual(len(ok), n, twin)

    def test_standalone_dispersions(self):
        """Stand standalone start (62 km, 95 km, +380, v_rot+1550) at full tank and small reserves."""
        for ff in (1.0, 0.12, 0.025):
            runs = []
            for seed in range(200):
                kw = scatter({"alt_m": 62000.0, "downrange_m": 95000.0, "v_r": 380.0, "v_t_rel": 1550.0},
                             random.Random(1000 + seed))
                runs.append(SIM.run_booster_landing(STEP, seed=seed, fuel_fraction=ff, **kw))
            rate = sum(x["success"] for x in runs) / len(runs)
            print("\nstandalone fuel %.1f%%: %.1f%% success" % (ff * 100, rate * 100))
            self.assertGreaterEqual(rate, 0.99, ff)
        for kw in ({}, {"fuel_t": SIM.DEFAULT_S1["prop_capacity_t"] * 0.025}):
            a, b = both(**kw)
            self.assertTrue(a["success"] and b["success"], (a["reason"], b["reason"]))

    def test_ascent_v1_reserve(self):
        """MAIN's proven ascent_v1: today (0 t) there is nothing to recover; with a 30 t reserve it lands ASDS."""
        _, sep0 = ascent_v1_sep(0.0)
        self.assertEqual(SIM.run_booster_landing(STEP, **sep0)["reason"], "no_fuel_at_sep")
        asc, sep = ascent_v1_sep(30.0)
        self.assertEqual(asc["reason"], "orbit_achieved")
        for seed in range(8):
            a, b = both(seed=seed, **sep)
            for r in (a, b):
                self.assertEqual(r["reason"], "landed_asds")
                self.assertLessEqual(r["final"]["downrange_m"], ASDS_MAX_M)
        print("\nascent_v1 30 t reserve: S2 left %.1f t, booster %s at %.0f km" % (
            asc["final"]["remaining_fuel_t"], a["reason"], a["final"]["downrange_m"] / 1e3))

    def test_not_reusable(self):
        self.assertEqual(SIM.run_booster_landing(STEP, vehicle={"reusable": False})["reason"], "stage1_not_reusable")


if __name__ == "__main__":
    unittest.main()
