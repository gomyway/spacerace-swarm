def step_site(telem, mem):
    # mine_site_v1: surface miner (extractor + processor, solar, no battery: it sleeps through the dark). Thermal ramp and fault reflexes
    # are compute_site_v1e's (the only site program proven on the real stand). NOT stand-tested: the drill,
    # glaze, fouling and dust thresholds below are guesses until a silica_glaze / lunar_night stand run.
    t = telem.get('bus_temp_k', 290.0)
    if t == None:
        t = 290.0
    cmd = {'enabled': True, 'priority': 1, 'coolant_loop': 3}
    sun = telem.get('solar_flux', 1.0)
    if sun == None:
        sun = 1.0
    duty = 1.0
    if sun < 0.05:
        duty = 0.0
    elif sun < 0.6:
        duty = 0.5
    if t > 325.0:
        duty = min(duty, 0.8)
    if t > 335.0:
        duty = min(duty, 0.55)
    if t > 350.0:
        duty = min(duty, 0.3)
    if t > 375.0:
        duty = 0.05
    rpm = 120.0
    if telem.get('drill_bit_temp_k', 300.0) > 600.0:
        rpm = 60.0
    if telem.get('auger_glaze_mm', 0.0) > 1.0:
        rpm = 40.0
        cmd['bakeout_kw'] = 20.0
    if telem.get('stack_fouling', 0.0) > 0.5:
        cmd['purge_valve_open'] = True
    if telem.get('solar_dust_coat', 0.0) > 0.15 and sun >= 0.6:
        cmd['eds_dust_sweep_kw'] = 10.0
    if telem.get('sel_latched', False):
        duty = 0.0
        tick = telem.get('tick', 0)
        if tick - mem.get('pc', -100) >= 2:
            cmd['avionics_power_cycle'] = True
            mem['pc'] = tick
    if telem.get('edac_seu_count', 0) >= 3:
        cmd['edac_scrub'] = True
    target = 'regolith'
    if telem.get('dep_rare_earths', 0.0) > 0.0:
        target = 'rare_earths'
    ore = telem.get('inv_rare_earths', 0.0)
    rego = telem.get('inv_regolith', 0.0)
    recipe = 'refine_rare_earths'
    if ore < 1.6 and rego >= 3.2:
        recipe = 'smelt_regolith'
        rego = 0.0
    used = telem.get('storage_used_t', 0.0)
    room = telem.get('storage_cap_t', 1000000.0)
    if used > 0.9 * room and rego > 0.0 and ore < 1.6:
        cmd['vent'] = {'regolith': min(rego, 2.4)}
    cmd['duty_cycle'] = duty
    cmd['drill_rpm'] = rpm if duty > 0.0 else 0.0
    cmd['extract_target'] = target
    cmd['recipe'] = recipe
    cmd['heater_kw'] = 15.0 if (t < 250.0 and sun >= 0.05) else 0.0
    return cmd
