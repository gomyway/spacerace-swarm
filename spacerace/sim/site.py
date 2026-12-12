"""Per-tick surrogate of an orbiting compute assembly running `step_site` (docs/physics.md §5,
docs/flight-vm.md §3). 8 substeps/tick, Stefan-Boltzmann bus, battery, solar, scripted hazards.

run_site(source, scenario="nominal", ticks=400, seed=None, assembly=None) -> dict
  {"success", "reason", "trace": [...per tick...], "final": {...}, "stats": {...}}

Scenarios: nominal | lunar_night | cme_storm | high_heat | kessler_debris | orbital_conjunction | coolant_leak.
Hazard semantics below are our guess at the server's, tuned to be at least as harsh.
"""
import math
import random

from spacerace import vmcheck

TICK_H = 8.64
SUB = 8
DT_H = TICK_H / SUB
SCENARIOS = ("nominal", "lunar_night", "cme_storm", "high_heat", "kessler_debris", "orbital_conjunction",
             "coolant_leak")
# coolant_loop command values (flight-vm.md section 3): 0|1|2|3 or stowed|loop_a|loop_b|dual
LOOPS = {0: "stowed", 1: "loop_a", 2: "loop_b", 3: "dual"}
LOOP_NOM_KPA, LEAK_KPA_TICK = 250.0, 15.6  # leak rate from the live Loop-A alert on lifter-2; nominal is a guess

# Default assembly: 1 compute cluster, 3x120 kW ROSA, 2x850 kWh Li-S, 2x180 kW radiator (catalog.json).
DEFAULT_ASSEMBLY = {
    "solar_kw": 360.0, "battery_kwh": 1700.0, "rad_cap_kw": 384.0,  # 2x180 radiator + 24 on cluster
    "base_draw_kw": 3.0 + 3.0, "base_heat_kw": 4.0 * 3 + 2.0 * 2,  # radiator pumps+avionics; arrays+batteries heat
    "compute_kw": 180.0, "compute_heat_kw": 176.0, "pflops": 4.5,
    "m_proxy_t": 11.1, "heat_cap_kwh_per_k": 30.0,  # ponytail: thermal mass is a guess, calibrate vs HITL
    "sunlit_frac": 0.66, "solar_abs_kw": 8.0,
}


def junction(t):
    if 218.0 <= t <= 335.0:
        return 1.0
    if 335.0 < t < 385.0:
        return (385.0 - t) / 50.0
    return 0.0


def _schedule(scenario, ticks, rng):
    """Pre-roll per-tick environment + scripted events."""
    env = []
    storms, conj = set(), {}
    if scenario == "cme_storm":
        t = rng.randint(15, 40)
        while t < ticks:
            storms.add(t)
            t += rng.randint(35, 80)
    elif rng.random() < 0.5 and ticks >= 60:  # short runs (< 60 ticks) get no random storm
        storms.add(rng.randint(50, ticks - 10))
    every = 25 if scenario == "orbital_conjunction" else 120
    t = rng.randint(10, every)
    while t < ticks:
        # risk in %: mostly harmless, some need evasion
        conj[t] = rng.choice([0.02, 0.1, 0.4, 1.5, 3.0, 8.0])
        t += rng.randint(every // 2, every * 3 // 2)
    for k in range(ticks):
        sink = rng.uniform(245.0, 265.0) * 0.66 + 195.0 * 0.34  # orbit-averaged LEO sink
        e = {"sun": DEFAULT_ASSEMBLY["sunlit_frac"], "flux": rng.uniform(0.97, 1.03), "sink": sink,
             "env": sink + 10.0, "ttl": 999}
        if scenario == "lunar_night":
            ph = k % 60  # ponytail: 60-tick day with 14-tick night, a real lunar night (41 ticks) needs more battery
            if 30 <= ph < 44:
                e.update(sun=0.0, sink=100.0, env=100.0, ttl=44 - ph)
            else:
                e.update(sun=1.0, sink=250.0, env=280.0, ttl=(30 - ph) % 60)
        elif scenario == "high_heat":
            hot = rng.uniform(285.0, 310.0)
            e.update(sink=hot, env=hot + 30.0, flux=rng.uniform(1.0, 1.1))
        env.append(e)
    return env, storms, conj


def run_site(source, scenario="nominal", ticks=400, seed=None, assembly=None):
    a = dict(DEFAULT_ASSEMBLY, **(assembly or {}))
    rng = random.Random(seed if seed != None else 42)
    env, storms, conj = _schedule(scenario, ticks, rng)
    debris = scenario == "kessler_debris"
    leak_at = rng.randint(5, max(5, ticks // 3)) if scenario == "coolant_leak" else ticks
    pa = pb = LOOP_NOM_KPA

    T = 290.0
    batt = a["battery_kwh"] * 0.8
    health = 1.0
    seu = 0
    sel = False
    fault, anomaly = False, ""
    flare_left, cme_eta = 0, -1
    risk, in_conj, evaded = 0.02, False, False
    conj_close = -1
    mem = {}
    latched = {"duty_cycle": 1.0}
    last = {"solar": 0.0, "pr": 1.0, "tr": 1.0, "rej": 0.0}
    trace, vm_errors, max_ops = [], [], 0
    pflop_ticks = duty_sum = 0.0
    reason = ""
    tmin, tmax = T, T

    for k in range(ticks):
        e = env[k]
        loop = LOOPS.get(latched.get("coolant_loop", "dual"), latched.get("coolant_loop", "dual"))
        # --- scripted hazards (start of tick) ---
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
            risk = min(risk * 1.3, 20.0)  # risk grows toward TCA
        debris_t = 60.0 if debris else 2.0
        base_risk = 0.3 if debris else 0.01

        telem = {
            "tick": k, "node_id": "leo_ring", "in_transit": False,
            "solar_flux": e["flux"] * e["sun"], "ticks_to_lighting_change": e["ttl"],
            "env_temp_k": e["env"], "ambient_temp_k": e["sink"], "bus_temp_k": T,
            "solar_gen_kw": a["solar_kw"] * e["sun"] * e["flux"], "nuclear_gen_kw": 0.0,
            "base_draw_kw": a["base_draw_kw"], "recipe_energy_mult": 1.0,
            "full_duty_draw_kw": a["compute_kw"], "heat_gen_kw": a["compute_heat_kw"],
            "heat_reject_kw": a["rad_cap_kw"], "battery_kwh": batt, "battery_cap_kwh": a["battery_kwh"],
            "battery_pct": 100.0 * batt / a["battery_kwh"], "last_power_ratio": last["pr"],
            "last_thermal_ratio": last["tr"], "heater_kw_cmd": latched.get("heater_kw", 0.0),
            "coolant_loop_cmd": loop, "loop_a_kpa": round(pa, 1), "loop_b_kpa": round(pb, 1), "edac_seu_count": seu, "sel_latched": sel, "health": health,
            "flare_active": flare_left > 0, "cme_eta_ticks": cme_eta, "in_conjunction": in_conj,
            "has_active_fault": fault, "anomaly_code": anomaly, "orbital_debris_t": debris_t,
            "collision_risk_pct": risk if in_conj else base_risk, "repair_parts_needed_t": 0.0,
            "solar_dust_coat": 0.0, "public_beacon": "",
        }
        # --- run the VM ---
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
            sel, act = False, {"duty_cycle": 0.0}  # reboot tick: compute offline
        elif sel or not vm_ok:
            act = dict(latched, duty_cycle=1.5)  # latched at full power draw, nothing computed
        else:
            act = dict(latched, **cmd)
            latched = act
        duty = max(0.0, min(1.5, float(act.get("duty_cycle", 0.0)))) if act.get("enabled", True) else 0.0
        heater = max(0.0, min(150.0, float(act.get("heater_kw", 0.0))))
        repair = bool(act.get("auto_repair", False))
        repair_kw = max(10.0, float(act.get("repair_kw", 15.0))) if repair else 0.0
        scrub = bool(cmd.get("edac_scrub", False))
        evade = bool(cmd.get("evade_conjunction", False))
        crashed = sel or not vm_ok or (power_cycle and duty == 0.0)
        loop = LOOPS.get(act.get("coolant_loop", "dual"), act.get("coolant_loop", "dual"))
        use_a, use_b = loop in ("loop_a", "dual"), loop in ("loop_b", "dual")
        if k >= leak_at and use_a:  # a pumped leaking loop keeps losing coolant; an isolated one holds
            pa = max(0.0, pa - LEAK_KPA_TICK)
        # ponytail: cooling split is a guess (one loop carries 75% of radiator capacity), calibrate vs a stand run
        ea, eb = min(1.0, pa / 180.0) * use_a, min(1.0, pb / 180.0) * use_b
        rad_cap = a["rad_cap_kw"] * min(1.0, 0.75 * (ea + eb))

        extra_kwh = 0.0
        if scrub:
            seu, extra_kwh = 0, extra_kwh + 5.0
        if evade:
            extra_kwh += 40.0
            duty = min(duty, 0.5)  # attitude slew
            if in_conj:
                evaded, risk = True, 0.01

        # --- 8 substeps of power + thermal ---
        solar_sum = pr_sum = tr_sum = rej_sum = 0.0
        delivered = 0.0
        for s in range(SUB):
            gen = a["solar_kw"] * e["sun"] * e["flux"]
            load = a["base_draw_kw"] + duty * a["compute_kw"] + heater + repair_kw + extra_kwh / TICK_H
            derate = 1.0
            if T < 238.0:
                d = 238.0 - T
                derate = 1.0 / (1.0 + 0.22 * d + 0.045 * d * d)
            cap = a["battery_kwh"] * derate
            batt = min(batt, cap)
            net = gen - load
            ratio = 1.0
            if net < 0 and batt + net * DT_H < 0:  # brownout
                avail = gen + batt / DT_H
                ratio = max(0.0, avail / load)
                batt = 0.0
            else:
                batt = min(cap, batt + net * DT_H)
            q_in = (a["base_heat_kw"] + ratio * (duty * a["compute_heat_kw"] + heater + repair_kw)
                    + a["solar_abs_kw"] * e["sun"] * e["flux"])
            louver = min(1.0, max(0.045, (T - 268.0) / 18.0))
            q_rad = rad_cap * louver * (T ** 4 - e["sink"] ** 4) / 9.190e9
            q_mli = (0.011 + 0.00075 * a["m_proxy_t"]) * (T - e["env"])
            T += (q_in - q_rad - q_mli) * DT_H / a["heat_cap_kwh_per_k"]
            tmin, tmax = min(tmin, T), max(tmax, T)
            j = junction(T)
            if not crashed:
                delivered += duty * ratio * j / SUB
            if T > 395.0:
                health -= 0.28 / SUB
            if T < 218.0:
                health -= 0.05 / SUB
            solar_sum += gen
            pr_sum += ratio
            tr_sum += min(1.0, q_rad / max(1.0, q_in))
            rej_sum += q_rad
        last = {"solar": solar_sum / SUB, "pr": pr_sum / SUB, "tr": tr_sum / SUB, "rej": rej_sum / SUB}

        # --- end-of-tick hazards ---
        flare = flare_left > 0
        seu += sum(1 for _ in range(30 if flare else 2) if rng.random() < (0.5 if flare else 0.3))
        if seu > 40:
            health -= 0.002 * (seu - 40)
        p_sel = 0.002 + (0.25 * duty if flare else 0.0) + (0.05 if seu > 40 else 0.0)
        if not sel and rng.random() < p_sel:
            sel = True
        if sel:
            health -= 0.03
        if flare:
            health -= 0.03 * max(0.0, duty - 0.25)
            flare_left -= 1
        if (use_a and pa < 100.0) or (use_b and pb < 100.0):  # pump running dry on a drained loop
            health -= 0.06  # ponytail: guess; server only says "isolate onto Loop-B", outruns auto_repair
            fault, anomaly = True, "COOLANT_LEAK"
        hit_p = (0.15 if debris else 0.005)
        if rng.random() < hit_p:
            health -= rng.uniform(0.03, 0.12)
            fault, anomaly = True, "MMOD_HIT"
        if repair:
            health = min(1.0, health + 0.05)
            if health > 0.9:
                fault, anomaly = False, ""
        if in_conj and k >= conj_close:
            if not evaded and rng.random() < risk / 100.0:
                health -= 0.7
                fault, anomaly = True, "COLLISION"
            in_conj = False
        if debris and rng.random() < 0.003:  # untracked debris strike, can't be evaded
            health -= 0.2
            fault, anomaly = True, "DEBRIS_STRIKE"

        pf = a["pflops"] * delivered
        pflop_ticks += pf
        duty_sum += delivered
        trace.append({"tick": k, "T": round(T, 2), "batt_pct": round(100 * batt / a["battery_kwh"], 2),
                      "duty": duty, "delivered": round(delivered, 4), "pflops": round(pf, 3),
                      "heater_kw": heater, "health": round(health, 4), "sel": sel, "seu": seu,
                      "flare": flare, "evade": evade, "vm_ok": vm_ok,
                      "loop": loop, "loop_a_kpa": round(pa, 1)})
        if health <= 0.05:
            reason = f"wreck at tick {k} ({anomaly or 'health'})"
            break

    n = len(trace)
    return {
        "success": not reason and not vm_errors and 218.0 <= tmin and tmax <= 395.0,
        "reason": reason or (f"{len(vm_errors)} VM errors" if vm_errors else "ok"),
        "trace": trace,
        "final": {"T": T, "batt_kwh": batt, "health": health, "tick": n},
        "stats": {"avg_delivered_duty": duty_sum / max(1, n), "avg_pflops": pflop_ticks / max(1, n),
                  "tmin": tmin, "tmax": tmax, "max_ops": max_ops, "vm_errors": vm_errors,
                  "min_batt_pct": min([t["batt_pct"] for t in trace] or [0]),
                  "min_health": min([t["health"] for t in trace] or [0]), "mem_bytes": len(repr(mem))},
    }
