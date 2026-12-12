"""python3 -m tests.test_reentry  -- reentry sim + gnc/reentry.py corridor sweep and dispersions."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from sim.reentry import V_CIRC, load_step, run_reentry  # noqa: E402
from sr import vmcheck  # noqa: E402

GNC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "gnc", "reentry.py")
NOMINAL_FPA = -4.0
NOMINAL_V = 1.03 * V_CIRC


def capsule(mass_t, chutes=True):
    # retro engine only fitted where chutes can't land the mass (thruster module: 480 kN, 450 s)
    retro = mass_t > 14.0 or not chutes
    return {"mass_t": mass_t, "diameter_m": 4.0, "ablator_mass_t": 0.6, "lift_to_drag": 0.3,
            "has_chutes": chutes, "max_thrust_kn": 480.0 if retro else 0.0, "isp_s": 450.0,
            "fuel_t": 1.5 if retro else 0.0}


# Recommended return capsule for the 12 t compute kit: 12 cargo + frame_orbital 3.0 + heatshield 1.2
# + thruster 1.4 + ablator 0.3 + fuel 0.8 = 18.7 t  (> 14 t chute limit -> chutes + retro)
RETURN_CAPSULE = {"mass_t": 18.7, "diameter_m": 4.5, "ablator_mass_t": 0.3, "lift_to_drag": 0.3,
                  "has_chutes": True, "max_thrust_kn": 480.0, "isp_s": 450.0, "fuel_t": 0.8}


def main():
    src = open(GNC).read()
    errs = vmcheck.check(src, "step")
    assert not errs, errs

    # VM op budget on a real trajectory (metered runner, every 40th step)
    fast = load_step(GNC)
    worst = [0]

    def metered(telem, mem):
        if int(telem["t"] * 2) % 40 == 0 or telem["alt_m"] < 300:
            out = vmcheck.run(src, "step", telem, mem)
            worst[0] = max(worst[0], vmcheck.last_ops)
            return out
        return fast(telem, mem)
    r = run_reentry(metered, capsule(20.0), NOMINAL_V, NOMINAL_FPA)
    assert r["success"], r["reason"]
    assert worst[0] < 4000, worst[0]

    # corridor sweep: fpa x speed x mass
    fpas = [-1.5 - 0.5 * i for i in range(14)]  # -1.5 .. -8.0
    speeds = [0.98, 1.0, 1.03, 1.05]
    masses = [2.0, 8.0, 14.0, 20.0]
    ok_fpa, worst_abl = [], 0.0
    for fpa in fpas:
        fails = []
        for vs in speeds:
            for m in masses:
                r = run_reentry(fast, capsule(m), vs * V_CIRC, fpa, keep_trace=False)
                worst_abl = max(worst_abl, r["final"]["ablator_used_t"])
                if not r["success"]:
                    fails.append((vs, m, r["reason"]))
        print("fpa %5.1f: %2d/16 ok %s" % (fpa, 16 - len(fails), fails[:2]))
        if not fails:
            ok_fpa.append(fpa)
    print("safe corridor (all speeds/masses): %.1f .. %.1f deg; worst ablator used %.3f t"
          % (max(ok_fpa), min(ok_fpa), worst_abl))
    for f in [-2.0, -3.0, -3.5, -4.0, -5.0, -6.0, -7.0]:
        assert f in ok_fpa, f
    assert worst_abl < 0.3

    # >= 200 seeded dispersions at the nominal: chute-only 8 t and the 18.7 t chute+retro return capsule
    for cap in (capsule(8.0), RETURN_CAPSULE):
        m = cap["mass_t"]
        n_ok, peak_g, peak_td = 0, 0.0, 0.0
        for seed in range(200):
            r = run_reentry(fast, cap, NOMINAL_V, NOMINAL_FPA, seed=seed, keep_trace=False)
            n_ok += r["success"]
            peak_g = max(peak_g, r["final"]["peak_g_load"])
            if r["success"]:
                peak_td = max(peak_td, r["final"]["v_surface_ms"])
        print("dispersions %4.1f t @ %.1f deg: %d/200 ok, max g %.2f, max touchdown %.2f m/s"
              % (m, NOMINAL_FPA, n_ok, peak_g, peak_td))
        assert n_ok == 200

    # no-chute powered landing and a skip-out sanity case
    assert run_reentry(fast, capsule(8.0, chutes=False), NOMINAL_V, NOMINAL_FPA)["success"]
    assert run_reentry(fast, capsule(8.0), 1.05 * V_CIRC, -1.5)["reason"] == "skip_out"
    print("test_reentry OK")


if __name__ == "__main__":
    main()
