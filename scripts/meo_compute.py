"""MEO compute satellite: fly a self-propelled compute satellite to meo_ring (clean orbit, ~1% collision risk).

Why: every kit the starter lifter can carry is too heavy to drag to MEO on the 9.9 t upper stage. This satellite
(bp-38289: frame_orbital + compute_cluster + 2 solar_array + radiator + thruster, 9.5 t) rides to leo_return, takes
the lifter's leftover hydrolox into its own tanks and climbs to meo_ring itself.

DRY RUN BY DEFAULT: prints each batch and sends nothing.

    python3 scripts/meo_compute.py plan                      # numbers + every batch, $0
    python3 scripts/meo_compute.py build    --execute --ok "Leo, issue #5 comment <url>"
    python3 scripts/meo_compute.py launch   --execute --ok ...   # refuel, bind, launch to leo_return (runs preflight)
    python3 scripts/meo_compute.py handoff  --execute --ok ...   # at leo_return: deploy, bind site, move fuel
    python3 scripts/meo_compute.py climb    --execute --ok ...   # satellite -> meo_ring
    python3 scripts/meo_compute.py scrap    --execute --ok ...   # scrap the spent lifter (cannot become debris)

Never run a paid phase without an OK on the team channel (issue #5). UNVERIFIED live: the server's real transfer
burn, deploy + refuel-from-assembly in low orbit, and thermal/power at MEO (hand calculation only).
"""
import argparse
import json
import math
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

MU = 398600.4418            # km^3/s^2
R_E = 6371.0
G0 = 9.80665
LEO, LEO_ALT_KM = 'leo_return', 400.0
MEO, MEO_ALT_KM = 'meo_ring', 20200.0
# Orbit planes from GET /v1/catalog orbital_elements (inc_deg, lon_asc_node_deg). The RAANs differ too (112 vs 45 deg),
# so the plane change is the angle between the orbit normals, ~52.6 deg, not the 3.4 deg inclination difference.
# Pure Kepler (physics.md section 3): no J2 drift, so this gap does not close with waiting.
LEO_PLANE, MEO_PLANE = (51.64, 112.0), (55.0, 45.0)


def plane_angle_deg(p1=LEO_PLANE, p2=MEO_PLANE):
    def normal(inc, raan):
        i, o = math.radians(inc), math.radians(raan)
        return (math.sin(i) * math.sin(o), -math.sin(i) * math.cos(o), math.cos(i))
    dot = sum(x * y for x, y in zip(normal(*p1), normal(*p2)))
    return math.degrees(math.acos(max(-1.0, min(1.0, dot))))


PLANE_CHANGE_DEG = plane_angle_deg()   # ~52.6 deg, done at apoapsis
ISP_S = 450.0               # catalog 'thruster'
SAT_DRY_T = 9.5
BLUEPRINT = 'bp-38289'      # ancientscience-meo-compute-1 (registered, $0)
LIFTER = 'zerog-lifter-1'   # asm-38074, on the pad at Woomera
KIT, SAT = 'meo-compute-kit-1', 'meo-compute-1'
ASCENT, SITE = 'gnc-37243', 'compute_site_v1e'
AZIMUTH = 46.36
FUEL = {'lox': 414.0, 'lch4': 90.2, 'lh2': 15.7}
LOX_FRAC = 0.857            # hydrolox
MARGIN = 1.15               # carry 15% more than the textbook burn
SAT_TANK_T = 12.0           # bp-38289 has no propellant_tank: thruster module is rated 12 t, frame's 18 t is cargo.
                            # A refuel above capacity is refused (lifter: 522 t asked of 520 t). Add a
                            # propellant_tank (+1 t, +54 t fuel) if the server refuses 12 t.


def hohmann(h1_km=LEO_ALT_KM, h2_km=MEO_ALT_KM, plane_deg=PLANE_CHANGE_DEG):
    """(delta-v m/s, time of flight hours) for a two-burn transfer with the plane change at apoapsis."""
    r1, r2 = R_E + h1_km, R_E + h2_km
    a = (r1 + r2) / 2.0
    v1, v2 = math.sqrt(MU / r1), math.sqrt(MU / r2)
    vp, va = math.sqrt(MU * (2 / r1 - 1 / a)), math.sqrt(MU * (2 / r2 - 1 / a))
    burn2 = math.sqrt(va * va + v2 * v2 - 2 * va * v2 * math.cos(math.radians(plane_deg)))
    return (vp - v1 + burn2) * 1000.0, math.pi * math.sqrt(a ** 3 / MU) / 3600.0


def prop_needed_t(dv_ms, dry_t=SAT_DRY_T, isp_s=ISP_S):
    return dry_t * (math.exp(dv_ms / (isp_s * G0)) - 1.0)


def feasible():
    """(ok, need_t): the climb's textbook fuel x MARGIN must fit the satellite tank.
    ponytail: Hohmann + plane change at apoapsis, not the server's Lambert (which scored ~5.3 km/s at its best
    window); swap in a Lambert scan over catalog elements before relying on a near-margin pass."""
    need = prop_needed_t(hohmann()[0]) * MARGIN
    return need <= SAT_TANK_T, need


def batches():
    dv, tof = hohmann()
    fuel = round(min(prop_needed_t(dv) * MARGIN, SAT_TANK_T), 1)
    lox, lh2 = round(fuel * LOX_FRAC, 2), round(fuel * (1 - LOX_FRAC), 2)
    return {
        'build': ('ancientscience-meo-build-v1', [
            {'kind': 'build_assembly', 'blueprint_id': BLUEPRINT, 'node_id': 'earth_woomera', 'packed': True, 'label': KIT}]),
        'launch': ('ancientscience-meo-launch-v1', [
            {'kind': 'refuel_assembly', 'assembly_id': LIFTER, 'lox_tonnes': FUEL['lox'], 'lch4_tonnes': FUEL['lch4'],
             'lh2_tonnes': FUEL['lh2']},
            {'kind': 'bind_flight_software', 'assembly_id': LIFTER, 'phase': 'ascent', 'program_id': ASCENT},
            {'kind': 'bind_site_autonomy', 'assembly_id': LIFTER, 'program_id': SITE},
            {'kind': 'launch_transit', 'assembly_id': LIFTER, 'destination_node': LEO, 'launch_azimuth_deg': AZIMUTH,
             'kits': [KIT], 'weather_override': False}]),
        'handoff': ('ancientscience-meo-handoff-v1', [
            {'kind': 'deploy_kit', 'kit_id': KIT, 'label': SAT},
            {'kind': 'bind_site_autonomy', 'assembly_id': SAT, 'program_id': SITE},
            {'kind': 'refuel_assembly', 'assembly_id': SAT, 'from_assembly_id': LIFTER, 'lox_tonnes': lox, 'lh2_tonnes': lh2}]),
        'climb': ('ancientscience-meo-climb-v1', [
            {'kind': 'launch_transit', 'assembly_id': SAT, 'destination_node': MEO, 'tof_hours': round(tof, 3),
             'transfer_mode': 'hohmann'}]),
        'scrap': ('ancientscience-meo-scrap-v1', [{'kind': 'scrap_assembly', 'assembly_id': LIFTER}]),
    }


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('phase', choices=['plan', 'build', 'launch', 'handoff', 'climb', 'scrap'])
    p.add_argument('--execute', action='store_true', help='send the batch (default: print only)')
    p.add_argument('--attempt', type=int, default=1, help='bump only after a refused batch (e.g. weather scrub)')
    p.add_argument('--ok', default='', help='who approved this on issue #5, with the comment link')
    a = p.parse_args()
    dv, tof = hohmann()
    need = prop_needed_t(dv)
    ok, _ = feasible()
    print(('' if ok else 'INFEASIBLE: the fuel needed exceeds the satellite tank; every paid phase refuses.\n') +
          f'plane change {PLANE_CHANGE_DEG:.1f} deg; transfer {LEO} -> {MEO}: dv {dv:.0f} m/s, tof {tof:.3f} h, satellite fuel {need:.1f} t '
          f'(carry {min(need * MARGIN, SAT_TANK_T):.1f} t, capped at the 12 t thruster rating; real lifters arrived with\n'
          f'12.2-13.9 t and LOST ~0.04 t/tick to boil-off at leo_return: run `handoff` the moment `arrived` shows)')
    b = batches()
    for name in (b if a.phase == 'plan' else [a.phase]):
        key, acts = b[name]
        print(f'\n[{name}] idempotency_key={key}')
        for x in acts:
            print('  ' + json.dumps(x))
    if a.phase == 'plan' or not a.execute:
        print('\nDRY RUN: nothing sent.')
        return
    import spacerace
    if spacerace.HOLD:
        sys.exit('refusing: HOLD (Leo, issue #5) is on. Nothing sent.')
    if not a.ok:
        sys.exit('refusing: --execute needs --ok "<who approved on issue #5, comment link>"')
    ok, need = feasible()
    if not ok and a.phase in ('build', 'launch', 'handoff', 'climb'):
        sys.exit(f'refusing: climb needs {need:.1f} t with margin but the satellite holds {SAT_TANK_T} t. Nothing sent.')
    import fly
    import preflight
    if a.phase in ('build', 'launch'):
        cat = preflight._catalog()
        if not preflight.run('compute', MEO, SITE, catalog=cat):
            sys.exit('preflight FAILED for meo_ring: nothing sent (docs/LESSONS.md)')
        stop = preflight.check_destination(cat, LEO)[:2]   # the satellite waits at leo_return for handoff
        if not all(passed for _, passed, _ in stop):
            sys.exit(f'refusing: the {LEO} stop fails the risk/debris gate: {stop}')
    key, acts = b[a.phase]
    if a.attempt > 1:
        key = f'{key}-try{a.attempt}'   # same key is deduplicated by the server; a new try needs a new key
    api = fly.Api()
    seq = api.get('/v1/company/whoami').get('stream_latest_seq', 0)
    print(f'-> {a.phase} approved by: {a.ok}')
    r = api.post('/v1/company/actions', {'idempotency_key': key, 'actions': acts})
    if isinstance(r, dict) and r.get('deduplicated'):
        sys.exit(f'server says {key} was already used: nothing new queued. Check receipts; bump --attempt only if it was refused.')
    import asyncio
    asyncio.run(api._receipts(len(acts), seq))


if __name__ == '__main__':
    main()
