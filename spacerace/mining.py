"""Mining numbers from the public catalog: what a lunar miner earns, weighs, costs, and needs to get there.

Pure functions, no network. `scripts/mining.py plan` feeds them the live catalog and prints a go/no-go.

The chain (catalog recipes): extractor digs `rare_earths` at a surface site -> processor runs `refine_rare_earths`
(1.6 t -> 0.48 t `refined_rare` + 0.3 t metals) or `enrich_thorium_fuel` (2.0 t rare_earths + 1.5 t regolith ->
0.35 t thorium) -> the product has to be physically returned to Earth to settle on the `rare_metals` curve.

UNVERIFIED (nothing here has been flown or stand-tested): that the extractor yields rate x grade of the
`extract_target`, the real grade at any site (deposits are hidden until scanned), the server's Lambert burns
for LEO -> Moon, refuelling from a spent stage in orbit, and powered descent (no program exists yet).
"""
import math

G0 = 9.80665
MU_E, R_E = 398600.4418, 6371.0
MU_M, R_M = 4904.8695, 1737.4
MOON_A_KM = 384400.0

# Starter lifter, measured on our own flights (docs/LESSONS.md, issue #5).
LIFT_CAPACITY_T = 13.5          # payload to low orbit
STAGE2_LEFTOVER_T = 12.0        # hydrolox left in stage 2 after a full-payload ascent (real flights: 12-14 t)
LAUNCH_COST_USD = 291_000       # lifter $181k + ascent propellant $110k (tick 1681 receipts)
MINER_MODULES = ('frame_mobile', 'extractor', 'processor', 'solar_array', 'radiator', 'thruster', 'propellant_tank')
RARE_EXPORTS = ('refined_rare', 'thorium_isotopes', 'pgms')
DV_MARGIN = 1.10
GRAVITY_LOSS_MS = 250.0         # powered descent from low lunar orbit, hand estimate


def modules_by_kind(catalog):
    return {m['kind']: m for m in catalog['modules']}


def recipe(catalog, rid):
    return [r for r in catalog['recipes'] if r['id'] == rid][0]


def earth_price(catalog, commodity):
    m = catalog['economy']['market']
    return m['base_prices'][commodity] * m['earth_price_multipliers'][commodity]


def chain_per_tick(catalog, grade, product='refined_rare', duty=1.0, extractors=1):
    """Tonnes of `product` per tick from `extractors` extractors on ore of `grade` (fraction rare_earths)."""
    rate = modules_by_kind(catalog)['extractor']['extraction_rate_t'] * extractors * duty
    ore = rate * grade
    if product == 'refined_rare':
        r = recipe(catalog, 'refine_rare_earths')
        runs = ore / r['inputs']['rare_earths']
    elif product == 'thorium_isotopes':
        r = recipe(catalog, 'enrich_thorium_fuel')
        # one extractor has to dig both inputs; regolith is the rest of what it lifts
        runs = min(ore / r['inputs']['rare_earths'], rate * (1.0 - grade) / r['inputs']['regolith'])
    else:
        raise ValueError(product)
    cap = modules_by_kind(catalog)['processor']['process_rate'] * duty   # recipe runs per tick, 1 processor
    runs = min(runs, cap)
    return runs * r['outputs'][product]


def revenue_per_tick(catalog, grade, product='refined_rare', duty=1.0, price=None):
    return chain_per_tick(catalog, grade, product, duty) * (price if price is not None else earth_price(catalog, product))


def miner_design(catalog, kinds=MINER_MODULES, mfg_mult=0.91):
    """Mass, cost, power and heat balance of the miner at full duty in full sun."""
    mk = modules_by_kind(catalog)
    mods = [mk[k] for k in kinds]
    frame = mods[0]
    refine = recipe(catalog, 'refine_rare_earths')
    draw = sum(m['power_draw_kw'] * (refine['energy_multiplier'] if m['kind'] == 'processor' else 1.0) for m in mods)
    heat = sum(m['heat_gen_kw'] * (refine['heat_multiplier'] if m['kind'] == 'processor' else 1.0) for m in mods)
    return {
        'modules': list(kinds),
        'slots_used': len(kinds) - 1, 'slots': frame['slot_capacity'],
        'dry_t': round(sum(m['mass_t'] for m in mods), 2),
        'cost_usd': round(sum(m['import_cost'] for m in mods) * mfg_mult),
        'gen_kw': sum(m['power_gen_kw'] for m in mods), 'draw_kw': round(draw, 1),
        'heat_kw': round(heat, 1), 'reject_kw': sum(m['heat_reject_kw'] for m in mods),
        'tank_t': sum(m['propellant_capacity_t'] for m in mods if m['kind'] in ('thruster', 'propellant_tank')),
        'isp_s': mk['thruster']['isp_s'],
    }


def lunar_landing_dv_ms(leo_alt_km=400.0, llo_alt_km=100.0):
    """Textbook LEO -> lunar surface: trans-lunar injection + lunar orbit insertion + powered descent.
    Coplanar Hohmann-style patched conic, so it is a floor; the server's Lambert will ask for more."""
    r1 = R_E + leo_alt_km
    a = (r1 + MOON_A_KM) / 2.0
    tli = math.sqrt(MU_E * (2 / r1 - 1 / a)) - math.sqrt(MU_E / r1)
    v_arrive = math.sqrt(MU_E * (2 / MOON_A_KM - 1 / a))
    v_inf = math.sqrt(MU_E / MOON_A_KM) - v_arrive
    rp = R_M + llo_alt_km
    v_circ = math.sqrt(MU_M / rp)
    loi = math.sqrt(v_inf ** 2 + 2 * MU_M / rp) - v_circ
    return {'tli': tli * 1000, 'loi': loi * 1000, 'descent': v_circ * 1000 + GRAVITY_LOSS_MS,
            'total': (tli + loi + v_circ) * 1000 + GRAVITY_LOSS_MS,
            'tof_hours': math.pi * math.sqrt(a ** 3 / MU_E) / 3600.0}


def prop_needed_t(dv_ms, dry_t, isp_s):
    return dry_t * (math.exp(dv_ms / (isp_s * G0)) - 1.0)


def delivery(design, dv_ms, margin=DV_MARGIN, capacity_t=LIFT_CAPACITY_T, leftover_t=STAGE2_LEFTOVER_T):
    """How many starter-lifter launches put the miner on the Moon. Launch 1 carries the miner (plus fuel up to
    capacity); each tanker launch carries a full load of propellant. Every stage 2 hands over its leftover."""
    need = prop_needed_t(dv_ms * margin, design['dry_t'], design['isp_s'])
    if design['dry_t'] > capacity_t:
        return {'ok': False, 'why': 'miner dry mass %.2f t is over the %.1f t lift' % (design['dry_t'], capacity_t)}
    if need > design['tank_t']:
        return {'ok': False, 'why': 'needs %.1f t of propellant, tanks hold %.1f t' % (need, design['tank_t'])}
    have = (capacity_t - design['dry_t']) + leftover_t
    launches = 1
    while have < need:
        have += capacity_t + leftover_t
        launches += 1
    return {'ok': True, 'prop_need_t': round(need, 1), 'prop_have_t': round(have, 1), 'launches': launches}


def breakeven_grade(catalog, cost_usd, ticks, product='refined_rare', duty=1.0):
    """Lowest ore grade at which `ticks` of mining pays back `cost_usd`, or None if even pure ore does not."""
    lo, hi = 0.0, 1.0
    if revenue_per_tick(catalog, hi, product, duty) * ticks < cost_usd:
        return None
    for _ in range(40):
        mid = (lo + hi) / 2.0
        if revenue_per_tick(catalog, mid, product, duty) * ticks >= cost_usd:
            hi = mid
        else:
            lo = mid
    return hi


def plan(catalog, ticks_left, grade=0.004, duty=0.5, mfg_mult=0.91, launch_cost=LAUNCH_COST_USD, return_cost=None):
    """One dict with every number and the blockers. `grade` defaults to the only published sample (0.4 %
    rare_earths at the lunar south pole, docs/protocol section 5.4). `duty` 0.5 = lunar day/night."""
    d = miner_design(catalog, mfg_mult=mfg_mult)
    dv = lunar_landing_dv_ms()
    dl = delivery(d, dv['total'])
    launches = dl.get('launches', 0)
    transit_ticks = math.ceil(dv['tof_hours'] / catalog.get('meta', {}).get('sim_hours_per_tick', 8.64)) + 4
    # the way home is not designed: assume one more launch-sized bill unless the caller knows better
    ret = launch_cost if return_cost is None else return_cost
    cost = d['cost_usd'] + launches * launch_cost + ret
    work = max(0, ticks_left - transit_ticks * 2)
    rev = {p: revenue_per_tick(catalog, grade, p, duty) for p in ('refined_rare', 'thorium_isotopes')}
    best = max(rev, key=lambda p: rev[p])
    be = breakeven_grade(catalog, cost, work, best, duty) if work else None
    blockers = []
    if not dl['ok']:
        blockers.append(dl['why'])
    if d['slots_used'] > d['slots']:
        blockers.append('%d modules on a %d-slot frame' % (d['slots_used'], d['slots']))
    if rev[best] * work < cost:
        blockers.append('at grade %.3f it earns $%.0f/tick: $%.0f over %d working ticks against $%.0f'
                        % (grade, rev[best], rev[best] * work, work, cost))
    blockers.append('no surveyed deposit: grades are hidden until a sensor_suite scan or a landed assay')
    blockers.append('no way home: export settles only on physical return to Earth (ascent ~1.9 km/s + return + reentry)')
    blockers.append('no powered-descent program, and no stand run of mine_site_v1')
    return {'design': d, 'dv_ms': {k: round(v) for k, v in dv.items()}, 'delivery': dl, 'transit_ticks': transit_ticks,
            'working_ticks': work, 'cost_usd': round(cost), 'grade': grade, 'duty': duty,
            'revenue_per_tick': {k: round(v) for k, v in rev.items()}, 'best_product': best,
            'breakeven_grade': be, 'go': len(blockers) == 0, 'blockers': blockers}
