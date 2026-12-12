# VM-legal site autonomy for an orbiting compute_cluster assembly (docs/flight-vm.md §3).
# Goal: max compute duty_cycle while bus stays ~238..335 K and battery above reserve.
# Grammar: no is/try/lambda/class/tuples//=,%=,**=; every telem read tolerates missing/None keys.

T_SET = 322.0      # bus setpoint (junction factor is 1.0 up to 335 K; ~7 K overshoot margin)
T_COLD = 255.0     # below this, generate heat (compute first, heater if compute is not allowed)
RESERVE = 0.30     # battery fraction kept for survival heating
LOOP_NOM_KPA = 250.0  # coolant loop header pressure when healthy
LOOP_MIN_KPA = 180.0
LEAK_KPA = 5.0     # kPa/tick pressure decay treated as a leak
EVADE_PCT = 0.0    # dodge every flagged conjunction: ~40 kWh vs a -70% health collision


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
    # A loop is leaking if its pressure is low or falling > LEAK_KPA/tick; latched until it is back to nominal.
    p = num(telem, k, LOOP_NOM_KPA)
    last = mem.get(k, p)
    mem[k] = p
    bad = mem.get(k + "_bad", False)
    if p < LOOP_MIN_KPA or last - p > LEAK_KPA:
        bad = True
    elif p >= LOOP_NOM_KPA - 10.0:
        bad = False
    mem[k + "_bad"] = bad
    return bad


def coolant(telem, mem):
    # Isolate a leaking loop onto the healthy one; if both leak, keep both for cooling capacity.
    a = leaking(telem, mem, "loop_a_kpa")
    b = leaking(telem, mem, "loop_b_kpa")
    if a and not b:
        return "loop_b"
    if b and not a:
        return "loop_a"
    return "dual"


def step_site(telem, mem):
    T = num(telem, "bus_temp_k", T_SET)
    out = {"coolant_loop": coolant(telem, mem), "enabled": True}

    # Single-event latch-up: only a power cycle gets through, do nothing else this tick.
    if flag(telem, "sel_latched"):
        out["avionics_power_cycle"] = True
        out["duty_cycle"] = 0.0
        return out

    flare = flag(telem, "flare_active")
    eta = num(telem, "cme_eta_ticks", -1.0)
    safe = flare or (eta >= 0.0 and eta <= 1.0)
    seu = num(telem, "edac_seu_count", 0.0)
    out["edac_scrub"] = seu >= 10.0 or (safe and seu >= 2.0)

    risk = num(telem, "collision_risk_pct", 0.0)
    evade = flag(telem, "in_conjunction") and risk > EVADE_PCT
    out["evade_conjunction"] = evade

    health = num(telem, "health", 1.0)
    repair = health < 0.9 or flag(telem, "has_active_fault")
    out["auto_repair"] = repair
    rep_kw = 15.0 if repair else 0.0
    if repair:
        out["repair_kw"] = rep_kw

    # ---- power budget (kW available for compute + heater) ----
    cap = num(telem, "battery_cap_kwh", 0.0)
    batt = num(telem, "battery_kwh", cap * num(telem, "battery_pct", 50.0) / 100.0)
    solar = num(telem, "solar_gen_kw", 0.0) + num(telem, "nuclear_gen_kw", 0.0)
    ttl = max(1.0, num(telem, "ticks_to_lighting_change", 999.0))
    if solar < 1.0:
        allow = (batt - RESERVE * cap) / (ttl * 8.64)   # spread usable energy to sunrise
    else:
        target = 0.95 if ttl < 8.0 else 0.5             # top up before a long night
        allow = (batt - target * cap) / (3.0 * 8.64)
    budget = solar - num(telem, "base_draw_kw", 5.0) - rep_kw + allow
    if out["edac_scrub"]:
        budget -= 5.0
    if evade:
        budget -= 40.0 / 8.64

    full_kw = max(1.0, num(telem, "full_duty_draw_kw", 180.0))
    heat_full = max(1.0, num(telem, "heat_gen_kw", full_kw))

    # survival heat overrides the reserve
    need = 0.0
    if T < T_COLD:
        need = min(150.0, 8.0 * (T_COLD - T))
    if budget < need:
        budget = need
    if cap > 0.0 and batt < 0.02 * cap and solar < 1.0:
        budget = min(budget, need)

    # ---- thermal ceiling: feedforward radiator capacity at setpoint + P + I ----
    rad = num(telem, "heat_reject_kw", 0.0)
    sink = num(telem, "ambient_temp_k", 250.0)
    envk = num(telem, "env_temp_k", sink)
    louv = min(1.0, max(0.045, (T_SET - 268.0) / 18.0))
    q = rad * louv * (T_SET * T_SET * T_SET * T_SET - sink * sink * sink * sink) / 9.19e9
    q += 0.02 * (T_SET - envk)
    i = mem.get("ti", 0.0)
    if i == None:
        i = 0.0
    if T > T_SET - 8.0:  # anti-windup: only integrate near the thermal limit
        i = min(0.4, max(-0.4, i + 0.004 * (T_SET - T)))
    mem["ti"] = i
    if rad > 0.0:
        d_th = (q - 20.0) / heat_full + 0.005 * (T_SET - T) + i
    else:
        d_th = 1.0 + 0.03 * (T_SET - T)  # no radiator info: pure P on temperature
    if T > 335.0:
        d_th = min(d_th, 0.0)

    duty = min(1.5, budget / full_kw, d_th)
    if safe or evade:
        duty = min(duty, 0.2 if safe else 0.5)
    duty = max(0.0, duty)

    # heat not delivered by compute comes from the heater
    heater = 0.0
    if need > duty * heat_full:
        heater = min(150.0, need - duty * heat_full)
    out["duty_cycle"] = duty
    out["heater_kw"] = heater
    return out
