"""GEO ion beam satellite: the numbers behind blueprint bp-44427 (ancientscience-geo-beam-1). PLAN ONLY, never posts.

    python3 scripts/geo_beam.py            # live public catalog ($0)
    python3 scripts/geo_beam.py --catalog fixtures/v1_catalog.json

Idea (2026-12-12, tick ~5060): every orbit the starter lifter reaches directly was a debris field, geo_ring read
13.6 % risk, and beam coupling there is 1.00 against 0.62 in LEO. An ion engine makes the 51.7 deg plane change
affordable where hydrolox did not (see scripts/meo_compute.py).

STATUS: NOT BUILDABLE BY US. The server builds a blueprint on Earth only if it is not `vacuum_only`, and
actions.md says any electric module makes it vacuum_only. Our two-transmitter LEO design (bp-39495) was refused
with "requires Vacuum Orbital Shipyard assembly ... off-Earth BOM"; an ion_thruster hits the same rule. A build of
bp-44427 was never attempted (a success would have cost ~$154k). Kept for the record and for a team with a shipyard.
"""
import argparse
import json
import math
import os
import sys
import urllib.request

BASE = os.environ.get('SPACERACE_BASE', 'https://space-race.durableintel.com')
MU, G0 = 398600.4418, 9.80665
MODULES = ('frame_orbital', 'solar_power_transmitter', 'ion_thruster', 'radiator')
LIFT_CAPACITY_T = 13.5
MARGIN = 1.15
GEO_COUPLING, GEO_SUNLIT = 1.00, 0.97      # physics.md section 5


def plane_angle_deg(e1, e2):
    def normal(e):
        i, o = math.radians(e['inc_deg']), math.radians(e['lon_asc_node_deg'])
        return (math.sin(i) * math.sin(o), -math.sin(i) * math.cos(o), math.cos(i))
    return math.degrees(math.acos(max(-1.0, min(1.0, sum(x * y for x, y in zip(normal(e1), normal(e2)))))))


def dv_impulsive_ms(r1, r2, plane_deg):
    """Two burns, plane change at apoapsis."""
    a = (r1 + r2) / 2.0
    v1, v2 = math.sqrt(MU / r1), math.sqrt(MU / r2)
    vp, va = math.sqrt(MU * (2 / r1 - 1 / a)), math.sqrt(MU * (2 / r2 - 1 / a))
    return (vp - v1 + math.sqrt(va * va + v2 * v2 - 2 * va * v2 * math.cos(math.radians(plane_deg)))) * 1000.0


def dv_spiral_ms(r1, r2, plane_deg):
    """Edelbaum low-thrust spiral with plane change: the worst case for a 20 N engine."""
    v0, v1 = math.sqrt(MU / r1), math.sqrt(MU / r2)
    return math.sqrt(v0 * v0 + v1 * v1 - 2 * v0 * v1 * math.cos(math.pi / 2 * math.radians(plane_deg))) * 1000.0


def plan(catalog, src='leo_return', price=None):
    mk = {m['kind']: m for m in catalog['modules']}
    el = {n['id']: n['orbital_elements'] for n in catalog['nodes']}
    mods = [mk[k] for k in MODULES]
    dry = sum(m['mass_t'] for m in mods)
    isp = mk['ion_thruster']['isp_s']
    gen = mk['solar_power_transmitter']['power_gen_kw']
    plane = plane_angle_deg(el[src], el['geo_ring'])
    out = {'modules': list(MODULES), 'dry_t': round(dry, 2), 'cost_usd': round(sum(m['import_cost'] for m in mods) * 0.91),
           'heat_kw': sum(m['heat_gen_kw'] for m in mods), 'reject_kw': sum(m['heat_reject_kw'] for m in mods),
           'plane_deg': round(plane, 1), 'cases': {}}
    for name, dv in (('impulsive', dv_impulsive_ms(el[src]['a'], el['geo_ring']['a'], plane)),
                     ('spiral', dv_spiral_ms(el[src]['a'], el['geo_ring']['a'], plane))):
        xenon = dry * (math.exp(dv * MARGIN / (isp * G0)) - 1.0)
        thrust_n = 1.3 * gen / (isp * G0) * 1000.0                       # physics.md jet-power cap
        ticks = (dry + xenon) * 1000.0 * dv / thrust_n / (catalog.get('meta', {}).get('sim_hours_per_tick', 8.64) * 3600)
        out['cases'][name] = {'dv_ms': round(dv), 'xenon_t': round(xenon, 2), 'total_t': round(dry + xenon, 2),
                              'fits': dry + xenon <= LIFT_CAPACITY_T, 'transfer_ticks': round(ticks)}
    mwh = gen * catalog.get('meta', {}).get('sim_hours_per_tick', 8.64) / 1000.0 * GEO_COUPLING * GEO_SUNLIT
    out['mwh_per_tick'] = round(mwh, 2)
    if price is None:
        price = catalog.get('macro_economy', {}).get('sectors', {}).get('beamed_energy', {}).get('clearing_price_usd')
    out['usd_per_tick'] = round(mwh * price) if price else None
    out['buildable_on_earth'] = False
    out['why_not'] = 'ion_thruster is an electric module: the blueprint is vacuum_only and needs an orbital shipyard'
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--catalog')
    ap.add_argument('--src', default='leo_return')
    a = ap.parse_args(argv)
    if a.catalog:
        cat = json.load(open(a.catalog))
    else:
        with urllib.request.urlopen(BASE + '/v1/catalog', timeout=60) as resp:
            cat = json.loads(resp.read())
    print(json.dumps(plan(cat, a.src), indent=1))
    return 2


if __name__ == '__main__':
    sys.exit(main())
