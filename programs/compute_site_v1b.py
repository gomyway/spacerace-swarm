def step_site(telem, mem):
    # compute_site_v1b: v1 plus radiation and coolant-leak handling seen in orbit (2026-12-12).
    b = telem.get('battery_pct', 100.0)
    if b > 1.5:
        b = b / 100.0
    t = telem.get('bus_temp_k', 290.0)
    code = telem.get('anomaly_code', '')
    if code == None:
        code = ''
    duty = 1.0
    if b < 0.30:
        duty = 0.7
    if b < 0.12:
        duty = 0.3
    if t > 325.0:
        duty = min(duty, 0.8)
    if t > 335.0:
        duty = min(duty, 0.55)
    if t > 350.0:
        duty = min(duty, 0.3)
    if t > 375.0:
        duty = 0.05
    la = telem.get('loop_a_kpa', 250.0)
    lb = telem.get('loop_b_kpa', 250.0)
    loop = 3
    if la < 200.0 and lb >= 200.0:
        loop = 2
    elif lb < 200.0 and la >= 200.0:
        loop = 1
    cmd = {'enabled': True, 'duty_cycle': duty, 'priority': 1, 'coolant_loop': loop, 'auto_repair': True}
    cmd['repair_kw'] = 20.0 if telem.get('has_active_fault', False) else 5.0
    cmd['heater_kw'] = 25.0 if t < 250.0 else 0.0
    if telem.get('edac_seu_count', 0) >= 3 or code == 'avionics_seu':
        cmd['edac_scrub'] = True
    last = mem.get('pc', -100)
    tick = telem.get('tick', 0)
    if telem.get('sel_latched', False) or (code == 'avionics_seu' and telem.get('edac_seu_count', 0) >= 6):
        if tick - last >= 2:
            cmd['avionics_power_cycle'] = True
            mem['pc'] = tick
    if telem.get('in_conjunction', False) or telem.get('collision_risk_pct', 0.0) > 2.0:
        cmd['evade_conjunction'] = True
    if telem.get('flare_active', False) and t > 320.0:
        cmd['duty_cycle'] = min(cmd['duty_cycle'], 0.6)
    return cmd
