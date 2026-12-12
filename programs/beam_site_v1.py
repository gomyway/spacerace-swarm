# beam_site_v1: step_site for a solar_power_transmitter (SPT) satellite at leo_return (docs/beam_sat.md).
# Beamed MWh scale with duty_cycle, so run at MAX_DUTY unless heat, power or a hazard says otherwise.
# Grammar: no is/try/lambda/class/tuples//=,%=,**=; every telem read tolerates missing/None keys.

EVADE_RISK_PCT = 45.0  # docs/STRATEGY.md section 3: above the LEO background band
DARK_REPAIR_BELOW = 0.75  # health below which repair runs through a dark tick
MAX_DUTY = 1.0     # 1.5 = overdrive (heat ~duty^2, wear ~duty^2.6); raise only once the stand/live confirms revenue
T_SET = 325.0      # bus setpoint; thermal throttle starts at 345 K, runaway damage at 395 K
T_COLD = 255.0     # below this make heat (beam first, heater if beaming is not allowed)
RESERVE = 0.30     # battery fraction kept for survival heating
LOOP_NOM_KPA = 250.0
LOOP_MIN_KPA = 180.0
LEAK_KPA = 5.0     # kPa/tick pressure drop treated as a leak


def num(telem, k, d):
    v = telem.get(k, d)
    if v == None:
        return d
    return float(v)


def flag(telem, k):
    v = telem.get(k, False)
    if v == None:
        return False
    return bool(v)


def leaking(telem, mem, k):
    # Low or falling pressure latches the loop as leaking until it is back near nominal.
    p = num(telem, k, LOOP_NOM_KPA)
    last = mem.get(k, p)
    if last == None:
        last = p
    mem[k] = p
    bad = mem.get(k + "_bad", False)
    if p < LOOP_MIN_KPA or last - p > LEAK_KPA:
        bad = True
    elif p >= LOOP_NOM_KPA - 10.0:
        bad = False
    mem[k + "_bad"] = bad
    return bad


def coolant(telem, mem):
    a = leaking(telem, mem, "loop_a_kpa")
    b = leaking(telem, mem, "loop_b_kpa")
    if a and not b:
        return "loop_b"
    if b and not a:
        return "loop_a"
    return "dual"


def step_site(telem, mem):
    T = num(telem, "bus_temp_k", T_SET)
    loop = coolant(telem, mem)
    out = {"coolant_loop": loop, "enabled": True, "priority": 1}

    # Single-event latch-up: power cycle, nothing else this tick.
    if flag(telem, "sel_latched"):
        out["avionics_power_cycle"] = True
        out["duty_cycle"] = 0.0
        return out

    flare = flag(telem, "flare_active")
    eta = num(telem, "cme_eta_ticks", -1.0)
    safe = flare or (eta >= 0.0 and eta <= 1.0)
    seu = num(telem, "edac_seu_count", 0.0)
    out["edac_scrub"] = seu >= 10.0 or (safe and seu >= 2.0)

    # Dodge on a flagged conjunction, or above the node's normal 23-45 % risk band (the guard stows above ~45 % median;
    # this covers the ticks before it does). A plain risk > 5 % rule would evade forever at half duty in LEO.
    evade = flag(telem, "in_conjunction") or num(telem, "collision_risk_pct", 0.0) > EVADE_RISK_PCT
    out["evade_conjunction"] = evade

    health = num(telem, "health", 1.0)
    dark = num(telem, "solar_gen_kw", 0.0) + num(telem, "nuclear_gen_kw", 0.0) < 1.0
    # LEO is 4 lit / 2 dark ticks and the bus has 170 kWh: in the dark repair (15 kW) only when it matters.
    repair = health < (DARK_REPAIR_BELOW if dark else 0.9) or flag(telem, "has_active_fault")
    out["auto_repair"] = repair
    rep_kw = 0.0
    if repair:
        rep_kw = 15.0
        out["repair_kw"] = rep_kw

    # ---- bus power budget (kW for transmitter draw + heater) ----
    cap = num(telem, "battery_cap_kwh", 0.0)
    batt = num(telem, "battery_kwh", cap * num(telem, "battery_pct", 50.0) / 100.0)
    solar = num(telem, "solar_gen_kw", 0.0) + num(telem, "nuclear_gen_kw", 0.0)
    ttl = max(1.0, num(telem, "ticks_to_lighting_change", 999.0))
    if solar < 1.0:
        allow = (batt - RESERVE * cap) / (ttl * 8.64)
    else:
        allow = (batt - 0.5 * cap) / (3.0 * 8.64)
    budget = solar - num(telem, "base_draw_kw", 7.0) - rep_kw + allow
    if out["edac_scrub"]:
        budget -= 5.0
    if evade:
        budget -= 40.0 / 8.64
    full_kw = max(1.0, num(telem, "full_duty_draw_kw", 24.0))
    heat_full = max(1.0, num(telem, "heat_gen_kw", 136.0))

    need = 0.0
    if T < T_COLD:
        need = min(150.0, 8.0 * (T_COLD - T))

    # ---- thermal ceiling: radiator capacity at setpoint (feedforward) + P + I ----
    rad = num(telem, "heat_reject_kw", 0.0)
    if loop != "dual":
        rad = rad * 0.75  # one loop isolated: assume a quarter of the radiator is lost
    sink = num(telem, "ambient_temp_k", 240.0)
    envk = num(telem, "env_temp_k", sink)
    q = rad * (T_SET * T_SET * T_SET * T_SET - sink * sink * sink * sink) / 9.19e9 + 0.02 * (T_SET - envk)
    i = mem.get("ti", 0.0)
    if i == None:
        i = 0.0
    if T > T_SET - 8.0:  # anti-windup: integrate only near the limit
        i = min(0.4, max(-0.4, i + 0.004 * (T_SET - T)))
    mem["ti"] = i
    if rad > 0.0:
        d_th = (q - 15.0) / heat_full + 0.01 * (T_SET - T) + i
    else:
        d_th = 1.0 + 0.03 * (T_SET - T)
    if T > 345.0:
        d_th = min(d_th, 0.0)
    if d_th > 1.0:
        d_th = 1.0 + (d_th - 1.0) * 0.5  # overdrive heat grows ~duty^2

    duty = min(MAX_DUTY, d_th)
    duty = min(duty, max(0.0, budget / full_kw))  # transmitters may draw only the power that is there
    if safe or evade:
        duty = min(duty, 0.2 if safe else 0.5)
    if need > 0.0 and duty < 0.5 and not safe and not dark:
        duty = min(0.5, max(duty, budget / full_kw))  # beaming heat is the cheapest heater, if powered
    if dark:
        duty = 0.0  # nothing to beam without sun; switch the transmitters off so the battery carries the bus
        out["enabled"] = False
    duty = max(0.0, duty)

    heater = 0.0
    if need > duty * heat_full:
        heater = min(150.0, need - duty * heat_full)
        if cap > 0.0 and batt < 0.02 * cap and solar < 1.0:
            heater = 0.0
    out["duty_cycle"] = duty
    out["heater_kw"] = heater
    return out
