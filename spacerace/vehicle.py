"""Compute-sat vehicle and payload design for scripts/launch_compute_sat.py. Standard library only, no network.

Lifter: bp_starter_lifter_mk1 (fixtures/starter_lifter.json). Payload: the flown compute blueprint
ancientscience-compute-1 (bp-37404, docs/DESIGN.md section 4). Orbit options come from the catalog snapshot.
"""
import json
import math
import os

from spacerace import astro

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOME = 'earth_woomera'
LIFTER_BP = 'bp_starter_lifter_mk1'
COMPUTE_BP = 'bp-37404'  # ancientscience-compute-1, registered 2026-12-12 (docs/qualification.md)
COMPUTE_MODULES = ['compute_cluster'] + ['solar_array'] * 3 + ['battery_bank'] + ['radiator'] * 2  # on frame_orbital
LOX_FRAC = {'methalox': 0.78, 'hydrolox': 0.857, 'kerolox': 0.72}  # /docs/physics stoichiometry
FUEL_OF = {'methalox': 'lch4', 'hydrolox': 'lh2', 'kerolox': 'rp1'}
MU_KM3_S2 = 398600.4418
R_EARTH_KM = 6378.0

# Orbit tradeoff (shown by --help and the dry run). Risk numbers are read live from the catalog: they move between
# snapshots (fixtures/v1_catalog.json: 8.48 % vs 8.17 %; another snapshot showed 100 % vs 0.75 %).
ORBITS = {
    'leo_return': 'default; flown (compute-sat-1). 400 km, 51.64 deg: exact direct ascent at az 46.36, '
                  'market hub (return/trade possible), but the busier node.',
    'leo_freeflyer': 'unflown. 560 km, 28.5 deg < Woomera lat 30.955: no direct ascent, az 90 leaves a residual '
                     'plane change; the ascent programs target ~200 km and do neither the raise nor the plane change.',
}


def load(name):
    with open(os.path.join(ROOT, 'fixtures', name)) as f:
        return json.load(f)


def propellant_load(blueprint=None):
    """{commodity: t} filling every stage, floored to 0.1 t so the total stays under propellant_capacity_t.

    starter_lifter.json gives 414.0 / 90.2 / 15.7 t = 519.9 t: the load the server accepted (522 t was refused).
    """
    bp = blueprint or load('starter_lifter.json')
    out = {}
    for st in bp['stages']:
        m, p = st['propellant_mass_t'], st['propellant']
        out['lox'] = out.get('lox', 0.0) + m * LOX_FRAC[p]
        out[FUEL_OF[p]] = out.get(FUEL_OF[p], 0.0) + m * (1 - LOX_FRAC[p])
    out = {c: math.floor(round(t * 10, 6)) / 10 for c, t in out.items()}
    assert sum(out.values()) <= bp['propellant_capacity_t'], out
    return out


def payload(catalog):
    """Mass and cash build cost of the compute payload kit from catalog module stats."""
    mods = {m['kind']: m for m in catalog['modules']}
    parts = [mods['frame_orbital']] + [mods[k] for k in COMPUTE_MODULES]
    pad = next(s for s in catalog['earth_spaceports'] if s['id'] == HOME)
    return {'blueprint_id': COMPUTE_BP, 'modules': COMPUTE_MODULES,
            'mass_t': round(sum(p['mass_t'] for p in parts), 3),
            'build_usd': round(sum(p['import_cost'] for p in parts) * pad['manufacturing_cost_mult']),
            'slots': len(COMPUTE_MODULES), 'slot_capacity': mods['frame_orbital']['slot_capacity']}


def orbit_option(catalog, node_id):
    """{node, az, exact, dv_plane_ms, alt_km, collision_risk_pct} for a direct ascent from HOME."""
    pad = next(s for s in catalog['earth_spaceports'] if s['id'] == HOME)
    node = next(n for n in catalog['nodes'] if n['id'] == node_id)
    el = node['orbital_elements']
    try:
        az, inc = astro.launch_azimuth(pad['lat_deg'], el['inc_deg']), el['inc_deg']
    except ValueError:  # inc below |lat|: launch due east (lowest reachable inclination), plane-change the rest
        az, inc = 90.0, abs(pad['lat_deg'])
    v = math.sqrt(MU_KM3_S2 / el['a']) * 1000.0
    return {'node': node_id, 'az': round(az, 2), 'exact': inc == el['inc_deg'],
            'dv_plane_ms': round(2 * v * math.sin(math.radians(abs(inc - el['inc_deg'])) / 2), 1),
            'alt_km': round(el['a'] - R_EARTH_KM, 1), 'collision_risk_pct': node.get('collision_risk_pct'),
            'in_corridor': pad['min_azimuth_deg'] <= az <= pad['max_azimuth_deg']}


if __name__ == '__main__':
    cat = load('v1_catalog.json')
    print('propellant', propellant_load())
    print('payload', payload(cat))
    for nid in ORBITS:
        print(orbit_option(cat, nid))
