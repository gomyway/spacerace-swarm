"""0.5 s polar 2D RK4 Earth reentry twin (/docs/physics sections 4.1-4.3). Standard library only, no network.

Ported from Alan's local simulator (origin/design-alan:sim/reentry.py, with the touchdown
interpolation of his sim_ref/reentry.py), on top of the helpers of spacerace/twin.py.

    simulate_reentry(source, seed, capsule=None) -> dict
    keys: touchdown_ms, peak_g, peak_heat_flux_wm2, ablator_left_t, landed, reason (+ extras)

`capsule` overrides DEFAULT_CAPSULE (the 10 t cargo design of spacerace/reentry_design.py):
  mass_t (total at the entry interface, ablator and fuel included), diameter_m, ablator_mass_t,
  lift_to_drag, has_chutes, max_thrust_kn, engine_count, isp_s (base vacuum), fuel_t, nozzle_eps,
  entry_speed_ms, entry_fpa_deg, entry_alt_m, lift_model ('perp' or 'radial').

From the spec (physics 4.2 and 4.3): atmosphere, jet-stream wind, air-relative velocity, nose radius,
shield area, Sutton-Graves and Tauber-Sutton heating, ablation rate, burn-through rule, C_D_belly,
L_vert, the 14.5 g and 8.0 m/s limits, nozzle backpressure, and the stand's default interface state.

ASSUMED (the spec is silent; see the report that came with this file):
  * Entry interface at atm_top + 10 km = 120 km; entry speed and angle are inertial; due-east plane.
  * Drag = Q * C_D_belly * A_s. Lift acts at right angles to the air-relative velocity ('perp');
    lift_model 'radial' pushes L_vert straight up instead.
  * Parachutes deploy by themselves below 10 km and 250 m/s. The canopy is sized so that 14.0 t
    sinks at 7.5 m/s at sea level, opens over 6 s and is load-limited to 4 g. The touchdown speed
    of a parachute-only capsule comes from this guess alone.
  * g_load is the sensed (aero + thrust) acceleration. Ablated mass leaves the vehicle.
  * Skip-out (climbing above the interface + 5 km) is a failure. Retro thrust opposes the airflow.
  * Seeded dispersions: the spec's atm, thrust and wind samples, plus entry angle +/-0.15 deg and
    entry speed +/-15 m/s, which are not in the spec.
"""
import math
import random

from spacerace import reentry_design
from spacerace.twin import (ATM_TOP, DT, G0, MU, P0, R_E, ROT_EQ, _atmos, _clamp, _spaceport, _wind,
                            load_step)

K_SG = 1.7415e-4
V_CIRC = 7772.5
G_LIMIT = 14.5
TD_LIMIT_MS = 8.0
CHUTE_MAX_T = 14.0
Q_ABLATE = 140000.0
Q_BURN_THROUGH = 220000.0
T_MAX = 4000.0
CHUTE_CDA = 2.0 * CHUTE_MAX_T * 1000.0 * G0 / (1.225 * 7.5 ** 2)   # about 3985 m^2 (ASSUMED)
CHUTE_ALT, CHUTE_VAIR, CHUTE_G, CHUTE_FILL_S = 10000.0, 250.0, 4.0, 6.0

DEFAULT_CAPSULE = dict(reentry_design.twin_capsule(10.0), max_thrust_kn=0.0, engine_count=1, isp_s=378.0,
                       fuel_t=0.0, nozzle_eps=16.0, entry_speed_ms=1.03 * V_CIRC, entry_fpa_deg=-3.5,
                       entry_alt_m=ATM_TOP + 10000.0, lift_model='perp')


class _Entry:
    def __init__(self, capsule, seed):
        cap = dict(DEFAULT_CAPSULE)
        cap.update(capsule or {})
        self.cap = cap
        rng = random.Random(seed)
        self.atm_disp = rng.uniform(0.985, 1.015)
        self.thrust_disp = rng.uniform(0.990, 1.010)
        self.wind_disp = rng.uniform(-1.0, 1.0)
        self.fpa_deg = cap['entry_fpa_deg'] + rng.uniform(-0.15, 0.15)
        self.speed = cap['entry_speed_ms'] + rng.uniform(-15.0, 15.0)
        site = _spaceport()
        self.elev = max(0.0, site['elevation_m'])
        self.v_rot = ROT_EQ * math.cos(math.radians(site['lat_deg']))
        d = cap['diameter_m']
        self.a_s = math.pi * (d / 2.0) ** 2
        self.r_n = max(0.5, 0.45 * d)
        self.ld = _clamp(cap['lift_to_drag'], 0.0, 0.65)
        self.eps = cap['nozzle_eps']
        eps_norm = _clamp(math.log(self.eps / 8.0) / math.log(15.0), 0.0, 1.0)
        self.isp_vac = cap['isp_s'] * (0.91 + 0.13 * eps_norm)
        self.engines = max(1, int(cap['engine_count']))
        self.chute_max = CHUTE_MAX_T if cap['has_chutes'] else 0.0
        self.radial_lift = cap['lift_model'] == 'radial'

    def env(self, y, cmd, chute_s):
        """Derivative of y = (r, theta, v_r, v_t, m_kg, ablator_kg, fuel_kg) and the sensed values."""
        r, _, vr, vt, m, abl, fuel = y
        h_asl = max(0.0, r - R_E) + self.elev
        rho, p, a_snd = _atmos(h_asl, self.atm_disp)
        v_air_t = vt - self.v_rot * (r / R_E) - _wind(h_asl, self.wind_disp)
        v_air = math.hypot(vr, v_air_t)
        q = 0.5 * rho * v_air * v_air
        aoa, bank, throttle, active = cmd
        drag = q * (1.35 + 0.95 * abs(aoa) / 30.0) * self.a_s
        lift = drag * self.ld * (aoa / 30.0) * math.cos(math.radians(bank))
        if chute_s >= 0.0:
            cda = CHUTE_CDA * min(1.0, chute_s / CHUTE_FILL_S + 0.02)
            if q > 0.0:
                cda = min(cda, CHUTE_G * G0 * m / q)
            drag += q * cda
        ur, ut = (vr / v_air, v_air_t / v_air) if v_air > 1e-6 else (-1.0, 0.0)
        fr, ft = -drag * ur, -drag * ut
        if self.radial_lift:
            fr += lift
        else:
            fr += lift * ut
            ft -= lift * ur
        mdot = 0.0
        if throttle > 0.0 and fuel > 0.0 and self.cap['max_thrust_kn'] > 0.0:
            loss = _clamp((p / P0) * (0.045 + 0.0072 * self.eps), 0.0, 0.72)
            eta = max(0.20, 1.0 - loss)
            thrust = (self.cap['max_thrust_kn'] * 1000.0 * eta * self.thrust_disp
                      * _clamp(throttle, 0.32, 1.0) * (active / self.engines))
            mdot = thrust / (self.isp_vac * eta * G0)
            fr -= thrust * ur
            ft -= thrust * ut
        q_conv = K_SG * math.sqrt(rho / self.r_n) * v_air ** 3
        q_rad = 0.0
        if v_air > 9500.0:
            q_rad = 1.6e4 * (rho / 0.002) ** 1.2 * ((v_air - 8500.0) / 1800.0) ** 5 * min(4.0, self.r_n)
        q_dot = q_conv + q_rad
        abl_rate = (q_dot - Q_ABLATE) * self.a_s / 1.8e7 if q_dot > Q_ABLATE and abl > 0.0 else 0.0
        dy = (vr, vt / r - self.v_rot / R_E,
              fr / m - MU / (r * r) + vt * vt / r,
              ft / m - vr * vt / r,
              -mdot - abl_rate, -abl_rate, -mdot)
        aux = {'p': p, 'mach': v_air / a_snd, 'v_air': v_air, 'q': q, 'q_conv': q_conv, 'q_rad': q_rad,
               'q_dot': q_dot, 'g': math.hypot(fr, ft) / m / G0}
        return dy, aux

    def telem(self, t, y, aux, cmd, chute_on):
        r, th, vr, vt, m, abl, fuel = y
        v_surf_t = vt - self.v_rot * (r / R_E)
        v_surf = math.hypot(vr, v_surf_t)
        f_max = self.cap['max_thrust_kn']
        return {
            'phase': 'atmospheric_reentry', 'body_id': 'earth', 't': t, 'alt_m': r - R_E, 'r_m': r,
            'body_radius_m': R_E, 'body_mu_m3_s2': MU, 'body_g_ms2': G0, 'gravity_ms2': G0,
            'local_g_ms2': MU / (r * r), 'rot_vel_ms': self.v_rot, 'escape_vel_ms': math.sqrt(2 * MU / r),
            'target_alt_m': 0.0, 'downrange_m': th * R_E, 'pad_error_m': abs(th * R_E),
            'v_radial_ms': vr, 'v_tangential_ms': vt, 'v_rel_tangential_ms': v_surf_t, 'v_surface_ms': v_surf,
            'v_air_ms': aux['v_air'], 'wind_shear_ms': 0.0, 'orbital_speed_ms': math.hypot(vr, vt),
            'speed_ms': v_surf, 'mach': aux['mach'], 'dyn_pressure_pa': aux['q'], 'max_q_limit_pa': 72000.0,
            'aoa_deg': cmd[0], 'atm_pressure_pa': aux['p'], 'heat_flux_wm2': aux['q_dot'],
            'convective_heat_wm2': aux['q_conv'], 'radiative_heat_wm2': aux['q_rad'],
            'ablator_remaining_t': abl / 1000.0, 'g_load': aux['g'], 'mass_t': m / 1000.0, 'stage_idx': 0,
            'stage_fuel_t': fuel / 1000.0, 'engine_count': self.engines,
            'single_engine_thrust_kn': f_max / self.engines, 'min_throttle': 0.32, 'max_thrust_kn': f_max,
            'isp_eff_s': self.isp_vac, 'nozzle_eps': self.eps, 'fairing_attached': False,
            'max_touchdown_speed_ms': TD_LIMIT_MS, 'chutes_deployed': chute_on,
            'chute_max_mass_t': self.chute_max, 'terrain_slope_deg': 0.0, 'boulder_hazard': 0.0,
        }


def _command(out, engines):
    aoa = _clamp(float(out.get('aoa_cmd_deg', 0.0)), -30.0, 30.0)
    bank = _clamp(float(out.get('bank_deg', 0.0)), -180.0, 180.0)
    throttle = float(out.get('throttle', 0.0))
    throttle = 0.0 if throttle <= 0.0 else _clamp(throttle, 0.32, 1.0)
    active = int(_clamp(int(out.get('active_engines', engines)), 1, engines))
    return aoa, bank, throttle, active


def simulate_reentry(source, seed, capsule=None):
    """Fly `source` (def step(telem, mem)) from the entry interface to the ground; return the outcome."""
    step = load_step(source)
    en = _Entry(capsule, seed)
    cap = en.cap
    fpa = math.radians(en.fpa_deg)
    y = (R_E + cap['entry_alt_m'], 0.0, en.speed * math.sin(fpa), en.speed * math.cos(fpa),
         cap['mass_t'] * 1000.0, cap['ablator_mass_t'] * 1000.0, cap['fuel_t'] * 1000.0)
    mem = {}
    cmd = (0.0, 0.0, 0.0, en.engines)
    t, chute_t = 0.0, -1.0
    peak_g = peak_heat = peak_q = 0.0
    touchdown = None
    landed, reason = False, 'timeout'
    while t < T_MAX:
        _, aux = en.env(y, cmd, t - chute_t if chute_t >= 0.0 else -1.0)
        alt = y[0] - R_E
        if cap['has_chutes'] and chute_t < 0.0 and alt < CHUTE_ALT and aux['v_air'] < CHUTE_VAIR:
            chute_t = t
        peak_g = max(peak_g, aux['g'])
        peak_heat = max(peak_heat, aux['q_dot'])
        peak_q = max(peak_q, aux['q'])
        if aux['g'] > G_LIMIT:
            reason = 'rud_g_load'
            break
        if y[5] <= 0.0 and aux['q_dot'] > Q_BURN_THROUGH:
            reason = 'rud_burn_through'
            break
        if alt > cap['entry_alt_m'] + 5000.0 and y[2] > 0.0:
            reason = 'skip_out'
            break
        try:
            out = step(en.telem(t, y, aux, cmd, chute_t >= 0.0), mem)
            if not isinstance(out, dict):
                raise TypeError('step() must return a dict')
            cmd = _command(out, en.engines)
        except Exception:   # the server reports a runtime error of the program as vm_error
            reason = 'vm_error'
            break
        c0 = t - chute_t if chute_t >= 0.0 else -1.0
        ch, cf = (c0 + 0.5 * DT, c0 + DT) if c0 >= 0.0 else (-1.0, -1.0)
        k1 = en.env(y, cmd, c0)[0]
        k2 = en.env(tuple(a + 0.5 * DT * b for a, b in zip(y, k1)), cmd, ch)[0]
        k3 = en.env(tuple(a + 0.5 * DT * b for a, b in zip(y, k2)), cmd, ch)[0]
        k4 = en.env(tuple(a + DT * b for a, b in zip(y, k3)), cmd, cf)[0]
        ny = tuple(a + DT / 6.0 * (b + 2 * c + 2 * d + e) for a, b, c, d, e in zip(y, k1, k2, k3, k4))
        ny = ny[:5] + (max(0.0, ny[5]), max(0.0, ny[6]))
        t += DT
        if ny[0] <= R_E:
            a0, a1 = y[0] - R_E, ny[0] - R_E
            f = a0 / (a0 - a1) if a0 != a1 else 1.0
            y = tuple(p + f * (n - p) for p, n in zip(y, ny))
            touchdown = math.hypot(y[2], y[3] - en.v_rot)
            landed = touchdown <= TD_LIMIT_MS
            reason = 'touchdown' if landed else 'hard_landing'
            break
        y = ny
    return {
        'touchdown_ms': None if touchdown is None else round(touchdown, 6),
        'peak_g': round(peak_g, 6), 'peak_heat_flux_wm2': round(peak_heat, 3),
        'ablator_left_t': round(y[5] / 1000.0, 9), 'landed': landed, 'reason': reason,
        't_s': t, 'mass_t': round(y[4] / 1000.0, 6), 'peak_q_kpa': round(peak_q / 1000.0, 6),
        'downrange_km': round(y[1] * R_E / 1000.0, 3), 'chutes_deployed': chute_t >= 0.0,
        'entry_fpa_deg': round(en.fpa_deg, 6), 'entry_speed_ms': round(en.speed, 3),
    }
