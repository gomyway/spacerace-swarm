# beam_site_v1 (rework): step_site for a solar_power_transmitter bus at leo_return, sized like the stand-proven
# compute_site_v1e (~300 local ops): straight-line telem reads, no helper calls, no loops.
# Order: conjunction evasion first (a faulted step latches outputs), then SEL, then duty.
# Duty: v1e's thermal ramp (325/335/350/375 K) and battery ladder; transmitters off in the dark (LEO is 4 lit / 2 dark
# ticks, 170 kWh, so dark draw must stay under ~9.8 kW); flare/CME caps duty at 0.2. Evasion (risk > 45 %, conjunction, or node debris > 4 t) keeps duty: its ~4.6 kW is inside the battery ladder. 'x or d' reads are None-safe.
EVADE_RISK_PCT = 45.0  # above leo_return's 23-45 % background band (a > 5 % rule evades forever)
EVADE_DEBRIS_T = 4.0   # node debris (window / guard R3); kessler_debris stand struck compute_site_v2 at 38-45 % with 16 t


def step_site(telem, mem):
    cmd = {'enabled': True, 'priority': 1}
    if telem.get('in_conjunction') or (telem.get('collision_risk_pct') or 0.0) > EVADE_RISK_PCT or (telem.get('orbital_debris_t') or 0.0) > EVADE_DEBRIS_T:
        cmd['evade_conjunction'] = True
    if telem.get('sel_latched'):
        cmd['avionics_power_cycle'] = True
        cmd['duty_cycle'] = 0.0
        return cmd
    b = telem.get('battery_pct')
    if b == None:
        b = 100.0
    if b > 1.5:
        b = b / 100.0
    t = telem.get('bus_temp_k') or 290.0
    h = telem.get('health')
    if h == None:
        h = 1.0
    fault = telem.get('has_active_fault') or (telem.get('anomaly_code') or '') != ''
    flux = telem.get('solar_flux')
    dark = flux != None and flux < 0.05  # missing flux = assume lit (site telem may lack generation fields)

    la = telem.get('loop_a_kpa')
    if la == None:
        la = 250.0  # not `or`: 0 kPa is a fully drained loop, not a missing reading
    lb = telem.get('loop_b_kpa')
    if lb == None:
        lb = 250.0
    loop = 3
    if la < 200.0 and lb >= 200.0:
        loop = 2
    elif lb < 200.0 and la >= 200.0:
        loop = 1
    cmd['coolant_loop'] = loop

    seu = telem.get('edac_seu_count') or 0
    eta = telem.get('cme_eta_ticks')
    storm = telem.get('flare_active') or (eta != None and eta >= 0 and eta <= 1)
    if seu >= 10 or (storm and seu >= 2):
        cmd['edac_scrub'] = True

    if dark:
        # Nothing to beam without sun: transmitters off, battery carries a ~7 kW bus. Repair only when it matters.
        cmd['enabled'] = False
        cmd['duty_cycle'] = 0.0
        rep = (h < 0.75 or fault) and b > 0.6
        cmd['auto_repair'] = rep
        cmd['repair_kw'] = 15.0 if rep else 0.0
        cmd['heater_kw'] = 2.0 if (t < 240.0 and b > 0.4) else 0.0
        return cmd

    duty = 1.0
    if b < 0.45:
        duty = 0.8
    if b < 0.30:
        duty = 0.6
    if b < 0.15:
        duty = 0.25
    if t > 325.0:
        duty = min(duty, 0.8)
    if t > 335.0:
        duty = min(duty, 0.55)
    if t > 350.0:
        duty = min(duty, 0.3)
    if t > 375.0:
        duty = 0.05
    if storm:
        duty = min(duty, 0.2)
    if t < 255.0 and duty < 0.5 and not storm:
        duty = 0.5  # beaming heat is the cheapest heater while the sun is up
    cmd['duty_cycle'] = duty
    rep = (h < 0.9 or fault) and b > 0.3
    cmd['auto_repair'] = rep
    cmd['repair_kw'] = 15.0 if rep else 0.0
    cmd['heater_kw'] = 15.0 if (t < 250.0 and b > 0.3) else 0.0
    return cmd
