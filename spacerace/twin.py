"""0.5 s polar 2D RK4 ascent twin (/docs/physics sections 1-4). Standard library only, no network.

The blueprint bp_starter_lifter_mk1 is not in the catalog fixture, so it is assembled here from the
catalog's engine modules and the quickstart propellant load (415 t LOX, 91 t LCH4, 16 t LH2):
Stage 1 methalox on two 'heavy_booster' clusters, Stage 2 hydrolox on two 'thruster' (hydrolox)
engines, dry masses from the physical stage dry-mass floor (section 3).
"""
import json
import math
import os
import random

from spacerace.vm_lint import lint

G0 = 9.80665
MU = 3.986004418e14
R_E = 6371000.0
RHO0 = 1.225
P0 = 101325.0
H_SCALE = 8400.0
ATM_TOP = 110000.0
TEMP0 = 288.0
GAMMA_R = 401.8
ROT_EQ = 465.1
JET = (11500.0, 4200.0, 26.0)
PARKING_ALT = 220000.0
MIN_SAFE_PERI = ATM_TOP + 35000.0
DT = 0.5
T_MAX = 2400.0
MAX_Q_PA = 54000.0
HOME = 'earth_woomera'

PROPELLANT = {  # base vac Isp, tank_mass_frac, lox_frac (section 3 table)
    'methalox': (378.0, 0.048, 0.780),
    'hydrolox': (455.0, 0.075, 0.857),
}
QUICKSTART_T = {'lch4': 91.0, 'lh2': 16.0}

_FIX = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'fixtures', 'v1_catalog.json')
_CACHE = {}


def _catalog():
    if 'cat' not in _CACHE:
        with open(_FIX) as f:
            _CACHE['cat'] = json.load(f)
    return _CACHE['cat']


def _module(kind):
    return next(m for m in _catalog()['modules'] if m['kind'] == kind)


def _stage(propellant, fuel_t, module_kind, n_eng, eps):
    isp_base, tank_frac, lox_frac = PROPELLANT[propellant]
    m_prop = fuel_t / (1.0 - lox_frac)
    eng = _module(module_kind)
    f_total = eng['thrust_kn'] * n_eng
    m_eng = max(f_total / 1150.0, 0.08 * n_eng)
    m_dry = max(0.6, m_prop * tank_frac + m_eng + 0.004 * (eps - 8) + 0.45)
    eps_norm = min(1.0, max(0.0, math.log(eps / 8.0) / math.log(15.0)))
    return {'propellant': propellant, 'prop_t': m_prop, 'dry_t': m_dry, 'engines': n_eng,
            'thrust_kn': eng['thrust_kn'], 'eps': eps, 'isp_vac': isp_base * (0.91 + 0.13 * eps_norm)}


def blueprint(blueprint_id='bp_starter_lifter_mk1'):
    if blueprint_id != 'bp_starter_lifter_mk1':
        raise ValueError(f'unknown blueprint {blueprint_id}')
    return {
        'id': blueprint_id,
        'stages': [_stage('methalox', QUICKSTART_T['lch4'], 'heavy_booster', 2, 14.0),
                   _stage('hydrolox', QUICKSTART_T['lh2'], 'thruster', 2, 60.0)],
        'fairing_t': 2.0, 'fairing_d_m': 4.0, 'fairing_l_m': 12.0, 'max_q_pa': MAX_Q_PA,
    }


def _spaceport(sid=HOME):
    return next(s for s in _catalog()['earth_spaceports'] if s['id'] == sid)


def _clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


_VM_BUILTINS = {
    'abs': abs, 'fabs': math.fabs, 'sqrt': math.sqrt, 'sin': math.sin, 'cos': math.cos, 'tan': math.tan,
    'asin': math.asin, 'acos': math.acos, 'atan': math.atan, 'atan2': math.atan2, 'hypot': math.hypot,
    'exp': math.exp, 'log': math.log, 'log10': math.log10, 'pow': math.pow, 'floor': math.floor,
    'ceil': math.ceil, 'round': round, 'radians': math.radians, 'degrees': math.degrees, 'clamp': _clamp,
    'min': min, 'max': max, 'sum': sum, 'len': len, 'int': int, 'float': float, 'bool': bool,
    'isnan': math.isnan, 'isinf': math.isinf, 'range': range, 'True': True, 'False': False, 'None': None,
}


def _vm_import(name, *args, **kwargs):
    if name != 'math':
        raise ImportError(f'import {name} is not allowed')
    return math


def load_step(source):
    """Compile a linted program in a restricted namespace and return its step function."""
    problems = lint(source)
    if problems:
        raise ValueError('flight program does not lint: ' + '; '.join(problems))
    builtins = dict(_VM_BUILTINS)
    builtins['__import__'] = _vm_import
    ns = {'__builtins__': builtins}
    exec(compile(source, '<flight_program>', 'exec'), ns)  # lint-checked VM subset, restricted builtins
    return ns['step']


def _atmos(h_asl, atm_disp):
    if h_asl >= ATM_TOP:
        return 0.0, 0.0, 180.0
    h_eff = (1.04 if h_asl < 12000.0 else 0.90) * H_SCALE
    tau = _clamp((ATM_TOP - h_asl) / 6000.0, 0.0, 1.0)
    f = math.exp(-h_asl / h_eff) * tau * atm_disp
    temp = max(190.0, TEMP0 - 0.0055 * min(h_asl, 12000.0))
    return RHO0 * f, P0 * f, max(180.0, math.sqrt(GAMMA_R * temp))


def _wind(h_asl, wind_disp):
    z = (h_asl - JET[0]) / JET[1]
    return wind_disp * JET[2] * math.exp(-0.5 * z * z)


def _orbit(r, vr, vt):
    energy = 0.5 * (vr * vr + vt * vt) - MU / r
    h = r * vt
    e = math.sqrt(max(0.0, 1.0 + 2.0 * energy * h * h / (MU * MU)))
    if energy < 0:
        a = -MU / (2.0 * energy)
        return a * (1.0 - e) - R_E, a * (1.0 + e) - R_E, e
    return (h * h / MU) / (1.0 + e) - R_E if e > 0 else -R_E, float('inf'), e


class _Flight:
    def __init__(self, bp, seed):
        rng = random.Random(seed)
        self.atm_disp = rng.uniform(0.985, 1.015)
        self.thrust_disp = rng.uniform(0.990, 1.010)
        self.wind_disp = rng.uniform(-1.0, 1.0)
        self.isp_disp = rng.uniform(0.997, 1.003)
        self.prop_disp = rng.uniform(0.995, 1.005)
        site = _spaceport()
        self.elev = max(0.0, site['elevation_m'])
        lat = math.radians(site['lat_deg'])
        self.az = _clamp(90.0, site['min_azimuth_deg'], site['max_azimuth_deg'])
        self.v_rot = ROT_EQ * math.cos(lat) * math.sin(math.radians(self.az))
        self.stages = [dict(s) for s in bp['stages']]
        for s in self.stages:
            s['fuel_t'] = s['prop_t'] * self.prop_disp
        self.bp = bp
        self.idx = 0
        self.fairing = True
        f = _clamp(bp['fairing_l_m'] / bp['fairing_d_m'], 1.5, 12.0)
        self.cd_base = _clamp(0.34 / math.sqrt(f), 0.14, 0.34)
        self.a_ref = math.pi * (max(1.0, bp['fairing_d_m']) / 2.0) ** 2

    def mass_t(self):
        m = sum(s['dry_t'] + s['fuel_t'] for s in self.stages[self.idx:])
        return m + (self.bp['fairing_t'] if self.fairing else 0.0)

    def stage(self):
        return self.stages[self.idx] if self.idx < len(self.stages) else None

    def air(self, r, vr, vt):
        h_asl = max(0.0, r - R_E) + self.elev
        rho, p, a_snd = _atmos(h_asl, self.atm_disp)
        v_air_t = vt - self.v_rot * (r / R_E) - _wind(h_asl, self.wind_disp)
        v_air = math.hypot(vr, v_air_t)
        return rho, p, a_snd, v_air_t, v_air

    def engine(self, p_amb, throttle, active):
        st = self.stage()
        if st is None or throttle <= 0.0 or st['fuel_t'] <= 0.0:
            return 0.0, 0.0, 0.0
        loss = _clamp((p_amb / 101325.0) * (0.045 + 0.0072 * st['eps']), 0.0, 0.72)
        eta = max(0.20, 1.0 - loss)
        f_max = st['engines'] * st['thrust_kn'] * 1000.0 * eta * self.thrust_disp
        isp_eff = st['isp_vac'] * self.isp_disp * eta
        f = f_max * _clamp(throttle, 0.32, 1.0) * (active / st['engines'])
        return f, f / (isp_eff * G0), isp_eff

    def deriv(self, y, throttle, active, pitch):
        r, th, vr, vt, m = y
        rho, p, a_snd, v_air_t, v_air = self.air(r, vr, vt)
        f, mdot, _ = self.engine(p, throttle, active)
        mach = v_air / a_snd
        cd = self.cd_base + 0.28 * math.exp(-((mach - 1.05) / 0.32) ** 2)
        if mach > 1.25:
            cd += 0.13 / math.sqrt(max(0.3, mach * mach - 0.85))
        cd *= 1.0 if self.fairing else 2.75
        d = 0.5 * rho * v_air * v_air * cd * self.a_ref
        dr_, dt_ = (-d * vr / v_air, -d * v_air_t / v_air) if v_air > 1e-9 else (0.0, 0.0)
        fr, ft = f * math.sin(pitch), f * math.cos(pitch)
        return (vr, vt / r - self.v_rot / R_E,
                (fr + dr_) / m - MU / (r * r) + vt * vt / r,
                (ft + dt_) / m - vr * vt / r,
                -mdot)


def _telem(fl, t, y, max_q, g_load):
    r, th, vr, vt, m = y
    rho, p, a_snd, v_air_t, v_air = fl.air(r, vr, vt)
    st = fl.stage()
    f1, _, isp_eff = fl.engine(p, 1.0, st['engines'] if st else 1)
    fpa = math.atan2(vr, v_air_t) if v_air > 15.0 else math.pi / 2
    v_surf_t = vt - fl.v_rot * (r / R_E)
    return {
        'phase': 'ascent', 'body_id': 'earth', 't': t, 'alt_m': r - R_E, 'r_m': r, 'body_radius_m': R_E,
        'body_mu_m3_s2': MU, 'body_g_ms2': G0, 'gravity_ms2': G0, 'local_g_ms2': MU / (r * r),
        'rot_vel_ms': fl.v_rot, 'escape_vel_ms': math.sqrt(2 * MU / r), 'target_alt_m': PARKING_ALT,
        'downrange_m': th * R_E, 'v_radial_ms': vr, 'v_tangential_ms': vt, 'v_rel_tangential_ms': v_surf_t,
        'v_surface_ms': math.hypot(vr, v_surf_t), 'v_air_ms': v_air,
        'wind_shear_ms': 0.0, 'orbital_speed_ms': math.hypot(vr, vt), 'speed_ms': math.hypot(vr, vt),
        'mach': v_air / a_snd, 'dyn_pressure_pa': 0.5 * rho * v_air * v_air, 'max_q_limit_pa': fl.bp['max_q_pa'],
        'max_q_seen_pa': max_q, 'aoa_deg': 0.0, 'fpa_deg': math.degrees(fpa), 'atm_pressure_pa': p,
        'g_load': g_load, 'mass_t': m / 1000.0, 'stage_idx': fl.idx, 'stage_count': len(fl.stages),
        'stage_fuel_t': st['fuel_t'] if st else 0.0, 'engine_count': st['engines'] if st else 0,
        'single_engine_thrust_kn': st['thrust_kn'] if st else 0.0, 'min_throttle': 0.32,
        'max_thrust_kn': f1 / 1000.0, 'isp_eff_s': isp_eff, 'nozzle_eps': st['eps'] if st else 0.0,
        'fairing_attached': fl.fairing, 'launch_azimuth_deg': fl.az,
    }


def simulate_ascent(source, seed, blueprint_id='bp_starter_lifter_mk1'):
    """Fly `source` (def step(telem, mem)) through ascent; return the orbit at SECO or at the end."""
    step = load_step(source)
    fl = _Flight(blueprint(blueprint_id), seed)
    y = (R_E, 0.0, 0.0, fl.v_rot, fl.mass_t() * 1000.0)
    mem = {}
    t, max_q, g_load = 0.0, 0.0, 0.0
    burned = seco = False
    end = 'timeout'
    while t < T_MAX:
        tel = _telem(fl, t, y, max_q, g_load)
        max_q = max(max_q, tel['dyn_pressure_pa'])
        if tel['dyn_pressure_pa'] > fl.bp['max_q_pa']:
            end = 'rud_max_q'
            break
        cmd = step(tel, mem)
        if not isinstance(cmd, dict):
            end = 'vm_error'
            break
        throttle = float(cmd.get('throttle', 0.0))
        throttle = 0.0 if throttle <= 0.0 else _clamp(throttle, 0.32, 1.0)
        if cmd.get('stage_sep') and fl.idx < len(fl.stages) - 1:
            fl.idx += 1
        if cmd.get('fairing_jettison') and fl.fairing:
            fl.fairing = False
            fl.bp = dict(fl.bp, max_q_pa=14000.0) if tel['atm_pressure_pa'] > 0 else fl.bp
        y = y[:4] + (fl.mass_t() * 1000.0,)
        st = fl.stage()
        if throttle == 0.0:
            if burned:
                seco = True
                end = 'seco'
                break
            if t > 10.0:
                end = 'never_burned'
                break
        pitch = math.radians(_clamp(float(cmd.get('pitch_deg', 90.0)), -90.0, 90.0))
        active = int(_clamp(int(cmd.get('active_engines', st['engines'])), 1, st['engines']))
        k1 = fl.deriv(y, throttle, active, pitch)
        k2 = fl.deriv(tuple(a + 0.5 * DT * b for a, b in zip(y, k1)), throttle, active, pitch)
        k3 = fl.deriv(tuple(a + 0.5 * DT * b for a, b in zip(y, k2)), throttle, active, pitch)
        k4 = fl.deriv(tuple(a + DT * b for a, b in zip(y, k3)), throttle, active, pitch)
        ny = tuple(a + DT / 6.0 * (b + 2 * c + 2 * d + e) for a, b, c, d, e in zip(y, k1, k2, k3, k4))
        used_t = (y[4] - ny[4]) / 1000.0
        if used_t > 0:
            burned = True
            st['fuel_t'] = max(0.0, st['fuel_t'] - used_t)
        ny = ny[:4] + (fl.mass_t() * 1000.0,)
        if ny[0] < R_E:
            if not burned or ny[2] <= 0 and t < 5.0:
                ny = (R_E, ny[1], 0.0, ny[3], ny[4])
            else:
                y, end = ny, 'impact'
                t += DT
                break
        g_load = abs(k1[2] + MU / (y[0] ** 2) - y[3] ** 2 / y[0]) / G0
        y = ny
        t += DT
    peri, apo, ecc = _orbit(y[0], y[2], y[3])
    return {
        'periapsis_km': round(peri / 1000.0, 6), 'apoapsis_km': round(apo / 1000.0, 6) if apo != float('inf') else apo,
        'eccentricity': round(ecc, 9), 'max_q_kpa': round(max_q / 1000.0, 6), 'seco': seco,
        'end': end, 't_s': t, 'stage_idx': fl.idx,
    }
