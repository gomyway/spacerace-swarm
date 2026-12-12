"""Profit watch: re-rank what is profitable right now, forever, from FREE data only. Never posts, never spends.

    python3 scripts/profit_watch.py              # loop: every POLL_S, append data/profit/log.jsonl, rewrite latest.json
    python3 scripts/profit_watch.py --once       # one pass, print the table

Every request goes through get(), which refuses any path not in FREE (so /v1/company/telemetry and
/v1/company/state, the metered ones, can never be called). Numbers marked est. in docs/STRATEGY.md are estimates.
"""
import argparse
import json
import math
import os
import sys
import time

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
sys.path.insert(0, ROOT)

FREE = ('/v1/catalog', '/v1/market/macro', '/v1/rfps', '/v1/p2p/listings', '/v1/p2p/contracts',
        '/v1/company/whoami', '/v1/leaderboard')
POLL_S = 30.0                 # free endpoints cost $0 at any rate; 30 s (~12 ticks) is plenty for these decisions
US = 'co-36906'
TICKS_TOTAL = 10080
SIM_H_PER_TICK = 8.64
FEE = 0.005                   # macro clearing fee
# Deploy gate without repair at the node (docs/STRATEGY.md section 3): median risk, debris, price floor.
RISK_IN, DEBRIS_IN, PRICE_MIN = 20.0, 4.0, 200.0
PASS_FRAC = 0.66              # compute earns only during a high_gain_pass (~66% of ticks)
# Wear (measured): ~0.002 health/tick in clean LEO, ~0.0175 at 100% risk. Linear in between (est.).
WEAR_CLEAN, WEAR_FULL = 0.002, 0.0175
REPACK_AT = 0.60              # guard.py
KIT_HEALTH = 0.65             # kit-38028's health inside the kit is not visible for free (est. 0.55-0.70)
KIT_VALUE = 121_000           # physical_off_earth_assets_value while stowed (measured)
SPIKE_RATE = 1 / 160.0       # shatter spikes at leo_return, prior per tick (est., STRATEGY section 3)
COMPUTE_PFLOPS = 4.5
BEAM_KW, BEAM_COUPLING_LEO = 420.0, 0.62
BEAM_COUPLING = {'sso_polar': 0.88}                    # physics.md section 5; every other node here is LEO (0.62)
# The catalog's solar_flux is the value for this one tick. The LEO nodes cycle 1.03, 1.03, 0.95, 0.95, 0.0, 0.0
# (live ticks 3078-3090): reading it directly scores a beam satellite 1.5x too high on a lit tick and $0 on a dark
# one, so the ranking flipped every few ticks. Use the cycle mean. sso_polar showed no dark ticks (flux ~1.02).
LEO_CYCLE_NODES = ('leo_return', 'leo_freeflyer', 'leo_equatorial')
LEO_SUNLIT_MEAN = 0.66
LAUNCH_COST = {'marginal': 176_000, 'full': 460_000}   # reuse sunk lifter+fuel vs build new (docs/STRATEGY.md)


def get(client, path, params=None):
    if path not in FREE:
        raise PermissionError(f'{path} is not a free endpoint; refusing')
    status, body = client.request('GET', path, params=params)
    if status != 200:
        raise RuntimeError(f'GET {path}: HTTP {status}')
    return body


def wear(risk_pct):
    return WEAR_CLEAN + (WEAR_FULL - WEAR_CLEAN) * min(max(risk_pct, 0.0), 100.0) / 100.0


def price_after(sector, add_units):
    """P = P_base / (1 + 0.65 Q / Q_cap) with our extra supply added (physics.md section 6)."""
    q = sector['tick_world_supply'] + add_units
    return sector['base_price_usd'] / (1.0 + 0.65 * q / sector['demand_capacity']) * (1.0 - FEE)


def evaluate(snap):
    """snap: {'tick', 'nodes': {id: node}, 'macro': sectors, 'rfps': [...], 'contracts': [...], 'whoami': {...}}.
    Returns a list of opportunities: name, cost_usd, ev_usd, p_loss, zero_cost, note."""
    tick, nodes, macro = snap['tick'], snap['nodes'], snap['macro']
    left = max(0, TICKS_TOTAL - tick)
    out = []
    leo = nodes.get('leo_return', {})
    risk, debris = leo.get('collision_risk_pct', 100.0), leo.get('orbital_debris_t', 1e9)
    gate = risk <= RISK_IN and debris <= DEBRIS_IN

    # 1. Redeploy the stowed compute kit at leo_return ($0 action; the kit's value is what is at risk).
    price = price_after(macro['orbital_compute'], COMPUTE_PFLOPS)
    comp = price * COMPUTE_PFLOPS * PASS_FRAC
    gate = gate and price >= PRICE_MIN
    run = max(0.0, (KIT_HEALTH - REPACK_AT) / wear(risk))
    p_spike = 1.0 - math.exp(-SPIKE_RATE * run)
    ev = comp * run - p_spike * KIT_VALUE * 0.95
    out.append(dict(name='redeploy kit-38028 at leo_return (no tender)', cost_usd=0, ev_usd=round(ev),
                    p_loss=round(p_spike, 2), zero_cost=True, gate_open=gate,
                    note=f'{comp:.0f} $/tick for ~{run:.0f} ticks before repack at {REPACK_AT}; risk {risk:.0f}% debris {debris:.1f} t'))

    # 2. New satellites at each LEO node (paid): compute and beaming, marginal and full cost.
    beam_sec = macro['beamed_energy']
    for nid in ('leo_return', 'leo_freeflyer', 'leo_equatorial', 'sso_polar'):
        n = nodes.get(nid)
        if not n:
            continue
        r, d = n.get('collision_risk_pct', 100.0), n.get('orbital_debris_t', 1e9)
        life = min(left, (1.0 - REPACK_AT) / wear(r))
        flux = LEO_SUNLIT_MEAN if nid in LEO_CYCLE_NODES else n.get('solar_flux', LEO_SUNLIT_MEAN)
        mwh = 2 * BEAM_KW / 1000.0 * SIM_H_PER_TICK * BEAM_COUPLING.get(nid, BEAM_COUPLING_LEO) * flux
        for kind, per_tick in (('compute', comp), ('beam x2', price_after(beam_sec, mwh) * mwh)):
            for basis, cost in LAUNCH_COST.items():
                ev = per_tick * life * math.exp(-SPIKE_RATE * life) - cost
                out.append(dict(name=f'launch {kind} sat to {nid} ({basis} cost)', cost_usd=cost, ev_usd=round(ev),
                                p_loss=None, zero_cost=False, gate_open=r <= RISK_IN and d <= DEBRIS_IN,
                                note=f'{per_tick:.0f} $/tick x ~{life:.0f} ticks to repack; risk {r:.0f}% debris {d:.1f} t'))

    # 3. Open RFPs we could still bid on (bidding escrows a 10% bond; delivery is the real cost).
    for x in snap.get('rfps', []):
        if x.get('bid_deadline_tick', 0) > tick and not x.get('my_bid'):
            out.append(dict(name=f"RFP {x['id']} open ({x.get('kind')})", cost_usd=None, ev_usd=None, p_loss=None,
                            zero_cost=False, note=f"payout ${x.get('payout', 0):,.0f}, bids close tick {x['bid_deadline_tick']}"))

    # 4. License proposals addressed to us: accepting is $0 and pure income.
    for c in snap.get('contracts', []):
        st = str(c.get('status') or c.get('state') or '').lower()
        if 'propos' in st and (c.get('counterparty_id') or c.get('counterparty')) == US:
            pay = c.get('payment') or c.get('payment_usd') or 0
            out.append(dict(name=f"accept contract {c.get('id') or c.get('contract_id')}", cost_usd=0, ev_usd=round(pay),
                            p_loss=0.0, zero_cost=True, note=json.dumps(c.get('terms'))[:120]))
    out.sort(key=lambda o: -(o['ev_usd'] if o['ev_usd'] is not None else -1e12))
    return out


def snapshot(client):
    cat = get(client, '/v1/catalog')
    nodes = {n['id']: n for n in cat['nodes']} if isinstance(cat['nodes'], list) else cat['nodes']
    rf = get(client, '/v1/rfps')
    return {'tick': cat['tick'], 'nodes': nodes, 'macro': cat['macro_economy']['sectors'],
            'rfps': rf.get('rfps', []), 'contracts': get(client, '/v1/p2p/contracts').get('contracts', []),
            'whoami': get(client, '/v1/company/whoami')}


def report(snap, opps):
    w = snap['whoami']
    return {'tick': snap['tick'], 'cash_usd': round(w.get('cash_usd', 0)), 'nev_usd': round(w.get('net_economic_value', 0)),
            'zero_cost_profitable': [o for o in opps if o['zero_cost'] and (o['ev_usd'] or 0) > 0],
            'opportunities': opps}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--once', action='store_true')
    a = ap.parse_args()
    from spacerace.client import Client
    client = Client()
    out_dir = os.path.join(ROOT, 'data', 'profit')
    os.makedirs(out_dir, exist_ok=True)
    while True:
        try:
            snap = snapshot(client)
            rep = report(snap, evaluate(snap))
            if a.once:
                print(f"tick {rep['tick']} cash ${rep['cash_usd']:,} NEV ${rep['nev_usd']:,}")
                for o in rep['opportunities']:
                    ev = 'n/a' if o['ev_usd'] is None else f"${o['ev_usd']:,}"
                    print(f"  {'$0 ' if o['zero_cost'] else '   '}{ev:>12}  {o['name']}  | {o['note']}")
                print('zero-cost profitable now:', [o['name'] for o in rep['zero_cost_profitable']] or 'none')
                return
            with open(os.path.join(out_dir, 'log.jsonl'), 'a') as f:
                f.write(json.dumps(rep) + '\n')
            with open(os.path.join(out_dir, 'latest.json.tmp'), 'w') as f:
                json.dump(rep, f, indent=1)
            os.replace(os.path.join(out_dir, 'latest.json.tmp'), os.path.join(out_dir, 'latest.json'))
        except Exception as e:  # keep watching through server hiccups
            print('[profit_watch]', repr(e), file=sys.stderr, flush=True)
            if a.once:
                raise
        time.sleep(POLL_S)


if __name__ == '__main__':
    main()
