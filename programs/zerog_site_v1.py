def g(telem, key, default):
    # telem.get that also maps an explicit None to the default.
    v = telem.get(key, default)
    if v == None:
        return default
    return v


def have(telem, key, need):
    return g(telem, 'inv_' + key, 0.0) >= need


def can_run(telem, recipe, k):
    # k scales the per-batch input need (1.0 = one batch, more = comfortable margin).
    if not (have(telem, 'refined_rare', 0.45 * k) and have(telem, 'silicon', 0.9 * k)):
        return False
    if recipe == 'zero_g_biopharma':
        return have(telem, 'water_ice', 0.8 * k)
    return True


def pick_recipe(telem, mem):
    # Preference: biopharma > ZBLAN fiber > semiconductors. Returns '' when nothing can run.
    # Hysteresis: stay on the current recipe while it can run; move back up the list only
    # when the better recipe has a 3-batch margin (protects recipe_streak from flapping).
    order = ['zero_g_biopharma', 'zblan_optical_fiber', 'fabricate_zero_g_semiconductors']
    cur = mem.get('r', '')
    best = ''
    for r in order:
        if can_run(telem, r, 1.0):
            best = r
            break
    if best == '':
        return ''
    if cur in order and cur != best and can_run(telem, cur, 1.0):
        if not can_run(telem, best, 3.0):
            best = cur
    mem['r'] = best
    return best


def step_site(telem, mem):
    # zerog_site_v1: zero-g factory (frame_orbital + shipyard_core) at leo_freeflyer.
    # Built on compute_site_v1e: battery-based duty, coolant loop isolation, SEL power cycle,
    # EDAC scrub, cryocooler ladder. Adds recipe selection with fallback, storage-full stop,
    # input-exhausted idle, radiator stow when cold, vibration-aware conjunction evasion.
    b = g(telem, 'battery_pct', 100.0)
    if b > 1.5:
        b = b / 100.0
    t = g(telem, 'bus_temp_k', 290.0)
    tick = g(telem, 'tick', 0)
    code = g(telem, 'anomaly_code', '')
    fault = g(telem, 'has_active_fault', False) or code != ''
    seu = g(telem, 'edac_seu_count', 0)

    # Battery ladder.
    duty = 1.0
    if b < 0.45:
        duty = 0.8
    if b < 0.30:
        duty = 0.6
    if b < 0.15:
        duty = 0.25
    if b < 0.08:
        duty = 0.0
    # Thermal ladder (recipes carry heat multipliers 1.15..1.25; throttle band starts at 345 K).
    if t > 325.0:
        duty = min(duty, 0.8)
    if t > 335.0:
        duty = min(duty, 0.55)
    if t > 345.0:
        duty = min(duty, 0.3)
    if t > 360.0:
        duty = min(duty, 0.1)
    if t > 375.0:
        duty = 0.0
    # Too cold to run a derated battery hard: let the heater recover the bus first.
    if t < 238.0:
        duty = min(duty, 0.5)
    if fault:
        duty = min(duty, 0.75)
    if g(telem, 'flare_active', False) and t > 320.0:
        duty = min(duty, 0.6)

    # Work gating: storage full, or no inputs for any recipe.
    cap = g(telem, 'storage_cap_t', 0.0)
    used = g(telem, 'storage_used_t', 0.0)
    full = cap > 0.0 and used >= cap - 0.5
    recipe = pick_recipe(telem, mem)
    if full or recipe == '':
        duty = 0.0

    # Conjunction: evasion burns disturb microgravity, so only evade on a real threat.
    risk = g(telem, 'collision_risk_pct', -1.0)
    conj = g(telem, 'in_conjunction', False)
    evade = False
    if risk < 0.0:
        evade = conj
    elif risk >= 5.0 or (conj and risk >= 2.0):
        evade = True
    if evade:
        duty = 0.0

    # Coolant loops: isolate a leaking loop; stow radiators when cold (hysteresis 240/256 K).
    la = g(telem, 'loop_a_kpa', 250.0)
    lb = g(telem, 'loop_b_kpa', 250.0)
    loop = 3
    if la < 200.0 and lb >= 200.0:
        loop = 2
    elif lb < 200.0 and la >= 200.0:
        loop = 1
    stow = mem.get('stow', False)
    if t < 240.0:
        stow = True
    elif t > 256.0:
        stow = False
    mem['stow'] = stow
    if stow:
        loop = 0

    # Heater: freeze damage below 218 K, battery derating below 238 K.
    heater = 0.0
    if t < 226.0:
        heater = 40.0
    elif t < 238.0 and b > 0.12:
        heater = 25.0
    elif t < 250.0 and b > 0.30:
        heater = 15.0

    repair = 0.0
    if fault and b > 0.85:
        repair = 6.0

    cmd = {'enabled': True, 'duty_cycle': clamp(duty, 0.0, 1.0), 'priority': 1, 'coolant_loop': loop,
           'heater_kw': heater, 'auto_repair': repair > 0.0, 'repair_kw': repair}
    if recipe != '':
        cmd['recipe'] = recipe
    if evade:
        cmd['evade_conjunction'] = True
    if seu >= 3 or code == 'avionics_seu':
        cmd['edac_scrub'] = True
    if g(telem, 'sel_latched', False) or (code == 'avionics_seu' and seu >= 6):
        if tick - mem.get('pc', -100) >= 2:
            cmd['avionics_power_cycle'] = True
            mem['pc'] = tick

    # Cryocooler for propellant in the frame tanks (relief valves vent above 285 kPa).
    ull = max(g(telem, 'lox_ullage_kpa', 0.0), g(telem, 'lh2_ullage_kpa', 0.0), g(telem, 'lch4_ullage_kpa', 0.0))
    cryo = 0.0
    if ull > 290.0:
        cryo = 12.0
    elif ull > 270.0:
        cryo = 8.0
    elif ull > 240.0:
        cryo = 4.0
    cmd['cryocooler_kw'] = cryo
    return cmd
