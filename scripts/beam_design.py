"""Two-transmitter beam satellite: mass, cost, power/thermal and earnings from the catalog. Free, posts nothing.

    python3 scripts/beam_design.py                                   # live catalog (public, $0)
    python3 scripts/beam_design.py --catalog fixtures/v1_catalog.json --price 366
    python3 scripts/beam_design.py --site beam_site_v1               # once Alan's programs/beam_site_v1.py is on main

Design to fly (Alan, issue #5): frame_orbital + 2 x solar_power_transmitter + 2 x radiator + 1 x solar_array, 13.45 t.
Pramod's first design (2 transmitters + 1 radiator, 11.6 t) is kept for comparison. The numbers in docs/BEAM.md come
from this script. Power and thermal use spacerace/sim/site.py (the surrogate the compute site programs were tuned on)
with the transmitter pair in place of the compute cluster; Alan's spacerace/sim/beam_site.py is the authority once it
is on main. The site program to FLY is beam_site_v1 (Alan); compute_site_v2 is only the default here because it is the
one on main today.
"""
import argparse
import json
import os
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
sys.path.insert(0, ROOT)

from spacerace.sim import site as site_sim  # noqa: E402
from spacerace.sim.site import TICK_H, run_site  # noqa: E402

COUPLING = {'geo_ring': 1.00, 'meo_ring': 0.88, 'sso_polar': 0.88}     # docs/server/physics.md section 5; LEO 0.62
LEO_COUPLING, LEO_SUNLIT = 0.62, 0.66
BUILD_MULT = 0.91                # earth_woomera manufacturing_cost_mult (bp-37900 cost $113,750 = $125,000 x 0.91)
LIFTER_CARGO_T = 13.5
LIFTER_USD = 199_089 * BUILD_MULT          # fixtures/starter_lifter.json import_cost
INSURANCE = 0.08                 # build_assembly insured: true (+8 % premium, 45 % RUD payout)
STANDS_USD = 3_000               # four paid autonomy stand runs for the site program
VARIANTS = {
    'beam-2T-2R-1S': ['solar_power_transmitter', 'solar_power_transmitter', 'radiator', 'radiator', 'solar_array'],
    'beam-2T-1R': ['solar_power_transmitter', 'solar_power_transmitter', 'radiator'],
}
FRAME = 'frame_orbital'
SCENARIOS = ('nominal', 'cme_storm', 'high_heat', 'kessler_debris', 'orbital_conjunction', 'coolant_leak')


def load_catalog(path=None):
    if path:
        with open(path) as f:
            return json.load(f)
    import requests
    from spacerace.client import base_url
    r = requests.get(base_url() + '/v1/catalog', timeout=20)
    r.raise_for_status()
    return r.json()


def bus(cat, modules, frame=FRAME):
    """Sum the catalog rows into the totals a blueprint has."""
    by = {m['kind']: m for m in cat['modules']}
    rows = [by[frame]] + [by[k] for k in modules]
    tx = [by[k] for k in modules if k == 'solar_power_transmitter']
    tot = lambda key, src=rows: sum(m[key] for m in src)
    return {
        'modules': [frame] + list(modules), 'slots_used': len(modules), 'slots': by[frame]['slot_capacity'],
        'mass_t': tot('mass_t'), 'cost_usd': tot('import_cost') * BUILD_MULT,
        'gen_kw': tot('power_gen_kw'), 'draw_kw': tot('power_draw_kw'), 'heat_kw': tot('heat_gen_kw'),
        'reject_kw': tot('heat_reject_kw'), 'storage_kwh': tot('storage_kwh'),
        'tx_gen_kw': tot('power_gen_kw', tx), 'tx_draw_kw': tot('power_draw_kw', tx), 'tx_heat_kw': tot('heat_gen_kw', tx),
    }


def bus_power_kw(b):
    """What powers the bus. With a solar_array aboard, only non-transmitter generation (the conservative reading of
    Alan's note that all transmitter output goes into the beam); with none, the transmitter output has to."""
    own = b['gen_kw'] - b['tx_gen_kw']
    return (own, 'solar_array only (transmitter output all beamed)') if own > 0 else \
        (b['gen_kw'], 'transmitter output (no solar_array aboard)')


def sim_assembly(b):
    """The bus in run_site terms: the transmitter pair is the duty-scaled load, the rest is base load."""
    return {'solar_kw': bus_power_kw(b)[0], 'battery_kwh': b['storage_kwh'], 'rad_cap_kw': b['reject_kw'],
            'base_draw_kw': b['draw_kw'] - b['tx_draw_kw'], 'base_heat_kw': b['heat_kw'] - b['tx_heat_kw'],
            'compute_kw': b['tx_draw_kw'], 'compute_heat_kw': b['tx_heat_kw'], 'pflops': 0.0, 'm_proxy_t': b['mass_t']}


def mwh_per_tick(b, node_id, lit_duty=LEO_SUNLIT):
    """Mean beamed MWh per tick: array output x tick hours x orbital coupling x mean(solar flux x delivered duty).

    lit_duty is 0.66 for a LEO bus at full duty in every lit tick (4 lit ticks in 6, flux about 0.99)."""
    return b['tx_gen_kw'] * TICK_H / 1000.0 * COUPLING.get(node_id, LEO_COUPLING) * lit_duty


# Live catalog, ticks 3078-3090 (2026-12-12): leo_return and leo_freeflyer solar_flux runs a 6-tick cycle,
# 1.03, 1.03, 0.95, 0.95, 0.0, 0.0. So a LEO bus sees two fully dark ticks (17.3 h) in every six; the mean is 0.66.
LEO_FLUX_CYCLE = (1.03, 1.03, 0.95, 0.95, 0.0, 0.0)


def _leo_cycle(schedule):
    """Wrap site._schedule so each tick is fully lit or fully dark, as the live LEO nodes are."""
    def wrapped(scenario, ticks, rng):
        env, storms, conj = schedule(scenario, ticks, rng)
        for k, e in enumerate(env):
            flux = LEO_FLUX_CYCLE[k % 6]
            dark = flux == 0.0
            hot = scenario == 'high_heat'
            e.update(sun=0.0 if dark else 1.0, flux=flux * (1.05 if hot else 1.0),
                     ttl=(6 - k % 6) if dark else (4 - k % 6))
            if not hot:
                e.update(sink=195.0 if dark else rng.uniform(245.0, 265.0))
                e.update(env=e['sink'] + 10.0)
        return env, storms, conj
    return wrapped


def site_table(source, b, seeds=5, ticks=72, eclipse=True):
    out = {}
    keep = site_sim._schedule
    if eclipse:
        site_sim._schedule = _leo_cycle(keep)
    try:
        return _site_table(source, b, seeds, ticks)
    finally:
        site_sim._schedule = keep


def _site_table(source, b, seeds, ticks):
    out = {}
    for sc in SCENARIOS:
        runs = [run_site(source, sc, ticks=ticks, seed=s, assembly=sim_assembly(b)) for s in range(seeds)]
        out[sc] = {'min_health': min(r['stats']['min_health'] for r in runs),
                   'tmax_k': max(r['stats']['tmax'] for r in runs), 'tmin_k': min(r['stats']['tmin'] for r in runs),
                   'duty': sum(r['stats']['avg_delivered_duty'] for r in runs) / seeds,
                   'min_batt_pct': min(r['stats']['min_batt_pct'] for r in runs),
                   'brownout_ticks': sum(1 for r in runs for t in r['trace'] if t['batt_pct'] <= 0.5),
                   'ticks': sum(len(r['trace']) for r in runs),
                   'lit_duty': sum(sum(t['delivered'] * LEO_FLUX_CYCLE[t['tick'] % 6] for t in r['trace'])
                                   / max(1, len(r['trace'])) for r in runs) / seeds,
                   'ok': all(r['success'] for r in runs)}
    return out


def beam_price(cat, extra_mwh=0.0):
    s = cat['macro_economy']['sectors']['beamed_energy']
    q, cap = s['tick_world_supply'] + extra_mwh, s['demand_capacity']
    return s['base_price_usd'] / (1.0 + 0.65 * q / cap)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--catalog', help='offline catalog JSON instead of GET /v1/catalog')
    p.add_argument('--site', default='compute_site_v2', help='programs/<site>.py to run in the sim')
    p.add_argument('--price', type=float, help='beamed_energy $/MWh (default: the catalog clearing price)')
    p.add_argument('--fuel-usd', type=float, default=93_000, help='lifter fuel at Woomera (economy.fuel_cost today)')
    a = p.parse_args()
    cat = load_catalog(a.catalog)
    src = open(os.path.join(ROOT, 'programs', a.site + '.py')).read()
    sector = cat['macro_economy']['sectors']['beamed_energy']
    price = a.price or sector['clearing_price_usd']
    left = cat['meta']['default_match_ticks'] - cat['tick']
    print(f'catalog tick {cat["tick"]}, {left} ticks left, beamed_energy ${price:.0f}/MWh '
          f'(world supply {sector["tick_world_supply"]:.1f} of {sector["demand_capacity"]:.0f} MWh/tick)')
    print(f'site program in the sim: {a.site}' + ('' if a.site.startswith('beam_site') else
          '  (NOT the one to fly: beam_site_v1, Alan\'s, is; rerun with --site beam_site_v1 once it is on main)'))
    by = {m['kind']: m for m in cat['modules']}
    for name, mods in VARIANTS.items():
        b = bus(cat, mods)
        print(f'\n== {name}')
        for kind in b['modules']:
            m = by[kind]
            print(f'  {kind:24s} {m["mass_t"]:5.2f} t  ${m["import_cost"]:>7,.0f}  gen {m["power_gen_kw"]:5.0f}  draw {m["power_draw_kw"]:5.1f}  '
                  f'heat {m["heat_gen_kw"]:5.0f}  reject {m["heat_reject_kw"]:5.0f} kW  storage {m["storage_kwh"]:4.0f} kWh')
        insured = b['cost_usd'] * (1 + INSURANCE)
        print(f'mass {b["mass_t"]:.2f} t (lifter carries {LIFTER_CARGO_T} t, {LIFTER_CARGO_T - b["mass_t"]:.2f} t spare), '
              f'kit ${b["cost_usd"]:,.0f} (x{BUILD_MULT}), insured ${insured:,.0f}, slots {b["slots_used"]}/{b["slots"]}')
        own, how = bus_power_kw(b)
        print(f'power: transmitters {b["tx_gen_kw"]:.0f} kW, bus powered by {how}: {own:.0f} kW, draw {b["draw_kw"]:.1f} kW '
              f'({b["draw_kw"] - b["tx_draw_kw"]:.1f} kW with transmitters off), storage {b["storage_kwh"]:.0f} kWh')
        print(f'thermal: heat {b["heat_kw"]:.0f} kW, reject cap {b["reject_kw"]:.0f} kW')
        table = site_table(src, b)
        for sc, r in table.items():
            print(f'  {sc:20s} min health {r["min_health"]:.2f}  T {r["tmin_k"]:.0f}..{r["tmax_k"]:.0f} K  '
                  f'lit duty {r["lit_duty"]:.2f}  battery-empty ticks {r["brownout_ticks"]}/{r["ticks"]}  '
                  f'{"ok" if r["ok"] else "FAIL"}')
        duty = table['nominal']['lit_duty']
        marginal = insured + STANDS_USD                       # lifter and fuel are already paid (zerog-lifter-1)
        all_in = insured + STANDS_USD + LIFTER_USD + a.fuel_usd
        mwh = mwh_per_tick(b, 'leo_return', duty)             # leo_freeflyer has the same 0.62 coupling
        after = beam_price(cat, mwh)
        print(f'earnings at leo_return (coupling {LEO_COUPLING}, mean lit duty {duty:.2f}): {mwh:.2f} MWh/tick; '
              f'our own supply moves the price ${sector["clearing_price_usd"]:.0f} -> ${after:.0f}')
        for label, pr in (('today', price), ('half ', price / 2)):
            rev = mwh * pr * (1 - 0.005)
            print(f'  {label} ${pr:.0f}/MWh: ${rev:,.0f}/tick; payback {marginal / rev:,.0f} ticks on new money ${marginal:,.0f}, '
                  f'{all_in / rev:,.0f} ticks all-in ${all_in:,.0f}; to match end ${rev * left:,.0f}')


if __name__ == '__main__':
    main()
