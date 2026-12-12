# booster_landing_v1: Stage-1 recovery controller, def step(telem, mem) for phase booster_landing.
# Sent as booster_script on an ascent (runs only if S1 is reusable with > 0.1 t fuel at separation).
# Modes: boostback -> coast/trim -> entry (Q guard) -> coast -> landing (suicide burn, engine-out to 1).
# Site auto-select: RTLS if onboard dv covers the return, else ASDS. ASDS boostback pulls the impact in toward
# asds_aim (450 km) and stops at asds_keep (75 %) of the sep fuel, so the barge stays inside 20-680 km.
# Everything read from telem. Pitch is always explicit (omitted pitch = +90, NOT retrograde).
# Tuning knobs (pre-seed mem to override): force ("rtls"/"asds"), cda_m2, rtls_land_dv, x_aim, asds_aim,
# asds_keep, entry_q_hi, entry_q_lo, entry_alt, trim_on, trim_off, trim_alt, trim_scale,
# land_cap_g, a_hi_frac, h1, h_pad, tau_v, kx.
import math


def predict(alt, vr, vx, x, k, g, rb, vrot):
    # coarse polar ballistic, implicit drag (k = CdA/m), centrifugal + curvature; returns [impact_x, max_q]
    qmax = 0.0
    gr = g * rb * rb
    # dt sized for ~5000 m altitude steps; iteration cap bounds VM ops (~70 ops/iteration)
    for i in range(18):
        if alt <= 0:
            break
        dt = clamp(5000.0 / (abs(vr) + 80.0), 1.5, 25.0)
        r = rb + alt
        q = 0.6125 * exp(alt * -0.00012658) * (vr * vr + vx * vx)
        qmax = max(qmax, q)
        f = 1.0 / (1.0 + q * k * dt / (hypot(vr, vx) + 1.0))
        vr = vr * f + ((vx + vrot) ** 2 - gr / r) / r * dt
        vx = vx * f
        alt += vr * dt
        x += vx * dt
    if vr < 0:
        x += vx * alt / (-vr)
    return [x, qmax]


def step(telem, mem):
    g = telem["local_g_ms2"]
    m = telem["mass_t"] * 1000.0
    fuel = telem["stage_fuel_t"] * 1000.0
    alt = telem["alt_m"]
    vr = telem["v_radial_ms"]
    vx = telem["v_rel_tangential_ms"]
    x = telem["downrange_m"]
    n = telem["engine_count"]
    f1 = telem["single_engine_thrust_kn"] * 1000.0
    q = telem["dyn_pressure_pa"]
    qlim = telem["max_q_limit_pa"]
    vtd = telem.get("max_touchdown_speed_ms", 3.5)
    g0 = 9.80665
    rb = telem["body_radius_m"]
    vrot = telem["rot_vel_ms"]
    g0s = telem["body_mu_m3_s2"] / (rb * rb)
    retro = degrees(atan2(-vr, -vx))
    if fuel <= 0:
        return {"throttle": 0.0, "pitch_deg": retro}
    cap_g = mem.get("land_cap_g", 8.0)

    # learn CdA from unpowered drag deceleration (g_load = D / (m g0) when engines off)
    if mem.get("lastthr", 0.0) == 0.0 and q > 300.0:
        mem["cda_m2"] = telem["g_load"] * g0 * m / q
    k = mem.get("cda_m2", 25.0) / m

    mode = mem.get("mode", "")
    if mode == "":
        dv = telem["isp_eff_s"] * g0 * log(m / (m - fuel))
        tf = (vr + sqrt(vr * vr + 2.0 * g * alt)) / g
        need = abs(vx) + 1.3 * abs(x) / tf + mem.get("rtls_land_dv", 1150.0)
        site = "asds"
        if dv > need:
            site = "rtls"
        site = mem.get("force", site)
        mem["site"] = site
        # boostback for both sites: RTLS to the pad; ASDS only pulls the impact in toward asds_aim
        # and stops once the fuel drops to asds_keep of the sep load (stays in the 20-680 km window)
        mode = "boostback"
        mem["aim"] = mem.get("x_aim", 600.0)
        if site == "asds":
            mem["aim"] = mem.get("asds_aim", 450000.0)
            mem["bb_keep"] = fuel * mem.get("asds_keep", 0.75)
        mem["dv0"] = dv
        mem["need_rtls"] = need

    out = {"throttle": 0.0, "pitch_deg": retro}

    # boostback: horizontal retro burn (pitch 180) until predicted impact reaches the pad
    if mode == "boostback":
        xi = predict(alt, vr, vx, x, k, g0s, rb, vrot)[0]
        err = xi - mem["aim"]
        vu = max(vr, 0.0)
        tf = (vu + sqrt(vu * vu + 2.0 * g * max(alt, 1.0))) / g
        thr_cap = min(1.0, cap_g * g0 * m / (n * f1))
        if err <= 0 or (vr < 0 and q > 0.3 * qlim) or fuel < mem.get("bb_keep", 0.0):
            mode = "coast"
        else:
            a_full = n * f1 * thr_cap / m
            thr = clamp(err / (a_full * 0.5 * tf), 0.0, 1.0) * thr_cap
            ne = n
            if thr < 0.32:
                ne = max(1, int(thr * n / 0.32))
                thr = 0.32
            out = {"throttle": thr, "active_engines": ne, "pitch_deg": 180.0}

    # entry burn: Q guard from the ballistic predictor (retrograde until predicted max Q is safe).
    # RTLS: entry burn is bent horizontally to hold the pad, and coast trims impact error above trim_alt.
    if (mode == "coast" or mode == "entry" or mode == "trim") and vr < 0 and alt > 8000:
        pr = predict(alt, vr, vx, x, k, g0s, rb, vrot)
        qp = pr[1]
        err = pr[0] - mem.get("x_aim", 600.0)
        rtls = mem.get("site", "") == "rtls"
        if qp > mem.get("entry_q_hi", 0.92) * qlim and alt < mem.get("entry_alt", 70000.0):
            mode = "entry"
        if mode == "entry" and qp < mem.get("entry_q_lo", 0.9) * qlim:
            mode = "coast"
        if mode == "coast" and rtls and abs(err) > mem.get("trim_on", 400.0) and alt > mem.get("trim_alt", 15000.0):
            mode = "trim"
        if mode == "trim" and (abs(err) < mem.get("trim_off", 100.0) or alt <= mem.get("trim_alt", 15000.0)):
            mode = "coast"
        sp = max(hypot(vr, vx), 1.0)
        ch = 0.0
        if rtls:
            ch = clamp(-err / mem.get("trim_scale", 2000.0), -1.0, 1.0)
        if mode == "entry":
            thr = min(1.0, cap_g * g0 * m / (n * f1))
            out = {"throttle": max(thr, 0.32), "active_engines": n,
                   "pitch_deg": degrees(atan2(-vr / sp, -vx / sp + ch))}
        if mode == "trim":
            a_t = abs(err) / mem.get("trim_scale", 2000.0) * 10.0
            ne = 1
            while ne < n and ne * f1 / m < a_t:
                ne += 1
            thr = clamp(a_t * m / (ne * f1), 0.32, 1.0)
            pt = 180.0
            if err < 0:
                pt = 0.0
            out = {"throttle": thr, "active_engines": ne, "pitch_deg": pt}

    # landing burn: track a two-segment v_cmd(h) profile (hard decel high, gentle low-TWR finish)
    if mode == "landing" or (mode == "coast" and vr < 0):
        vd = -vr
        acap = min(n * f1 / m, cap_g * g0)
        a_hi = max(mem.get("a_hi_frac", 0.75) * acap - g, 1.0)
        klo = 1
        while klo < n and klo * f1 / m < 1.3 * g:
            klo += 1
        a_lo = clamp(0.55 * klo * f1 / m - g, 1.0, 6.0)
        h1 = mem.get("h1", 30.0)
        h = max(alt - mem.get("h_pad", 0.5), 0.0)
        hn = max(h - max(vd, 0.0) * 0.5, 0.0)
        vc0 = 0.3 * vtd
        vcmd = sqrt(vc0 * vc0 + 2.0 * a_lo * min(h, h1) + 2.0 * a_hi * max(h - h1, 0.0))
        vnext = sqrt(vc0 * vc0 + 2.0 * a_lo * min(hn, h1) + 2.0 * a_hi * max(hn - h1, 0.0))
        if mode == "coast" and vd >= vcmd and alt < 20000:
            mode = "landing"
        if mode == "landing":
            a_v = g + (vd - vnext) / mem.get("tau_v", 0.7)
            av = max(a_v, 0.0)
            a_h = -vx / 2.0
            if mem.get("site", "") == "rtls" and alt > 100:
                a_h -= mem.get("kx", 0.003) * x
            a_h = clamp(a_h, -0.5 * av, 0.5 * av)
            a = min(hypot(av, a_h), n * f1 / m, acap)
            # engine-out: fewest engines that cover the demand -> 1 engine near touchdown
            ne = 1
            while ne < n and ne * f1 * 0.95 / m < a:
                ne += 1
            thr = a * m / (ne * f1)
            if thr < 0.32:
                # below the deep-throttle floor: min throttle if closer to it than to zero, else coast
                thr = 0.0
                if a > 0.16 * ne * f1 / m:
                    thr = 0.32
            out = {"throttle": min(thr, 1.0), "active_engines": ne, "pitch_deg": degrees(atan2(av, a_h))}
    mem["mode"] = mode
    mem["lastthr"] = out["throttle"]
    return out
