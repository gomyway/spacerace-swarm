"""Return-capsule design and the launch_transit action that brings zero-g product home.

Pure functions that build action dicts (/docs/actions section 3 and 4); nothing here posts them.
Field names follow /docs/actions exactly because unknown fields reject the whole batch.

Mass model (ASSUMED: the docs do not say how a parametric vehicle's dry mass is summed):
  entry mass = frame module mass + stage dry mass (physics section 3 floor) + ablator + cargo
               + whatever deorbit propellant is left in the stage.
Parachutes alone land at most 14.0 t on Earth (physics 4.3), so capsule_action refuses a cargo
that puts the capsule over that with an empty deorbit stage.
"""
import math

from spacerace import twin

CHUTE_MAX_T = 14.0
NAME = 'zerog-return-capsule-mk1'
FRAME = 'frame_orbital'
HEATSHIELD = {'diameter_m': 4.5, 'ablator_mass_t': 0.25, 'lift_to_drag': 0.3, 'has_chutes': True}
# Small methalox deorbit stage: about 160 m/s at 14.5 t (560 km circular down to a 50 km perigee
# needs about 150 m/s). eps 16 keeps the stage on the 0.6 t dry-mass floor.
DEORBIT_STAGE = {'name': 'Deorbit-S1', 'propellant': 'methalox', 'propellant_mass_t': 0.65, 'engine_count': 1,
                 'thrust_per_engine_kn': 25.0, 'nozzle_expansion_ratio': 16.0, 'reusable': False, 'dry_mass_t': 0.0}
ENTRY_FPA_DEG = -3.5      # the flight stand's default interface angle; middle of the twin's safe corridor
ENTRY_PERIGEE_KM = 50.0   # deorbit ellipse perigee used for the time of flight
DESTINATION = 'earth_woomera'   # ASSUMED: the home spaceport is the landing node


def stage_dry_mass_t(stage):
    """Physical stage dry-mass floor (/docs/physics section 3), chemical, Earth-built."""
    _, tank_frac, _ = twin.PROPELLANT[stage['propellant']]
    f_total = stage['thrust_per_engine_kn'] * stage['engine_count']
    m_eng = max(f_total / 1150.0, 0.08 * stage['engine_count'])
    m_reuse = min(4.5, 0.6 + 0.012 * stage['propellant_mass_t']) if stage.get('reusable') else 0.0
    return max(0.6, stage['propellant_mass_t'] * tank_frac + m_eng
               + 0.004 * (stage['nozzle_expansion_ratio'] - 8.0) + m_reuse + 0.45)


def mass_budget(cargo_t=10.0):
    """Capsule masses in tonnes: empty-stage entry mass and the worst case with all propellant left."""
    frame_t = twin._module(FRAME)['mass_t']
    stage_t = stage_dry_mass_t(DEORBIT_STAGE)
    dry_t = frame_t + stage_t + HEATSHIELD['ablator_mass_t']
    return {'frame_t': frame_t, 'stage_dry_t': stage_t, 'ablator_t': HEATSHIELD['ablator_mass_t'],
            'cargo_t': cargo_t, 'entry_mass_t': dry_t + cargo_t,
            'entry_mass_full_prop_t': dry_t + cargo_t + DEORBIT_STAGE['propellant_mass_t'],
            'chute_margin_t': CHUTE_MAX_T - (dry_t + cargo_t)}


def twin_capsule(cargo_t=10.0):
    """The capsule dict that reentry_twin.simulate_reentry flies for this design."""
    cap = dict(HEATSHIELD)
    cap['mass_t'] = mass_budget(cargo_t)['entry_mass_t']
    return cap


def capsule_action(cargo_t=10.0):
    """design_parametric_vehicle action for the return capsule (heatshield, chutes, cargo hold)."""
    if cargo_t <= 0:
        raise ValueError('cargo_t must be positive')
    b = mass_budget(cargo_t)
    if b['entry_mass_t'] > CHUTE_MAX_T:
        raise ValueError(f"entry mass {b['entry_mass_t']:.2f} t > {CHUTE_MAX_T} t parachute limit; "
                         f"max cargo is {cargo_t + b['chute_margin_t']:.2f} t")
    return {'kind': 'design_parametric_vehicle', 'name': NAME, 'frame': FRAME,
            'stages': [dict(DEORBIT_STAGE)], 'heatshield': dict(HEATSHIELD), 'cargo_capacity_t': float(cargo_t)}


def deorbit_tof_hours(from_node='leo_freeflyer'):
    """Half the period of the deorbit ellipse from the node's orbit to the entry perigee, at least 1 h."""
    node = next(n for n in twin._catalog()['nodes'] if n['id'] == from_node)
    r_a = node['orbital_elements']['a']                     # km, circular shell
    r_p = twin.R_E / 1000.0 + ENTRY_PERIGEE_KM
    a = 0.5 * (r_a + r_p)
    half_period_h = math.pi * math.sqrt(a ** 3 / (twin.MU / 1e9)) / 3600.0
    return max(1.0, round(half_period_h, 3))                # the server accepts 1.0..200000.0


def return_launch_action(assembly_id, from_node='leo_freeflyer', cargo=None, entry_fpa_deg=ENTRY_FPA_DEG,
                         tof_hours=None, destination_node=DESTINATION):
    """launch_transit action that deorbits the capsule from `from_node` and reenters at `entry_fpa_deg`.

    `from_node` is not an action field (the assembly's own node is the origin); it only sets the
    default time of flight. `cargo` is {commodity: tonnes}.
    """
    if not -89.0 <= entry_fpa_deg <= -0.1:
        raise ValueError('entry_fpa_deg must be in -89..-0.1')
    if tof_hours is None:
        tof_hours = deorbit_tof_hours(from_node)
    if not 1.0 <= tof_hours <= 200000.0:
        raise ValueError('tof_hours must be in 1.0..200000.0')
    action = {'kind': 'launch_transit', 'assembly_id': assembly_id, 'destination_node': destination_node,
              'tof_hours': float(tof_hours), 'entry_fpa_deg': float(entry_fpa_deg)}
    if cargo:
        if any(t <= 0 for t in cargo.values()):
            raise ValueError('cargo tonnes must be positive')
        action['cargo'] = {k: float(v) for k, v in cargo.items()}
    return action
