"""Fleet economics: which revenue satellites to launch, how many, in what order. Pure, offline.

Sources: /docs/physics section 5 (compute_cluster 4.5 PFLOPs x junction factor x dish pass; solar_power_transmitter
MWh/tick x LEO coupling 0.62 x eclipse duty ~0.66; 8.64 h ticks), section 6 (P = P_base / (1 + 0.65 Q/Q_cap)),
/docs/actions 4.6 (draw_credit 2% fee + 0.00015/tick, $2.5M ceiling post-orbit), build_assembly (-62% on Stage 1
with a RecoveredBoosterCore). Costs from catalog import_cost x home manufacturing_cost_mult (0.91 at Woomera:
reproduces the observed lifter $181,171 and compute kit $168,350).

    python3 -m spacerace.fleet_econ --macro macro.json --cash 3400000 --ticks-left 8700 [--credit] [--json]
"""
import argparse
import json
import os

from spacerace import economy

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_CATALOG = os.path.join(ROOT, 'fixtures', 'v1_catalog.json')
DEFAULT_LIFTER = os.path.join(ROOT, 'fixtures', 'starter_lifter.json')

TICK_HOURS = 8.64
PFLOPS_PER_CLUSTER = 4.5
LEO_COUPLING = 0.62
LEO_ECLIPSE = 0.66
PASS_FRAC = 0.66          # one Earth dish: +-118 deg cone / 360 deg
JUNCTION = 1.0            # compute junction factor, 218..335 K
SLOPE = 0.65
FUEL_ORDER = (('lox', 414.0), ('lch4', 90.2), ('lh2', 15.7))
FUEL_CALIBRATION = 103406.0 / 91709.03  # observed lifter-2 fuel receipt / economy.fuel_cost mid estimate
BOOSTER_DISCOUNT = 0.62
CREDIT_FEE = 0.02
CREDIT_INTEREST = 0.00015
CREDIT_CEILING = 2_500_000.0
RESERVE = 600_000.0
CADENCE = 150             # ticks between launches (one pad, serial pipeline: ~6 min at 2.5 s/tick)
LEAD = 150                # build -> fuel -> launch -> deploy, ticks until a satellite sells

SAT_TYPES = {
    'compute': {'blueprint': 'bp-37404', 'sector': 'orbital_compute',
                'modules': ['frame_orbital', 'compute_cluster'] + ['solar_array'] * 3 + ['battery_bank']
                + ['radiator'] * 2},
    'beam': {'blueprint': None, 'sector': 'beamed_energy',  # blueprint from the 'beam' builder
             'modules': ['frame_orbital'] + ['solar_power_transmitter'] * 2 + ['radiator'] * 2},
}


def sectors(macro):
    return (macro.get('macro_economy') or {}).get('sectors') or macro['sectors']


def price(sector, q_world):
    return sector['base_price_usd'] / (1.0 + SLOPE * q_world / sector['demand_capacity'])


def _modules(catalog):
    return {m['kind']: m for m in catalog['modules']}


def mfg_mult(catalog, spaceport_id=economy.HOME_SPACEPORT_ID):
    return next(float(s['manufacturing_cost_mult']) for s in catalog['earth_spaceports'] if s['id'] == spaceport_id)


def units_per_tick(sat, catalog, pass_frac=PASS_FRAC):
    """Units sold per tick: PFLOP-tick for compute, MWh for beaming."""
    kinds = SAT_TYPES[sat]['modules']
    if sat == 'compute':
        return kinds.count('compute_cluster') * PFLOPS_PER_CLUSTER * JUNCTION * pass_frac
    kw = sum(_modules(catalog)[k]['power_gen_kw'] for k in kinds if k == 'solar_power_transmitter')
    return kw * TICK_HOURS / 1000.0 * LEO_COUPLING * LEO_ECLIPSE * pass_frac


def launch_cost(sat, catalog, lifter, booster_recovered=False):
    """dict lifter / fuel / kit / total USD for one launch of a packed kit on a new Starter Lifter."""
    mods, mult = _modules(catalog), mfg_mult(catalog)
    kit = sum(mods[k]['import_cost'] for k in SAT_TYPES[sat]['modules']) * mult
    lift = lifter['import_cost'] * mult
    if booster_recovered:  # ponytail: Stage 1 share of build cost approximated by its dry-mass share
        dry = [s['dry_mass_t'] for s in lifter['stages']]
        lift *= 1 - BOOSTER_DISCOUNT * dry[0] / sum(dry)
    order = [{'kind': 'spot_trade', 'node_id': 'earth', 'commodity': c, 'delta_tonnes': t} for c, t in FUEL_ORDER]
    fuel = economy.fuel_cost(catalog, order) * FUEL_CALIBRATION
    return {'lifter': lift, 'fuel': fuel, 'kit': kit, 'total': lift + fuel + kit}


def our_revenue(sector, existing_units, launches, start, end):
    """Our USD in one sector over ticks [start, end). launches = [(online_tick, units)]; each new unit also
    adds to world supply (existing units are already inside tick_world_supply)."""
    q0, ours, extra, t, total = sector['tick_world_supply'], existing_units, 0.0, 0, 0.0
    for t_on, u in sorted(launches) + [(end, 0.0)]:
        lo, hi = max(t, start), min(t_on, end)
        if hi > lo:
            total += (hi - lo) * ours * price(sector, q0 + extra)
        if t_on >= end:
            break
        ours, extra, t = ours + u, extra + u, t_on
    return total


def sat_summary(macro, catalog, lifter, ticks_left, pass_frac=PASS_FRAC, booster_recovered=False):
    """Standalone economics of one more satellite of each type at today's macro."""
    out = {}
    for sat, spec in SAT_TYPES.items():
        sec = sectors(macro)[spec['sector']]
        u = units_per_tick(sat, catalog, pass_frac)
        p = price(sec, sec['tick_world_supply'] + u)
        rev = u * p
        cost = launch_cost(sat, catalog, lifter, booster_recovered)
        live = max(0, ticks_left - LEAD)
        out[sat] = {'units_per_tick': u, 'price_usd': p, 'rev_per_tick': rev, 'cost': cost,
                    'payback_ticks': cost['total'] / rev if rev > 0 else float('inf'),
                    'total_value': rev * live - cost['total']}
    return out


def plan(macro, catalog, lifter, cash, ticks_left, existing=None, reserve=RESERVE, credit=False,
         credit_ceiling=CREDIT_CEILING, cadence=CADENCE, lead=LEAD, pass_frac=PASS_FRAC,
         booster_recovered=False, types=tuple(SAT_TYPES)):
    """Greedy launch schedule: at each pad slot pick the type with the largest positive marginal value
    (fleet revenue with it minus without, own supply included, minus launch and credit cost). Cash at each slot
    = cash + fleet revenue earned so far - spend + credit drawn. Returns (launches, totals)."""
    existing = existing or {}
    secs = sectors(macro)
    units = {s: units_per_tick(s, catalog, pass_frac) for s in types}
    costs = {s: launch_cost(s, catalog, lifter, booster_recovered)['total'] for s in types}
    by_sector = {SAT_TYPES[s]['sector']: [] for s in types}
    base_units = {sec: sum(units_per_tick(s, catalog, pass_frac) * n for s, n in existing.items()
                           if SAT_TYPES[s]['sector'] == sec) for sec in by_sector}

    def revenue(sec, launches, start, end):
        return our_revenue(secs[sec], base_units[sec], launches, start, end)

    out, spent, drawn = [], 0.0, 0.0
    while True:
        start = len(out) * cadence
        online = start + lead
        if online >= ticks_left:
            break
        earned = sum(revenue(sec, ls, 0, start) for sec, ls in by_sector.items())
        free = cash + earned - spent + drawn - reserve
        best = None
        for s in types:
            sec = SAT_TYPES[s]['sector']
            ls = by_sector[sec]
            marginal = revenue(sec, ls + [(online, units[s])], 0, ticks_left) - revenue(sec, ls, 0, ticks_left)
            draw = max(0.0, costs[s] - max(free, 0.0))
            if draw and (not credit or drawn + draw > credit_ceiling):
                continue
            # ponytail: credit held to end of play (conservative); repay-from-revenue schedule if credit is used
            credit_cost = draw * (CREDIT_FEE + CREDIT_INTEREST * (ticks_left - start))
            net = marginal - costs[s] - credit_cost
            if net > 0 and (best is None or net > best['marginal_value']):
                best = {'n': len(out) + 1, 'type': s, 'blueprint': SAT_TYPES[s]['blueprint'], 'start_tick': start,
                        'online_tick': online, 'cost': costs[s], 'marginal_revenue': marginal,
                        'credit_draw': draw, 'credit_cost': credit_cost, 'marginal_value': net}
        if best is None:
            break
        by_sector[SAT_TYPES[best['type']]['sector']].append((online, units[best['type']]))
        spent += best['cost']
        drawn += best['credit_draw']
        best['cash_after'] = cash + earned - spent + drawn
        best['price_after'] = price(secs[SAT_TYPES[best['type']]['sector']],
                                    secs[SAT_TYPES[best['type']]['sector']]['tick_world_supply']
                                    + sum(u for _, u in by_sector[SAT_TYPES[best['type']]['sector']]))
        out.append(best)
    totals = {'launches': len(out), 'spend': spent, 'credit_drawn': drawn,
              'counts': {s: sum(1 for x in out if x['type'] == s) for s in types},
              'net_value': sum(x['marginal_value'] for x in out)}
    return out, totals


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--macro', required=True)
    ap.add_argument('--cash', type=float, required=True)
    ap.add_argument('--ticks-left', type=int, required=True)
    ap.add_argument('--catalog', default=DEFAULT_CATALOG)
    ap.add_argument('--lifter', default=DEFAULT_LIFTER)
    ap.add_argument('--reserve', type=float, default=RESERVE)
    ap.add_argument('--credit', action='store_true', help='allow draw_credit up to --credit-ceiling')
    ap.add_argument('--credit-ceiling', type=float, default=CREDIT_CEILING)
    ap.add_argument('--existing', default='compute=1', help='satellites already selling, e.g. compute=1,beam=0')
    ap.add_argument('--cadence', type=int, default=CADENCE)
    ap.add_argument('--lead', type=int, default=LEAD)
    ap.add_argument('--pass-frac', type=float, default=PASS_FRAC)
    ap.add_argument('--booster-recovered', action='store_true')
    ap.add_argument('--types', default=','.join(SAT_TYPES))
    ap.add_argument('--json', action='store_true')
    a = ap.parse_args(argv)
    with open(a.macro) as f:
        macro = json.load(f)
    with open(a.catalog) as f:
        catalog = json.load(f)
    with open(a.lifter) as f:
        lifter = json.load(f)
    existing = {k: int(v) for k, v in (p.split('=') for p in a.existing.split(',') if p)}
    summary = sat_summary(macro, catalog, lifter, a.ticks_left, a.pass_frac, a.booster_recovered)
    launches, totals = plan(macro, catalog, lifter, a.cash, a.ticks_left, existing, a.reserve, a.credit,
                            a.credit_ceiling, a.cadence, a.lead, a.pass_frac, a.booster_recovered,
                            tuple(a.types.split(',')))
    if a.json:
        print(json.dumps({'summary': summary, 'launches': launches, 'totals': totals}, indent=1))
        return
    for s, x in summary.items():
        c = x['cost']
        print(f"{s:8s} {x['units_per_tick']:.2f} u/tick @ ${x['price_usd']:.0f} = ${x['rev_per_tick']:,.0f}/tick | "
              f"cost ${c['total']:,.0f} (lifter {c['lifter']:,.0f} fuel {c['fuel']:,.0f} kit {c['kit']:,.0f}) | "
              f"payback {x['payback_ticks']:.0f} ticks | value ${x['total_value']:,.0f}")
    print(f"\n{'#':>3} {'type':8s} {'start':>6} {'online':>6} {'cost':>9} {'credit':>9} {'value':>11} {'cash_after':>11} {'price':>6}")
    for x in launches:
        print(f"{x['n']:>3} {x['type']:8s} {x['start_tick']:>6} {x['online_tick']:>6} {x['cost']:>9,.0f} "
              f"{x['credit_draw']:>9,.0f} {x['marginal_value']:>11,.0f} {x['cash_after']:>11,.0f} {x['price_after']:>6.0f}")
    print(f"\ntotal: {totals['counts']} spend ${totals['spend']:,.0f} credit ${totals['credit_drawn']:,.0f} "
          f"net value ${totals['net_value']:,.0f}")


if __name__ == '__main__':
    main()
