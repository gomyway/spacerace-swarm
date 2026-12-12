def step_site(telem, mem):
    # compute_site_v1e: v1d + cryocooler for stages with propellant aboard (relief vents >285 kPa).
    # v1d: battery-based duty (site telem has no generation fields), repair only from a full battery.
    b = telem.get('battery_pct', 100.0)
    if b > 1.5:
        b = b / 100.0
    t = telem.get('bus_temp_k', 290.0)
    code = telem.get('anomaly_code', '')
    if code == None:
        code = ''
    fault = telem.get('has_active_fault', False) or code != ''
    repair = 0.0
    if fault and b > 0.85:
        repair = 6.0
    duty = 1.0
    if b < 0.45:
        duty = 0.8
    if b < 0.30:
        duty = 0.6
    if b < 0.15:
        duty = min(duty, 0.25)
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
    cmd = {'enabled': True, 'duty_cycle': duty, 'priority': 1, 'coolant_loop': loop, 'auto_repair': repair > 0.0, 'repair_kw': repair}
    cmd['heater_kw'] = 15.0 if (t < 250.0 and b > 0.3) else 0.0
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
    ull = max(telem.get('lox_ullage_kpa', 0.0), telem.get('lh2_ullage_kpa', 0.0), telem.get('lch4_ullage_kpa', 0.0))
    if ull > 290.0:
        cmd['cryocooler_kw'] = 12.0
    elif ull > 270.0:
        cmd['cryocooler_kw'] = 8.0
    elif ull > 240.0:
        cmd['cryocooler_kw'] = 4.0
    else:
        cmd['cryocooler_kw'] = 0.0
    return cmd
