def step_site(telem, mem):
    # beam_site_v1b: lean site program for the transmitter-only bus (2 SPT + 2 radiators + 1 solar_array, 13.45 t).
    # Style of compute_site_v1e (the one program proven on the real stand): straight-line, each field read once.
    # Dodge first and cheaply: a flagged conjunction, risk above the LEO background band, or a debris field (> 4 t,
    # the launch-window and guard R3 limit: a real kessler stand sat at 38-45 % risk with 16-19 t and was hit twice).
    # One line on purpose: a continuation line is charged again by the op counter.
    evade = telem.get('in_conjunction', False) or telem.get('collision_risk_pct', 0.0) > 45.0 or telem.get('orbital_debris_t', 0.0) > 4.0
    b = telem.get('battery_pct', 100.0)
    if b > 1.5:
        b = b / 100.0
    t = telem.get('bus_temp_k', 290.0)
    code = telem.get('anomaly_code', '')
    if code == None:
        code = ''
    seu = telem.get('edac_seu_count', 0)
    flare = telem.get('flare_active', False)
    # Dark tick (2 of every 6 at leo_return): the solar_array gives nothing and the bus has 170 kWh, about 9.8 kW.
    dark = telem.get('solar_flux', 1.0) < 0.05
    # v1e thermal ramp, so a hot bus keeps beaming at reduced duty instead of dropping to 0.
    duty = 1.0
    if t > 375.0:
        duty = 0.05
    elif t > 350.0:
        duty = 0.3
    elif t > 335.0:
        duty = 0.55
    elif t > 325.0:
        duty = 0.8
    # Battery floor.
    if b < 0.15:
        duty = min(duty, 0.25)
    elif b < 0.30:
        duty = min(duty, 0.6)
    elif b < 0.45:
        duty = min(duty, 0.8)
    if flare:
        duty = min(duty, 0.2)
    repair = 0.0
    if dark:
        duty = 0.0
    elif b > 0.85 and (telem.get('has_active_fault', False) or code != '' or telem.get('health', 1.0) < 0.95):
        repair = 6.0
    la = telem.get('loop_a_kpa', 250.0)
    lb = telem.get('loop_b_kpa', 250.0)
    loop = 3
    if la < 200.0 and lb >= 200.0:
        loop = 2
    elif lb < 200.0 and la >= 200.0:
        loop = 1
    cmd = {'enabled': True, 'duty_cycle': duty, 'priority': 1, 'coolant_loop': loop, 'auto_repair': repair > 0.0,
           'repair_kw': repair, 'evade_conjunction': evade, 'edac_scrub': seu >= 10 or (flare and seu >= 2)}
    cmd['heater_kw'] = 15.0 if (t < 250.0 and b > 0.3 and not dark) else 0.0
    if telem.get('sel_latched', False) or (code == 'avionics_seu' and seu >= 6):
        tick = telem.get('tick', 0)
        if tick - mem.get('pc', -100) >= 2:
            cmd['avionics_power_cycle'] = True
            mem['pc'] = tick
    return cmd
