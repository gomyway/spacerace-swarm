# zerog_site_v1: step_site for the zero-g factory (frame_orbital + shipyard_core + solar_array + radiator) at leo_freeflyer.
# Merge of main's v1 (v1e battery ladder, SEL cooldown, EDAC, stow/heater) and origin/alan-zerog's v2-style hazard gating.
# Recipes are vibration_sensitive (physics.md: "undisturbed microgravity"): a disturbed batch is spoiled, so duty is 0
# during a conjunction, evasion, flare/CME, SEL, or collision risk > 45 % (pause rather than spoil).
# Reads are inlined (no helper calls) to stay under ~300 local ops on every path; None -> default via explicit == None.
# Dropped from main's v1: cryocooler (no propellant aboard the factory), input/storage gating (3.6 t total, est.).
RECIPE = 'zero_g_biopharma'  # 0.25 refined_rare + 0.2 silicon + 0.8 water_ice -> 0.45 t
RISK_PCT = 45.0    # freeflyer launch-window gate; median ~34.5 % (est.), > 5 % meant never working
DEBRIS_T = 4.0     # evade above this much orbital debris at the node (t)


def step_site(telem, mem):
    t = telem.get('bus_temp_k', 290.0)
    if t == None:
        t = 290.0
    b = telem.get('battery_pct', 100.0)
    if b == None:
        b = 100.0
    if b > 1.5:
        b = b / 100.0
    risk = telem.get('collision_risk_pct', 0.0)
    if risk == None:
        risk = 0.0
    debris = telem.get('orbital_debris_t', 0.0)
    if debris == None:
        debris = 0.0
    eta = telem.get('cme_eta_ticks', -1.0)
    if eta == None:
        eta = -1.0
    seu = telem.get('edac_seu_count', 0)
    if seu == None:
        seu = 0
    sel = telem.get('sel_latched', False)  # None is falsy: flags need no default fix-up
    storm = telem.get('flare_active', False) or (eta >= 0.0 and eta <= 1.0)
    evade = telem.get('in_conjunction', False) or risk > RISK_PCT or debris > DEBRIS_T

    # Recipe: a policy recipe in mem overrides the default (telem has no recipe key, flight-vm.md).
    recipe = mem.get('recipe', RECIPE)
    if not recipe:
        recipe = RECIPE

    # Coolant: isolate a loop below 200 kPa (None = unknown, never a leak); both low -> keep dual.
    la = telem.get('loop_a_kpa', 250.0)
    if la == None:
        la = 250.0
    lb = telem.get('loop_b_kpa', 250.0)
    if lb == None:
        lb = 250.0
    loop = 3
    if la < 200.0:
        if lb >= 200.0:
            loop = 2
    elif lb < 200.0:
        loop = 1

    duty = 1.0
    if evade or storm or sel:
        duty = 0.0  # vibration-sensitive: pause rather than spoil the batch
    else:
        mem['pc'] = False
        # Battery ladder (v1e) as a descending elif chain (op budget).
        if b < 0.45:
            if b < 0.08:
                duty = 0.0
            elif b < 0.15:
                duty = 0.25
            elif b < 0.30:
                duty = 0.6
            else:
                duty = 0.8

    # Thermal ramp (v1e/v2, recipe heat x1.15). Cold: stow radiators (hysteresis 240/256 K), heater against
    # freeze (218 K) and battery derating (238 K).
    heater = 0.0
    stow = False
    if t > 325.0:
        if t > 375.0:
            duty = min(duty, 0.05)
        elif t > 350.0:
            duty = min(duty, 0.3)
        elif t > 335.0:
            duty = min(duty, 0.55)
        else:
            duty = min(duty, 0.8)
    elif t < 256.0:
        stow = t < 240.0 or mem.get('stow', False)
        if stow:
            loop = 0
        if t < 238.0:
            duty = min(duty, 0.5)  # derated cold battery: let the heater recover the bus first
            if t < 226.0:
                heater = 40.0
            elif b > 0.12:
                heater = 25.0
        elif t < 250.0 and b > 0.30:
            heater = 15.0
    mem['stow'] = stow
    # auto_repair only from a near-full battery (v1d). One-line dict: a split literal re-counts its first line.
    cmd = {'recipe': recipe, 'duty_cycle': duty, 'coolant_loop': loop, 'heater_kw': heater, 'evade_conjunction': evade}
    cmd['auto_repair'] = b > 0.85
    if seu >= 3 or telem.get('anomaly_code', '') == 'avionics_seu':
        cmd['edac_scrub'] = True
    elif storm and seu >= 2:
        cmd['edac_scrub'] = True
    if sel:  # power-cycle reflex, every other tick while latched
        if mem.get('pc', False):
            mem['pc'] = False
        else:
            cmd['avionics_power_cycle'] = True
            mem['pc'] = True
    return cmd
