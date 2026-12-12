"""One simulated rocket trial end to end, fully offline (no network, no POST):
autopilot.decide (Leo's rule) -> ascent twin at the kit mass -> beam site run -> P&L.

    python3 scripts/sim_trial.py [--seed N] [--risk R] [--price P] [--ticks T]

Kit: one-transmitter station (frame_orbital + solar_power_transmitter + radiator), ~7.8 t, ~$101k.
"""
import argparse
import os
import random
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, 'scripts'))
import autopilot as ap  # noqa: E402
import profit_watch as pw  # noqa: E402
from spacerace.twin import simulate_ascent  # noqa: E402
from spacerace.sim.beam_site import run_beam  # noqa: E402

KIT_T = 7.8
KIT_USD = 101_000
ASCENT = 'programs/ascent_v1.py'        # what fly.py binds (gnc-37243, stand-qualified)
SITE = 'programs/beam_site_v1b.py'
# One SPT: frame 3.0 + SPT 3.8 + radiator 1.0 t; no ROSA (bus lives on SPT storage + frame solar).
ONE_SPT = {'n_spt': 1, 'battery_kwh': 50.0 + 60.0, 'rad_cap_kw': 6.0 + 36.0 + 180.0, 'base_draw_kw': 4.0 + 1.5,
           'spt_draw_kw': 12.0, 'spt_heat_kw': 68.0, 'm_proxy_t': KIT_T}
GRANTS = {'beamed_energy': {'max_usd': 5000, 'tag': 'sim'}, 'tender': {'max_usd': 300_000}, 'deploy': True}


def wear(risk):
    return 0.002 + 0.000155 * risk


def snap(tick, risk, debris):
    node = {'collision_risk_pct': risk, 'orbital_debris_t': debris}
    sec = lambda b, s, c: {'base_price_usd': b, 'tick_world_supply': s, 'demand_capacity': c}
    return {'tick': tick, 'whoami': {'cash_usd': 2.0e6, 'net_economic_value': 2.5e6},
            'macro': {'orbital_compute': sec(620, 370, 100), 'beamed_energy': sec(480, 20, 130),
                      'zero_g_manufacturing': sec(175000, 0, 110), 'rare_metals': sec(105000, 0, 230)},
            'nodes': {'leo_return': dict(node), 'leo_freeflyer': dict(node)},
            'impacts': [], 'leaderboard': [], 'rfps': [], 'contracts': []}


def decide(seed, risk, tick=5200):
    """Synthetic in-window history: 30 reads, risk jittered around `risk`, debris <= 4 t, no jumps."""
    rng = random.Random(seed)
    h = pw.History()
    for i in range(30):
        s = snap(tick - 30 + i, max(0.0, risk + rng.uniform(-3, 3)), rng.uniform(0.5, 2.0))
        h.add(s)
    return ap.decide(s, h, [{'label': 'zerog-lifter-1', 'node_id': 'earth_woomera'}], {}, grants=GRANTS, leo_rule=True)[1]


def pnl(site, ticks, price, risk, tender=True):
    mwh = site['stats']['avg_mwh'] * ticks
    book = KIT_USD * pw.APPRAISE + ap.LIFTER_BOOK
    wear_usd = KIT_USD * pw.APPRAISE * wear(risk) * ticks * (pw.REPAIR_PARTS_FRAC if tender else 1.0)
    tender_usd = ap.TENDER_LAUNCH if tender else 0
    # ponytail: no kill-rate loss term; add book x P_kill x ticks once the rate is measured
    rev = mwh * price
    return {'mwh': mwh, 'revenue': rev, 'wear_or_repairs': wear_usd, 'book': book, 'tender_launch': tender_usd,
            'net': rev - wear_usd - book - tender_usd, 'per_tick': (rev - wear_usd) / ticks}


def trial(seed=0, risk=25.0, price=248.0, ticks=300):
    d = decide(seed, risk)
    src = open(os.path.join(ROOT, ASCENT)).read()
    asc = simulate_ascent(src, seed, payload_t=KIT_T)
    site = run_beam(open(os.path.join(ROOT, SITE)).read(), 'nominal', ticks, seed, ONE_SPT)
    p = pnl(site, ticks, price, risk)
    ok = bool(d['choice']) and asc['seco'] and site['success']
    verdict = ('GO' if ok and p['per_tick'] > 0 else 'NO-GO')
    return {'decision': d, 'ascent': asc, 'site': site, 'pnl': p, 'verdict': verdict}


def main():
    a = argparse.ArgumentParser()
    a.add_argument('--seed', type=int, default=0)
    a.add_argument('--risk', type=float, default=25.0)
    a.add_argument('--price', type=float, default=248.0)
    a.add_argument('--ticks', type=int, default=300)
    o = a.parse_args()
    r = trial(o.seed, o.risk, o.price, o.ticks)
    d, asc, st, p = r['decision'], r['ascent'], r['site'], r['pnl']
    print(f"decision: {d['action']} {(d['choice'] or {}).get('name')} why_not={d['leo_rule']['why_not']}")
    print(f"ascent ({ASCENT}, {KIT_T} t): seco={asc['seco']} end={asc['end']} "
          f"peri={asc['periapsis_km']:.1f} km apo={asc['apoapsis_km']:.1f} km")
    print(f"site ({SITE}, n_spt=1, {o.ticks} ticks): success={st['success']} reason={st['reason']} "
          f"avg_mwh/tick={st['stats']['avg_mwh']:.2f} T={st['stats']['tmin']:.0f}-{st['stats']['tmax']:.0f} K "
          f"min_health={st['stats']['min_health']:.3f}")
    print(f"P&L @ ${o.price}/MWh, risk {o.risk} %: {p['mwh']:.0f} MWh rev ${p['revenue']:,.0f} "
          f"repairs ${p['wear_or_repairs']:,.0f} book ${p['book']:,.0f} tender ${p['tender_launch']:,.0f} "
          f"net ${p['net']:,.0f} ({p['per_tick']:+,.0f}/tick operating, payback "
          f"{(p['book'] + p['tender_launch']) / p['per_tick'] if p['per_tick'] > 0 else float('inf'):,.0f} ticks)")
    print('verdict:', r['verdict'])


if __name__ == '__main__':
    main()
