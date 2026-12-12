def step_site(telem, mem):
    # compute_site_v1: keep an orbital compute cluster powered, cool and healthy.
    b = telem.get('battery_pct', 100.0)
    if b > 1.5:
        b = b / 100.0
    t = telem.get('bus_temp_k', 290.0)
    duty = 1.0
    if b < 0.30:
        duty = 0.7
    if b < 0.12:
        duty = 0.3
    if t > 330.0:
        duty = min(duty, 0.8)
    if t > 345.0:
        duty = min(duty, 0.5)
    if t > 375.0:
        duty = 0.1
    cmd = {'enabled': True, 'duty_cycle': duty, 'priority': 1, 'coolant_loop': 3, 'auto_repair': True}
    if t < 250.0:
        cmd['heater_kw'] = 25.0
    else:
        cmd['heater_kw'] = 0.0
    if telem.get('edac_seu_count', 0) > 10:
        cmd['edac_scrub'] = True
    if telem.get('sel_latched', False):
        cmd['avionics_power_cycle'] = True
    if telem.get('in_conjunction', False) or telem.get('collision_risk_pct', 0.0) > 5.0:
        cmd['evade_conjunction'] = True
    if telem.get('flare_active', False) and t > 320.0:
        cmd['duty_cycle'] = min(cmd['duty_cycle'], 0.6)
    return cmd
