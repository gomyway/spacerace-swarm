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

FREE = ('/v1/catalog', '/v1/market/macro', '/v1/market/orderbook', '/v1/rfps', '/v1/p2p/listings', '/v1/p2p/contracts',
        '/v1/company/whoami', '/v1/leaderboard', '/v1/company/stream')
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
        mwh = BEAM_KW / 1000.0 * SIM_H_PER_TICK * BEAM_COUPLING.get(nid, BEAM_COUPLING_LEO) * flux
        for kind, per_tick in (('compute', comp), ('beam', price_after(beam_sec, mwh) * mwh)):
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


# ---- Long-term launch appraisal in NEV terms (the score). docs/STRATEGY.md section 6. ----------------------------
# NEV counts cash 1:1 and active off-Earth assets at 1.10x appraised value (wrecks 0.05x), stowed kits included
# (physics.md 205). So a launch turns cash into equipment: the kit keeps NEV while healthy, wear depreciates it,
# a stow freezes it (kit-38028: flat $121,357 for 150+ ticks), and a loss leaves 5 %. Lifter + fuel are spent.
APPRAISE = 1.10               # active multiplier; also matches kit-38028 ($121k for a ~$168k kit at ~0.65 health)
WRECK = 0.05
WINDOW_RISK, WINDOW_DEBRIS = 45.0, 4.0  # guard_v2 / preflight window: the node counts as "active" ticks inside it
STOW_AT = {False: 0.80, True: 0.75}     # guard_v2 stow health without / with a tender at the node
REPAIR_PARTS_FRAC = 0.10      # est.: repair restores health for ~10 % of the value it restores (structural_parts)
LIFTER_FUEL = 284_000         # a new starter lifter + fuel (docs/STRATEGY.md)
STANDS = 3_000                # four paid autonomy stand runs per new site program
BEAM_DUTY = 0.963             # scripts/beam_design.py: 2.86 MWh/tick at the real 4 lit / 2 dark cycle vs 2.97 ideal
# Beam = the buildable one-transmitter station, blueprint bp-44947 (frame_orbital + solar_power_transmitter + radiator,
# ~7.8 t). Book = catalog import_cost x BUILD_MULT; appraise() adds APPRAISE (x1.1). ~1.43 MWh/tick in LEO.
# Not buildable: the two-transmitter kit (server refused, vacuum_only): 2.86 MWh/tick, $184,730 kit. Kept as a note only.
BUILD_MULT = 0.91             # earth_woomera manufacturing_cost_mult (scripts/beam_design.py)
BEAM_MODULES = {'frame_orbital': 34_000, 'solar_power_transmitter': 68_000, 'radiator': 9_000}  # catalog import_cost
BEAM_KIT = sum(BEAM_MODULES.values()) * BUILD_MULT                                         # $101,010
# One row per macro sector (the four resources). flow = sells every active tick; lump = one cargo returned to Earth.
RESOURCES = {
    'orbital_compute': dict(kind='flow', kit=168_400, units=COMPUTE_PFLOPS * PASS_FRAC),
    'beamed_energy': dict(kind='flow', kit=BEAM_KIT,
                          units=BEAM_KW / 1000.0 * SIM_H_PER_TICK * BEAM_COUPLING_LEO * LEO_SUNLIT_MEAN * BEAM_DUTY),
    # docs/ZEROG.md: factory kit + capsule kit + a second lifter, 3.6 t biopharma home in one reentry, inputs ~$130k.
    # Sold on the sector curve at biopharma's $241.8k/t; P(reentry ok) is a prior until two reentry stands pass.
    'zero_g_manufacturing': dict(kind='lump', kit=100_000, extra_cash=61_000 + LIFTER_FUEL + 130_000 + 4_000,
                                 tonnes=3.6, price_usd=241_800, p_ok=0.70, exposed_ticks=20),
    # Needs a lunar landing, mining and a ~11 km/s return: nothing we have reaches it (STRATEGY section 1).
    'rare_metals': dict(kind='none', why='needs lunar landing + mining + ~11 km/s reentry; no qualified vehicle'),
}
P_KILL = 0.002                # est. destruction per active tick with spike-stowing (STRATEGY: 0.1-0.3 %, 95 % <= 0.5 %)
HIT_SHARE = 0.2               # est. share of a node's recent_impacts that would land on one of our craft
# Pessimistic inputs for edge_pess_usd (docs/AUTOPILOT.md section 5, est.): kill rate x2, active fraction x0.7,
# rival supply growth x2 plus one more +37 % supply step, launch success 0.95 (a failure loses kit and lifter).
STRESS = dict(kill=2.0, active=0.7, grow=2.0, supply_step=1.37, launch_ok=0.95)
# Long-run infrastructure (infra_value_usd, est.). The model treats a stowed kit as frozen at book and not exposed
# (kit-38028: flat for 150+ ticks), so stowed infrastructure keeps its book to the score tick.
TENDER_KIT = 120_000          # est.: tender kit-38659 book before APPRAISE (bought; tender launch cost is lifter-2 + fuel)
LIFTER_HULL = 181_000         # est.: lifter-2 price without fuel (preflight.py); NEV of a spent lifter stowed, not scrapped
CHUNK = 10                    # appraise() steps this many ticks at once; tests hold it to the per-tick reference


class History:
    """Per-poll memory of free reads: node windows, impacts, macro supply, competitor assets. Learned rates feed appraise()."""

    def __init__(self, keep=400, learned=None):
        # learned: optional learn.params() output; its kill_rate[node]['mean'] and a fitted wear replace the priors.
        self.keep, self.rows, self.impacts, self.learned = keep, [], set(), learned

    def wear(self, risk_pct):
        w = (self.learned or {}).get('wear')
        if not w or len(w) < 3 or w[2] < 10:   # learn.WEAR_MIN_N: under it learn returns its fallback (= our prior)
            return wear(risk_pct)
        return max(0.0, w[0] + w[1] * min(max(risk_pct, 0.0), 100.0))

    def add(self, snap):
        nodes = snap['nodes']
        row = {'tick': snap['tick'],
               'risk': {k: (n.get('collision_risk_pct', 100.0), n.get('orbital_debris_t', 1e9)) for k, n in nodes.items()},
               'supply': {k: v.get('tick_world_supply', 0.0) for k, v in snap['macro'].items()},
               'rivals': sum(e.get('physical_off_earth_assets_value', 0.0) for e in snap.get('leaderboard', [])
                             if e.get('company_id') != US)}
        if self.rows and self.rows[-1]['tick'] == row['tick']:
            return
        self.rows = (self.rows + [row])[-self.keep:]
        for i in snap.get('impacts', []):
            self.impacts.add((i.get('id'), i.get('node_id'), i.get('tick')))

    def span(self):
        return max(1, self.rows[-1]['tick'] - self.rows[0]['tick']) if len(self.rows) > 1 else 0

    def active_frac(self, node, prior=0.5, max_risk=WINDOW_RISK):
        """Share of polls the node sat inside the deploy window: risk <= max_risk and debris <= WINDOW_DEBRIS."""
        w = [rk <= max_risk and d <= WINDOW_DEBRIS for rk, d in (r['risk'].get(node, (100.0, 1e9)) for r in self.rows)]
        return (sum(w) + prior * 20) / (len(w) + 20)  # shrink to the prior until ~20 polls exist

    def hit_rate(self, node):
        """Chance per active tick that an impact destroys our craft: P_KILL prior, updated by impacts seen at the node."""
        k = ((self.learned or {}).get('kill_rate') or {}).get(node)
        if isinstance(k, dict) and isinstance(k.get('mean'), (int, float)):
            return k['mean']
        # The catalog's impact list reaches back before our first poll: count time from the oldest impact we saw.
        first = min([self.rows[0]['tick']] + [t for _, _, t in self.impacts if t is not None]) if self.rows else 0
        n = sum(1 for _, nid, _ in self.impacts if nid == node)
        span = max(1, self.rows[-1]['tick'] - first) if self.rows else 0
        return (n * HIT_SHARE + P_KILL * 200) / (span + 200)

    def slope(self, key, sector=None):
        if len(self.rows) < 2 or not self.span():
            return 0.0
        a, b = self.rows[0], self.rows[-1]
        va, vb = (a[key], b[key]) if sector is None else (a[key].get(sector, 0), b[key].get(sector, 0))
        return (vb - va) / self.span()


def _flow(sec, units, ours, left, a, lam, w, grow, book, tender, chunk):
    """Expected (revenue, repair, health, survival, active ticks) for a flow resource, stepped `chunk` ticks at a time.
    Within a chunk price and survival are taken at its midpoint; the stow tick is found exactly."""
    base, cap = sec['base_price_usd'], sec['demand_capacity']
    k, stow = 0.65 / cap, STOW_AT[tender]
    h, alive, rev, repair, t = 1.0, 1.0, 0.0, 0.0, 0
    while t < left and h > stow + 1e-9:  # same tolerance as the per-tick reference
        n = min(chunk, left - t)
        if not tender:
            n = min(n, max(1, math.ceil((h - stow) / (a * w) - 1e-9))) if a * w > 0 else n
        q = sec['tick_world_supply'] + grow * (t + (n - 1) / 2.0)
        p_new, p_old = base / (1.0 + k * (q + units)), base / (1.0 + k * q)
        decay = 1.0 - a * lam
        mid = alive * decay ** ((n - 1) / 2.0)
        rev += mid * a * n * ((p_new * units - (p_old - p_new) * ours) * (1.0 - FEE))
        if tender:
            repair += mid * a * n * w * book * REPAIR_PARTS_FRAC
        else:
            h -= a * w * n
        alive *= decay ** n
        t += n
    return rev, repair, h, alive, t * a


def _inputs(snap, hist, resource, node, tender, stress=False):
    """(sector, ticks left, allowed risk, active fraction, kill rate, wear/tick, supply growth, kit book) for appraise().
    stress: the pessimistic case of docs/AUTOPILOT.md section 5 (STRESS); the guard's ceiling stays at today's price."""
    r, n = RESOURCES[resource], snap['nodes'].get(node, {})
    sec = snap['macro'][resource]
    left = max(0, TICKS_TOTAL - snap['tick'])
    # Allowed risk = the lower of the guard's 45 % hard cap and the break-even ceiling at today's price.
    ceiling = max_risk(snap, hist, resource, node, tender) if r['kind'] == 'flow' else WINDOW_RISK
    allowed = 0.0 if ceiling is None else min(WINDOW_RISK, ceiling)
    a = hist.active_frac(node, prior=0.5 if allowed >= WINDOW_RISK else 0.5 * allowed / WINDOW_RISK, max_risk=allowed)
    lam = hist.hit_rate(node)
    w = hist.wear(min(n.get('collision_risk_pct', 100.0), allowed))  # deployed only while risk <= allowed
    grow = max(0.0, hist.slope('supply', resource))
    if stress:
        sec = dict(sec, tick_world_supply=sec['tick_world_supply'] * STRESS['supply_step'])
        a, lam, grow = a * STRESS['active'], lam * STRESS['kill'], grow * STRESS['grow']
    return sec, left, allowed, a, lam, w, grow, r['kit'] * APPRAISE


def appraise(snap, hist, resource, node, lifter_paid=False, tender=False, ours_in_sector=0.0, chunk=CHUNK, stress=False):
    """Expected NEV change at match end from launching for `resource` to `node`.
    Synergies: a paid lifter (marginal cash), a tender at the node (repair instead of wear), and our own supply already
    selling into the sector (cannibalization). Adds edge_pess_usd: the same NEV delta under STRESS (never above the mean)."""
    r = RESOURCES[resource]
    name = (resource if node == '-' else f'{resource} to {node}') + (' (lifter paid)' if lifter_paid else '') + (' +tender' if tender else '')
    if r['kind'] == 'none':
        return dict(name=name, feasible=False, cash_usd=None, nev_delta_usd=None, edge_pess_usd=None, note=r['why'])
    sec, left, allowed, a, lam, w, grow, book = _inputs(snap, hist, resource, node, tender, stress)
    cash = r['kit'] + STANDS + (0 if lifter_paid else LIFTER_FUEL) + r.get('extra_cash', 0)
    if r['kind'] == 'lump':
        # Factory runs ~exposed_ticks, then stows (value kept); the capsule brings the cargo home once.
        alive = (1.0 - lam) ** r['exposed_ticks']
        q = sec['tick_world_supply'] + grow * min(left, 300)
        price = r['price_usd'] / (1.0 + 0.65 * (q + r['tonnes']) / sec['demand_capacity']) * (1.0 - FEE)
        rev = alive * r['p_ok'] * r['tonnes'] * price if left > r['exposed_ticks'] else 0.0
        repair, h, active = 0.0, 1.0, r['exposed_ticks']
        per_tick = None
    else:
        rev, repair, h, alive, active = _flow(sec, r['units'], ours_in_sector, left, a, lam, w, grow, book, tender, chunk)
        per_tick = round(r['units'] * price_after(sec, r['units']) - book * ((0 if tender else w) + lam))
    equip = book * h * alive + book * WRECK * (1.0 - alive)
    policy = 'deploy'
    if r['kind'] == 'flow' and rev - repair + equip < book:
        # The guard keeps a kit stowed when deploying loses NEV: launched, packed, value frozen at book.
        rev, repair, equip, alive, active, policy = 0.0, 0.0, book, 1.0, 0, 'stay stowed (deploying loses NEV)'
    if stress:  # a failed launch loses kit and lifter: only cash is spent
        return round(STRESS['launch_ok'] * (rev - repair + equip) - cash)
    nev = round(rev - repair + equip - cash)
    pess = min(nev, appraise(snap, hist, resource, node, lifter_paid, tender, ours_in_sector, chunk, stress=True))
    return dict(name=name, feasible=True, policy=policy, cash_usd=round(cash), nev_delta_usd=nev, edge_pess_usd=pess,
                revenue_usd=round(rev), equipment_end_usd=round(equip), p_survive=round(alive, 3),
                active_frac=round(a, 2), allowed_risk_pct=round(allowed, 1), active_ticks=round(active), deploy_rule_usd_per_tick=per_tick,
                note=f'hit {lam * 1000:.1f}/1000 ticks, wear {w:.4f}/tick, rival supply +{grow:.2f}/tick')


def max_risk(snap, hist, resource, node, tender=False):
    """The highest node collision risk (%) at which deploying still does not lose NEV per tick, at today's price:
    units x price - book x (wear(risk) x f + P_kill) >= 0, with f = REPAIR_PARTS_FRAC when a tender repairs the wear.
    Above it the guard should stow; None means no risk is acceptable (deploying loses money even in clean orbit)."""
    r = RESOURCES[resource]
    if r['kind'] != 'flow':
        return None
    book = r['kit'] * APPRAISE
    margin = r['units'] * price_after(snap['macro'][resource], r['units']) / book - hist.hit_rate(node)
    f = REPAIR_PARTS_FRAC if tender else 1.0
    clean, span = hist.wear(0.0), hist.wear(100.0) - hist.wear(0.0)
    if span <= 0:   # a learned fit with no risk slope: all or nothing
        return 100.0 if margin / f >= clean else None
    risk = 100.0 * (margin / f - clean) / span
    return None if risk < 0 else round(min(100.0, risk), 1)


def risk_ceilings(snap, hist):
    """Per flow resource and LEO node: the break-even risk ceiling with and without a tender, and today's risk."""
    out = []
    for res, r in RESOURCES.items():
        if r['kind'] != 'flow':
            continue
        for node in ('leo_return', 'leo_freeflyer'):
            now = snap['nodes'].get(node, {}).get('collision_risk_pct')
            out.append(dict(resource=res, node=node, risk_now=now, max_risk=max_risk(snap, hist, res, node, False),
                            max_risk_tender=max_risk(snap, hist, res, node, True)))
    return out


FLOW_LABELS = {'compute': 'orbital_compute', 'beam': 'beamed_energy'}


def tender_savings(snap, hist, node, assets):
    """Expected NEV a tender at `node` adds to our flow kits already there, to the score tick: per kit, its appraisal
    with a tender (repair at REPAIR_PARTS_FRAC instead of wear, no 0.80 stow) minus without one (wears to the stow).
    Same cash on both sides, so the gap is avoided wear plus the extra earning ticks, net of repair parts. est.: the kit
    is appraised from full health; a worn kit is closer to its stow, so this understates the gain. The row's own kit
    is excluded: its nev_delta already has it."""
    total = 0.0
    for x in assets:
        lab, h = str(x.get('label', '')).lower(), x.get('health')
        res = next((v for k, v in FLOW_LABELS.items() if k in lab), None)
        if res is None or x.get('node_id') != node or (h is not None and h <= WRECK) or 'tender' in lab:
            continue
        gain = (appraise(snap, hist, res, node, True, True)['nev_delta_usd']
                - appraise(snap, hist, res, node, True, False)['nev_delta_usd'])
        total += max(0, gain)
    return total


def infra_value(snap, hist, o, node, lifter_paid, tender, assets):
    """infra_value_usd (est.): NEV the reusable infrastructure of a row adds beyond its own mission, to the score tick.
    +tender rows: the gain on our other flow kits at the node (tender_savings), plus the tender's own book (stowed between repairs),
    counted only when some flow kit can use the tender. Rows that build a new lifter: the spent lifter stowed instead of
    scrapped keeps LIFTER_HULL x APPRAISE when the launch succeeds."""
    if not o['feasible'] or TICKS_TOTAL - snap['tick'] <= 0:
        return 0
    v = 0.0 if lifter_paid else LIFTER_HULL * APPRAISE * STRESS['launch_ok']
    if tender:
        save = tender_savings(snap, hist, node, assets)
        v += save + TENDER_KIT * APPRAISE if save > 0 else 0.0
    return round(v)


def appraisals(snap, hist, assets):
    """Every launch candidate for the four resources, with synergies read from our own assets (free stream pulse)."""
    lifter = any('lifter' in str(x.get('label', '')).lower() and str(x.get('node_id', '')).startswith('earth')
                 for x in assets)
    tenders = {x.get('node_id') for x in assets if 'tender' in str(x.get('label', '')).lower()
               and not str(x.get('node_id', '')).startswith('earth')}
    out = []
    for res in RESOURCES:
        if RESOURCES[res]['kind'] == 'none':
            out.append(dict(appraise(snap, hist, res, '-'), infra_value_usd=0))
            continue
        for node in ('leo_return', 'leo_freeflyer'):
            for paid in sorted({False, lifter}):
                for ten in ((False, True) if RESOURCES[res]['kind'] == 'flow' else (False,)):  # +tender rows show the synergy even before one is up
                    o = appraise(snap, hist, res, node, paid, ten)
                    o['infra_value_usd'] = infra_value(snap, hist, o, node, paid, ten, assets)
                    if ten and node not in tenders:
                        o['name'] += ' (needs a tender launch first)'
                    out.append(o)
    out.sort(key=lambda o: -(o['nev_delta_usd'] if o['nev_delta_usd'] is not None else -1e18))
    return out


def valuation(snap, assets):
    """Our books from free reads: cash, equipment, and where we stand against the other operators."""
    w, lb = snap['whoami'], snap.get('leaderboard', [])
    nev = sorted((e.get('net_economic_value', 0.0) for e in lb), reverse=True)
    mine = w.get('net_economic_value', 0.0)
    return {'cash_usd': round(w.get('cash_usd', 0)), 'nev_usd': round(mine),
            'equipment_usd': round(w.get('physical_off_earth_assets_value', 0)),
            'rank': 1 + sum(1 for v in nev if v > mine), 'of': len(nev),
            'median_nev_usd': round(nev[len(nev) // 2]) if nev else None,
            'rivals_in_orbit': sum(1 for e in lb if e.get('physical_off_earth_assets_value', 0) > 0 and e.get('company_id') != US),
            'assets': [{k: x.get(k) for k in ('label', 'node_id', 'health')} for x in assets]}


def assets_from_stream(client):
    """Our assemblies from the newest telemetry_pulse on the FREE company stream (never /company/telemetry)."""
    seq = (get(client, '/v1/company/whoami') or {}).get('stream_latest_seq', 0)
    pk = get(client, '/v1/company/stream', {'after_seq': max(0, seq - 64), 'limit': 200}).get('packets') or []
    pulses = [p for p in pk if p.get('kind') == 'telemetry_pulse']
    a = (pulses[-1]['data'].get('assemblies') if pulses else None) or []
    items = a.values() if isinstance(a, dict) else a
    return [{'label': x.get('label'), 'node_id': x.get('node_id') or x.get('location'), 'health': x.get('health')}
            for x in items]


def snapshot(client):
    cat = get(client, '/v1/catalog')
    nodes = {n['id']: n for n in cat['nodes']} if isinstance(cat['nodes'], list) else cat['nodes']
    rf = get(client, '/v1/rfps')
    return {'tick': cat['tick'], 'nodes': nodes, 'macro': cat['macro_economy']['sectors'],
            'rfps': rf.get('rfps', []), 'contracts': get(client, '/v1/p2p/contracts').get('contracts', []),
            'whoami': get(client, '/v1/company/whoami'), 'impacts': cat.get('recent_impacts') or [],
            'leaderboard': [e['score'] for e in get(client, '/v1/leaderboard').get('leaderboard', [])]}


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
    hist = History()
    out_dir = os.path.join(ROOT, 'data', 'profit')
    os.makedirs(out_dir, exist_ok=True)
    while True:
        try:
            snap = snapshot(client)
            rep = report(snap, evaluate(snap))
            hist.add(snap)
            assets = assets_from_stream(client)
            rep['valuation'] = valuation(snap, assets)
            rep['launch_appraisals'] = appraisals(snap, hist, assets)
            rep['risk_ceilings'] = risk_ceilings(snap, hist)
            if a.once:
                print(f"tick {rep['tick']} cash ${rep['cash_usd']:,} NEV ${rep['nev_usd']:,}")
                for o in rep['opportunities']:
                    ev = 'n/a' if o['ev_usd'] is None else f"${o['ev_usd']:,}"
                    print(f"  {'$0 ' if o['zero_cost'] else '   '}{ev:>12}  {o['name']}  | {o['note']}")
                print('zero-cost profitable now:', [o['name'] for o in rep['zero_cost_profitable']] or 'none')
                print('valuation:', json.dumps({k: v for k, v in rep['valuation'].items() if k != 'assets'}))
                print('break-even risk ceilings (deploy only below; None = loses money at any risk):')
                for c in rep['risk_ceilings']:
                    print(f"  {c['resource']:<16} {c['node']:<14} now {c['risk_now'] or 0:.1f}%  max {c['max_risk']}%  with tender {c['max_risk_tender']}%")
                print('launch appraisals (NEV change at match end; one poll of history, so rates are priors):')
                for o in rep['launch_appraisals']:
                    if not o['feasible']:
                        print(f"  {'infeasible':>11}  {o['name']:<48} {o['note']}")
                        continue
                    print(f"  {o['nev_delta_usd']:>+11,}  {o['name']:<48} {o['policy'][:11]:<11} cash {o['cash_usd']:>8,}  rev {o['revenue_usd']:>9,}"
                          f"  equip {o['equipment_end_usd']:>8,}  P(survive) {o['p_survive']}  deploy-rule {o['deploy_rule_usd_per_tick']}/tick")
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
