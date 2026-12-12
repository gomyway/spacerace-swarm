"""Per-tick surrogate of a solar_power_transmitter (SPT) satellite running `step_site` (docs/beam_sat.md).
Adapted from spacerace/sim/site.py: 8 substeps/tick, Stefan-Boltzmann bus, battery, scripted hazards,
plus a coolant-loop leak and beamed-energy accounting (docs/physics.md §5).

run_beam(source, scenario="nominal", ticks=400, seed=None, assembly=None) -> dict
  {"success", "reason", "trace", "final", "stats": {"avg_mwh", "avg_delivered", ...}}

Scenarios: nominal | cme_storm | high_heat | kessler_debris | orbital_conjunction | coolant_leak | cold.
Hazard semantics are our guess at the server's, tuned to be at least as harsh.
"""
import random

from spacerace import vmcheck

TICK_H = 8.64
SUB = 8
DT_H = TICK_H / SUB
SCENARIOS = ("nominal", "cme_storm", "high_heat", "kessler_debris", "orbital_conjunction", "coolant_leak", "cold")

# Blueprint ancientscience-beam-1: frame_orbital + 2x solar_power_transmitter + 2x radiator + 1x solar_array
# = 3.0 + 7.6 + 2.0 + 0.85 = 13.45 t (catalog.json).
BEAM_ASSEMBLY = {
    "n_spt": 2, "spt_kw": 420.0, "coupling": 0.62,       # LEO coupling, physics.md §5
    "beam_eff": 1.0,     # ponytail: set 0.82 (catalog processes.physics.power_beam_efficiency) if it applies
    "spt_feeds_bus": False,  # worst case: SPT power all goes to the beam, bus lives on the ROSA
    "solar_kw": 120.0, "battery_kwh": 50.0 + 2 * 60.0,   # frame + SPT storage, no battery_bank
    "rad_cap_kw": 6.0 + 2 * 36.0 + 2 * 180.0,
    "base_draw_kw": 4.0 + 2 * 1.5, "spt_draw_kw": 2 * 12.0,
    "base_heat_kw": 3.0 + 4.0, "spt_heat_kw": 2 * 68.0,
    "m_proxy_t": 13.45, "heat_cap_kwh_per_k": 30.0,     # ponytail: thermal mass is a guess, calibrate vs HITL
    "sunlit_frac": 0.66, "solar_abs_kw": 8.0,
}
LOOP_NOM = 250.0


def beam_factor(t):
    """Thermal throttle 345..410 K (physics.md §5)."""
    if t <= 345.0:
        return 1.0
    return max(0.0, (410.0 - t) / 65.0)


def _schedule(scenario, ticks, rng):
    env, storms, conj = [], set(), {}
    if scenario == "cme_storm":
        t = rng.randint(15, 40)
        while t < ticks:
            storms.add(t)
            t += rng.randint(35, 80)
    elif rng.random() < 0.5:
        storms.add(rng.randint(50, ticks - 10))
    every = 25 if scenario == "orbital_conjunction" else 120
    t = rng.randint(10, every)
    while t < ticks:
        conj[t] = rng.choice([0.02, 0.1, 0.4, 1.5, 3.0, 8.0])
        t += rng.randint(every // 2, every * 3 // 2)
    for k in range(ticks):
        sink = rng.uniform(245.0, 265.0) * 0.66 + 195.0 * 0.34
        e = {"sun": BEAM_ASSEMBLY["sunlit_frac"], "flux": rng.uniform(0.97, 1.03), "sink": sink,
             "env": sink + 10.0, "ttl": 999}
        if scenario == "high_heat":
            hot = rng.uniform(285.0, 310.0)
            e.update(sink=hot, env=hot + 30.0, flux=rng.uniform(1.0, 1.1))
        elif scenario == "cold":  # long umbra-heavy stretch: deep sink, little sun
            e.update(sun=0.35, sink=195.0, env=200.0, ttl=3)
        env.append(e)
    return env, storms, conj


def run_beam(source, scenario="nominal", ticks=400, seed=None, assembly=None):
    a = dict(BEAM_ASSEMBLY, **(assembly or {}))
    rng = random.Random(seed if seed != None else 42)
    env, storms, conj = _schedule(scenario, ticks, rng)
    debris = scenario == "kessler_debris"
    leak_at = rng.randint(20, 80) if scenario == "coolant_leak" else -1
    leak_loop = rng.choice(["a", "b"])

    T = 230.0 if scenario == "cold" else 290.0
    batt = a["battery_kwh"] * 0.8
    health, seu, sel = 1.0, 0, False
    fault, anomaly = False, ""
    flare_left, cme_eta = 0, -1
    risk, in_conj, evaded, conj_close = 0.02, False, False, -1
    p = {"a": LOOP_NOM, "b": LOOP_NOM}
    mem, latched = {}, {"duty_cycle": 1.0, "coolant_loop": "dual"}
    last = {"pr": 1.0, "tr": 1.0}
    trace, vm_errors, max_ops = [], [], 0
    mwh_sum = dsum = 0.0
    reason = ""
    tmin = tmax = T
    full_spt = a["n_spt"] * a["spt_kw"]

    for k in range(ticks):
        e = env[k]
        if k + 6 in storms:
            cme_eta = 6
        if cme_eta > 0:
            cme_eta -= 1
            if cme_eta == 0:
                flare_left, cme_eta = rng.randint(3, 5), -1
        if k in conj:
            in_conj, evaded, conj_close = True, False, k + 3
            risk = conj[k] * rng.uniform(0.5, 1.0)
        if in_conj and not evaded:
            risk = min(risk * 1.3, 20.0)
        if leak_at >= 0 and k >= leak_at:
            p[leak_loop] = max(0.0, p[leak_loop] - 18.0)
            fault, anomaly = True, "COOLANT_LEAK_" + leak_loop.upper()
        spt_gen = full_spt * e["sun"] * e["flux"]
        solar = a["solar_kw"] * e["sun"] * e["flux"] + (spt_gen if a["spt_feeds_bus"] else 0.0)

        telem = {
            "tick": k, "node_id": "leo_return", "in_transit": False,
            "solar_flux": e["flux"] * e["sun"], "ticks_to_lighting_change": e["ttl"],
            "env_temp_k": e["env"], "ambient_temp_k": e["sink"], "bus_temp_k": T,
            "solar_gen_kw": solar, "nuclear_gen_kw": 0.0, "base_draw_kw": a["base_draw_kw"],
            "recipe_energy_mult": 1.0, "full_duty_draw_kw": a["spt_draw_kw"], "heat_gen_kw": a["spt_heat_kw"],
            "heat_reject_kw": a["rad_cap_kw"], "battery_kwh": batt, "battery_cap_kwh": a["battery_kwh"],
            "battery_pct": 100.0 * batt / a["battery_kwh"], "last_power_ratio": last["pr"],
            "last_thermal_ratio": last["tr"], "heater_kw_cmd": latched.get("heater_kw", 0.0),
            "coolant_loop_cmd": latched.get("coolant_loop", "dual"), "loop_a_kpa": p["a"], "loop_b_kpa": p["b"],
            "edac_seu_count": seu, "sel_latched": sel, "health": health,
            "flare_active": flare_left > 0, "cme_eta_ticks": cme_eta, "in_conjunction": in_conj,
            "has_active_fault": fault, "anomaly_code": anomaly, "orbital_debris_t": 60.0 if debris else 2.0,
            "collision_risk_pct": risk if in_conj else (30.0 if debris else 8.5),
            "repair_parts_needed_t": 0.0, "solar_dust_coat": 0.0, "public_beacon": "",
        }
        try:
            cmd = vmcheck.run(source, "step_site", dict(telem), mem)
            max_ops = max(max_ops, vmcheck.last_ops)
            if not isinstance(cmd, dict):
                raise vmcheck.VmError("step_site must return a dict")
            vm_ok = True
        except vmcheck.VmError as ex:
            vm_errors.append((k, str(ex)))
            cmd, vm_ok = {}, False
        power_cycle = bool(cmd.get("avionics_power_cycle", False))
        if sel and power_cycle:
            sel, act = False, dict(latched, duty_cycle=0.0)
        elif sel or not vm_ok:
            act = dict(latched, duty_cycle=1.5)  # latched at full draw, nothing beamed
        else:
            act = dict(latched, **cmd)
            latched = act
        duty = max(0.0, min(1.5, float(act.get("duty_cycle", 0.0)))) if act.get("enabled", True) else 0.0
        heater = max(0.0, min(150.0, float(act.get("heater_kw", 0.0))))
        repair = bool(act.get("auto_repair", False))
        repair_kw = max(10.0, float(act.get("repair_kw", 15.0))) if repair else 0.0
        loop = act.get("coolant_loop", "dual")
        loop = {0: "stowed", 1: "loop_a", 2: "loop_b", 3: "dual"}.get(loop, loop)
        crashed = sel or not vm_ok or (power_cycle and duty == 0.0)
        extra_kwh = 0.0
        if cmd.get("edac_scrub", False):
            seu, extra_kwh = 0, extra_kwh + 5.0
        if cmd.get("evade_conjunction", False):
            extra_kwh += 40.0
            duty = min(duty, 0.5)
            if in_conj:
                evaded, risk = True, 0.01

        # coolant: each loop carries half the radiator; a single healthy loop runs at 75 %.
        # Pumping a leaking loop vents coolant: health loss + no rejection from it.
        used = {"dual": ["a", "b"], "loop_a": ["a"], "loop_b": ["b"]}.get(loop, [])
        rad_frac = sum(min(1.0, p[x] / LOOP_NOM) for x in used) * (0.5 if len(used) == 2 else 0.75)
        leaking_used = any(p[x] < 200.0 for x in used)
        heat_spt = a["spt_heat_kw"] * (duty if duty <= 1.0 else duty * duty)

        delivered = 0.0
        pr_sum = tr_sum = 0.0
        for s in range(SUB):
            load = a["base_draw_kw"] + duty * a["spt_draw_kw"] + heater + repair_kw + extra_kwh / TICK_H
            derate = 1.0
            if T < 238.0:
                d = 238.0 - T
                derate = 1.0 / (1.0 + 0.22 * d + 0.045 * d * d)
            cap = a["battery_kwh"] * derate
            batt = min(batt, cap)
            net = solar - load
            ratio = 1.0
            if net < 0 and batt + net * DT_H < 0:
                ratio = max(0.0, (solar + batt / DT_H) / load)
                batt = 0.0
            else:
                batt = min(cap, batt + net * DT_H)
            q_in = (a["base_heat_kw"] + ratio * (heat_spt + heater + repair_kw)
                    + a["solar_abs_kw"] * e["sun"] * e["flux"])
            louver = min(1.0, max(0.045, (T - 268.0) / 18.0))
            q_rad = a["rad_cap_kw"] * rad_frac * louver * (T ** 4 - e["sink"] ** 4) / 9.190e9
            q_mli = (0.011 + 0.00075 * a["m_proxy_t"]) * (T - e["env"])
            T += (q_in - q_rad - q_mli) * DT_H / a["heat_cap_kwh_per_k"]
            tmin, tmax = min(tmin, T), max(tmax, T)
            if not crashed:
                delivered += duty * ratio * beam_factor(T) / SUB
            if T > 395.0:
                health -= 0.28 / SUB
            if T < 218.0:
                health -= 0.05 / SUB
            pr_sum += ratio
            tr_sum += min(1.0, q_rad / max(1.0, q_in))
        last = {"pr": pr_sum / SUB, "tr": tr_sum / SUB}

        flare = flare_left > 0
        seu += sum(1 for _ in range(30 if flare else 2) if rng.random() < (0.5 if flare else 0.3))
        if seu > 40:
            health -= 0.002 * (seu - 40)
        p_sel = 0.002 + (0.25 * min(1.0, duty) if flare else 0.0) + (0.05 if seu > 40 else 0.0)
        if not sel and rng.random() < p_sel:
            sel = True
        if sel:
            health -= 0.03
        if flare:
            health -= 0.03 * max(0.0, duty - 0.25)
            flare_left -= 1
        if leaking_used:
            health -= 0.02
        if duty > 1.0:
            health -= 5.5e-5 * (duty ** 2.6 - 1.0)  # overdrive wear (catalog processes.physics)
        if rng.random() < (0.15 if debris else 0.005):
            health -= rng.uniform(0.03, 0.12)
            fault, anomaly = True, "MMOD_HIT"
        if repair:
            health = min(1.0, health + 0.05)
            if health > 0.9 and not anomaly.startswith("COOLANT"):
                fault, anomaly = False, ""
        if in_conj and k >= conj_close:
            if not evaded and rng.random() < risk / 100.0:
                health -= 0.7
                fault, anomaly = True, "COLLISION"
            in_conj = False
        if debris and rng.random() < 0.003:
            health -= 0.2
            fault, anomaly = True, "DEBRIS_STRIKE"

        mwh = full_spt * e["sun"] * e["flux"] * a["coupling"] * a["beam_eff"] * delivered * TICK_H / 1000.0
        mwh_sum += mwh
        dsum += delivered
        trace.append({"tick": k, "T": round(T, 2), "batt_pct": round(100 * batt / a["battery_kwh"], 2),
                      "duty": duty, "delivered": round(delivered, 4), "mwh": round(mwh, 4), "loop": loop,
                      "heater_kw": heater, "health": round(health, 4), "sel": sel, "seu": seu,
                      "flare": flare, "vm_ok": vm_ok})
        if health <= 0.05:
            reason = "wreck at tick %d (%s)" % (k, anomaly or "health")
            break

    n = len(trace)
    return {
        "success": not reason and not vm_errors and 218.0 <= tmin and tmax <= 395.0,
        "reason": reason or ("%d VM errors" % len(vm_errors) if vm_errors else "ok"),
        "trace": trace,
        "final": {"T": T, "batt_kwh": batt, "health": health, "tick": n},
        "stats": {"avg_mwh": mwh_sum / max(1, n), "avg_delivered": dsum / max(1, n),
                  "tmin": tmin, "tmax": tmax, "max_ops": max_ops, "vm_errors": vm_errors,
                  "min_batt_pct": min([t["batt_pct"] for t in trace] or [0]),
                  "min_health": min([t["health"] for t in trace] or [0]), "mem_bytes": len(repr(mem))},
    }
