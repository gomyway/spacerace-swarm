# compute_site_v2: v1 (flight-proven on compute-sat-1) hardened with the spacerace-swarm site design.
# Kept from v1: dual coolant, auto_repair always (except in darkness while healthy), priority 1, evade on in_conjunction or risk > 45 % (was 5 %),
#   battery_pct as % or 0-1 fraction, battery ladder when the power-budget fields are missing.
# Added: v1e ullage-driven cryocooler (before any early return), None-safe reads (a VmError latches full power draw), SEL -> duty 0 + power cycle,
#   flare / CME-imminent duty cap, stateless Loop-A/B leak isolation, power budget when fields exist,
#   integral duty limit on measured bus temperature (no radiator model: the sim runs ~70 K cooler than the stand).
T_SET = 332.0      # mean bus setpoint under the 335 K junction derate (PLAN item 3); sim: 335 -> +9% high_heat PFLOPs
KI = 0.01          # duty per K per tick; stable for plant gains up to ~200 K per unit duty
MAX_DUTY = 1.0     # overclock to 1.5 is legal but has never flown: raise only after a stand run
RESERVE = 0.30     # battery fraction kept through a night
EVADE_RISK_PCT = 45.0  # above leo_return's 23-45 % background band; > 5 % meant evading forever at half duty
EVADE_DEBRIS_T = 4.0   # debris field at the node (Alan's window / guard R3): the kessler_debris stand struck twice at 38-45 % risk with 16-19 t
LEAK_GAP = 10.0    # kPa: a loop this far below the other is leaking -> isolate onto the other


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


def step_site(telem, mem):
    t = num(telem, 'bus_temp_k', 290.0)
    loop = 3
    pa = num(telem, 'loop_a_kpa', -1.0)
    pb = num(telem, 'loop_b_kpa', -1.0)
    if pa >= 0.0 and pb >= 0.0:
        if pb - pa > LEAK_GAP:
            loop = 2
        if pa - pb > LEAK_GAP:
            loop = 1
    # Cryocooler from v1e: keeps propellant aboard (e.g. climb hydrolox) below the 285 kPa relief-vent pressure.
    ull = max(num(telem, 'lox_ullage_kpa', 0.0), num(telem, 'lh2_ullage_kpa', 0.0), num(telem, 'lch4_ullage_kpa', 0.0))
    cryo = 0.0
    if ull > 240.0:
        cryo = 4.0
    if ull > 270.0:
        cryo = 8.0
    if ull > 290.0:
        cryo = 12.0
    cmd = {'enabled': True, 'priority': 1, 'coolant_loop': loop, 'auto_repair': True, 'cryocooler_kw': cryo}
    if flag(telem, 'sel_latched'):
        cmd['avionics_power_cycle'] = True
        cmd['duty_cycle'] = 0.0
        return cmd

    eta = num(telem, 'cme_eta_ticks', -1.0)
    safe = flag(telem, 'flare_active') or (eta >= 0.0 and eta <= 1.0)
    seu = num(telem, 'edac_seu_count', 0.0)
    if seu >= 10.0 or (safe and seu >= 2.0):
        cmd['edac_scrub'] = True
    evade = flag(telem, 'in_conjunction') or num(telem, 'collision_risk_pct', 0.0) > EVADE_RISK_PCT or num(telem, 'orbital_debris_t', 0.0) > EVADE_DEBRIS_T
    if evade:
        cmd['evade_conjunction'] = True

    # power: budget from solar + battery spread when the fields exist, else v1's battery ladder
    cap = num(telem, 'battery_cap_kwh', 0.0)
    full_kw = num(telem, 'full_duty_draw_kw', 0.0)
    solar = num(telem, 'solar_gen_kw', -1.0)
    if cap > 0.0 and full_kw > 0.0 and solar >= 0.0:
        batt = num(telem, 'battery_kwh', RESERVE * cap)
        ttl = max(1.0, num(telem, 'ticks_to_lighting_change', 999.0))
        if solar < 1.0:
            allow = (batt - RESERVE * cap) / (ttl * 8.64)  # spread usable energy until sunrise
        elif ttl < 8.0:
            allow = (batt - 0.95 * cap) / (3.0 * 8.64)     # top up before the night
        else:
            allow = (batt - 0.5 * cap) / (3.0 * 8.64)
        if solar < 1.0 and num(telem, 'health', 1.0) >= 0.9 and not flag(telem, 'has_active_fault'):
            cmd['auto_repair'] = False  # 15 kW all night drains the battery; repair only when hurt
        budget = solar + num(telem, 'nuclear_gen_kw', 0.0) - num(telem, 'base_draw_kw', 6.0) + allow
        if cmd['auto_repair']:
            budget = budget - 15.0
        if evade:
            budget = budget - 40.0 / 8.64
        duty = budget / full_kw
    else:
        b = num(telem, 'battery_pct', 100.0)
        if b > 1.5:
            b = b / 100.0
        duty = 1.0
        if b < 0.30:
            duty = 0.7
        if b < 0.12:
            duty = 0.3

    # thermal: integral limit tracks T_SET on the measured bus, plus v1's hard caps
    lim = mem.get('lim', MAX_DUTY)
    if lim == None:
        lim = MAX_DUTY
    lim = min(MAX_DUTY, max(0.0, lim + KI * (T_SET - t)))
    mem['lim'] = lim
    duty = min(duty, lim)
    if t > 345.0:
        duty = min(duty, 0.5)
    if t > 375.0:
        duty = 0.0
    if safe:
        duty = min(duty, 0.2)
    duty = max(0.0, min(MAX_DUTY, duty))
    cmd['duty_cycle'] = duty
    heat_full = num(telem, 'heat_gen_kw', 176.0)
    cmd['heater_kw'] = min(150.0, max(0.0, 8.0 * (255.0 - t) - duty * heat_full))
    return cmd
