"""Opportunity scout: pure function over free reads. It only PROPOSES; nothing here acts, posts or fetches.

    from opportunities import opportunities      # with scripts/ on sys.path, like autopilot.py
    opportunities(snap, orderbook, rfps, ticks_left=None) -> [{kind, title, why, action: 'propose', ...structured}]

snap: {'tick', 'catalog'?: {...}, 'listings'?: [...] or {'listings': [...]}, 'contracts'?: [...], 'nodes'?: {...},
       'macro'?: sectors, 'lifter'?: {label, node_id, capacity_t}}. Any input may be None or malformed: never raises.
Structured fields for executor.execute:
    rfp:       rfp_id, payout_cap_usd, deadline_tick, service, node (+ raw 'rfp')
    rideshare: id (listing-* or p2p-*), tonnes, usd_per_t, lifter (+ raw 'proposal' for a contract)
    zero_g:    inputs [{commodity, tonnes, usd_per_t, order_id, node_id, price, quantity}]
    fleet:     kit 'beam1', site 'beam_site_v1b', tag_prefix 'ap', node, beam_usd_mwh, est_edge_usd
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import profit_watch as pw  # noqa: E402

ZERO_G_INPUTS = ('refined_rare', 'water_ice')
MINING_RFP = ('rare_metals', 'thorium_isotopes', 'thorium', 'pgms')
MINING_ORE = ('rare_earths', 'thorium_isotopes', 'pgms')
LEO_NODES = pw.LEO_CYCLE_NODES + ('sso_polar',)
POWER_KINDS = ('sustained_power', 'power_sla')
COMMS_KINDS = ('comms_coverage', 'relay_coverage')
MINING_COST = 1_280_000        # Pramod's mining plan (spacerace/mining.py): miner + delivery launches + a way home
MINING_BLOCKERS = 'NO-GO: no lunar lander / powered-descent program, no way home (export settles only on return), ~$1.28M'
_ZG = pw.RESOURCES['zero_g_manufacturing']
BEAM_BREAKEVEN = 200.0        # $/MWh: one-transmitter unit + tender break-even
BEAM1_MWH = 1.43              # MWh/tick per one-transmitter unit in LEO (bp-44947)
ZEROG_CASH = _ZG['kit'] + pw.STANDS + pw.LIFTER_FUEL + _ZG['extra_cash']   # same stack as profit_watch.appraise()


def _items(x, key):
    """A list of dicts from either a bare list or {key: [...]}."""
    if isinstance(x, dict):
        x = x.get(key)
    return [i for i in x if isinstance(i, dict)] if isinstance(x, list) else []


def _num(x, default=None):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _deposits(snap):
    """(node, ore, grade) for every mining ore with a positive grade in the catalog / node reads, if any exist."""
    out, srcs = [], []
    cat = snap.get('catalog') if isinstance(snap.get('catalog'), dict) else {}
    for nodes in (cat.get('nodes'), snap.get('nodes')):
        if isinstance(nodes, dict):
            srcs += [(k, v) for k, v in nodes.items() if isinstance(v, dict)]
        elif isinstance(nodes, list):
            srcs += [(v.get('id') or v.get('node_id'), v) for v in nodes if isinstance(v, dict)]
    for nid, n in srcs:
        for field in ('deposits', 'revealed_deposits', 'grades'):
            d = n.get(field)
            if isinstance(d, dict):
                out += [(nid, ore, g) for ore in MINING_ORE if (g := _num(d.get(ore), 0.0)) > 0]
    return sorted(set(out), key=lambda t: (str(t[0]), t[1]))


def _seeking(lst):
    text = ' '.join(str(lst.get(k) or '') for k in ('service_kind', 'kind', 'title', 'description')).lower()
    launch = 'launch' in text or 'rideshare' in text
    want = lst.get('seeking') is True or str(lst.get('side') or '').lower() in ('buy', 'seeking') or \
        any(w in text for w in ('seeking', 'wanted', 'looking for', 'need ', 'quote'))
    return launch and want and (lst.get('provider_id') or lst.get('company_id') or lst.get('seller_id')) != pw.US


def _opportunities(snap, orderbook, rfps, ticks_left):
    snap = snap if isinstance(snap, dict) else {}
    tick = _num(snap.get('tick'), 0.0)
    left = _num(ticks_left)
    left = max(0.0, pw.TICKS_TOTAL - tick) if left is None else left
    if left <= 0:
        return []
    out = []
    orders = [o for o in _items(orderbook, 'orders') if str(o.get('side') or '').lower() == 'sell']

    # Zero-g: inputs on sale anywhere unblocks the factory, but the capsule leg and two reentry stands are still open.
    zg = sorted({str(o.get('commodity')) for o in orders if o.get('commodity') in ZERO_G_INPUTS})
    if zg:
        out.append(dict(kind='zero_g', title=f"zero-g mission: {', '.join(zg)} on sale",
                        why=(f"cost ~${ZEROG_CASH:,.0f} (kit ${_ZG['kit']:,} + stands ${pw.STANDS:,} + 2 lifters/fuel "
                             f"+ inputs ~$130k + capsule), {_ZG['tonnes']} t biopharma home at ~${_ZG['price_usd']:,}/t, "
                             f"p_ok {_ZG['p_ok']}; {left:.0f} ticks left. Blockers: capsule leg unbuilt, "
                             f"two reentry stands needed"), action='propose',
                        inputs=[dict(commodity=o.get('commodity'), tonnes=_num(o.get('quantity') or o.get('remaining_quantity')),
                                     usd_per_t=_num(o.get('limit_price') or o.get('price')),
                                     order_id=o.get('order_id') or o.get('id'), node_id=o.get('node_id'),
                                     price=_num(o.get('limit_price') or o.get('price')),
                                     quantity=_num(o.get('quantity') or o.get('remaining_quantity')))
                                for o in orders if o.get('commodity') in ZERO_G_INPUTS]))

    # Mining: rare-metal delivery RFPs, ore on sale, or a surveyed deposit. Always carries Pramod's NO-GO.
    for r in _items(rfps, 'rfps'):
        dl = _num(r.get('bid_deadline_tick'))
        if dl is None or not dl > tick or r.get('my_bid'):
            continue
        kind, node = str(r.get('kind') or ''), r.get('target_node') or r.get('node_id')
        pay = _num(r.get('payout'), 0.0)
        if kind == 'commodity_delivery' and r.get('commodity') in MINING_RFP:
            out.append(dict(kind='mining', title=f"mining RFP {r.get('id')}: {r.get('quantity')} t {r.get('commodity')}",
                            why=f"payout ${pay:,.0f}, bids close tick {dl:.0f}. {MINING_BLOCKERS}", action='propose'))
        elif (kind in POWER_KINDS or kind in COMMS_KINDS) and node in LEO_NODES:
            req = (f"min_kw {r.get('min_kw')}" if kind in POWER_KINDS else f"min_bandwidth {r.get('min_bandwidth')}")
            out.append(dict(kind='rfp', title=f"bid RFP {r.get('id')}: {kind} at {node}",
                            why=f"payout ${pay:,.0f}, {req}, sustain_ticks {r.get('sustain_ticks')}, "
                                f"bids close tick {dl:.0f} (bid escrows a 10% bond)", action='propose',
                            rfp_id=r.get('id'), payout_cap_usd=pay, deadline_tick=dl, service=kind, node=node, rfp=r))
    ore = sorted({str(o.get('commodity')) for o in orders if o.get('commodity') == 'rare_earths'})
    if ore:
        out.append(dict(kind='mining', title='mining: rare_earths sell orders on the book',
                        why=f"rare_earths on sale implies a supply chain we could join. {MINING_BLOCKERS}", action='propose'))
    deps = _deposits(snap)
    if deps:
        where = ', '.join(f'{n} {o} {g:g}' for n, o, g in deps[:5])
        out.append(dict(kind='mining', title=f'mining: surveyed deposit ({where})',
                        why=f'grades revealed. {MINING_BLOCKERS}', action='propose'))

    # Rideshare demand: someone seeks launch capacity -> sell space on our lifter.
    for lst in _items(snap.get('listings'), 'listings'):
        if _seeking(lst):
            out.append(dict(kind='rideshare', title=f"sell rideshare on our lifter: listing {lst.get('id') or lst.get('listing_id')}",
                            why=f"seeking launch at {lst.get('node_id') or lst.get('destination_node') or '?'}"
                                f" (capacity {lst.get('capacity')}, price {lst.get('unit_price')}); "
                                f"publish_service_listing launch_rideshare is $0", action='propose',
                            id=f"listing-{lst.get('id') or lst.get('listing_id')}", tonnes=_num(lst.get('capacity')),
                            usd_per_t=_num(lst.get('unit_price')), lifter=snap.get('lifter')))
    for c in _items(snap.get('contracts'), 'contracts'):
        terms = c.get('terms') if isinstance(c.get('terms'), dict) else {}
        text = ' '.join(str(c.get(k) or terms.get(k) or '') for k in ('service_kind', 'kind', 'description')).lower()
        q, pay = _num(terms.get('quantity')), _num(c.get('payment'))
        if str(c.get('status') or '').lower() == 'proposed' and ('launch' in text or 'rideshare' in text) \
                and c.get('contract_id') and q and q > 0 and pay is not None and c.get('proposer_id') != pw.US:
            out.append(dict(kind='rideshare', title=f"accept rideshare contract {c['contract_id']}: {q:g} t",
                            why=f"${pay:,.0f} for {q:g} t (${pay / q:,.0f}/t), escrowed={bool(c.get('escrowed'))}",
                            action='propose', id=f"p2p-{c['contract_id']}", tonnes=q, usd_per_t=pay / q,
                            lifter=snap.get('lifter'), proposal=c))

    # Fleet: one-transmitter beam unit (bp-44947) pays when the beam price beats the tender break-even in an open window.
    out += _fleet(snap, left)
    return out


def _fleet(snap, left):
    cat = snap.get('catalog') if isinstance(snap.get('catalog'), dict) else {}
    macro = snap.get('macro') or ((cat.get('macro_economy') or {}).get('sectors') if isinstance(cat.get('macro_economy'), dict) else None)
    sec = macro.get('beamed_energy') if isinstance(macro, dict) else None
    price = _num((sec or {}).get('clearing_price_usd')) if isinstance(sec, dict) else None
    if price is None or price <= BEAM_BREAKEVEN:
        return []
    nodes = snap.get('nodes')
    nodes = {n.get('id'): n for n in nodes if isinstance(n, dict)} if isinstance(nodes, list) else nodes
    if not isinstance(nodes, dict):
        return []
    # ponytail: first open LEO node wins; rank by risk/coupling if more than one ever opens at once
    node = next((n for n in pw.LEO_CYCLE_NODES if isinstance(nodes.get(n), dict)
                 and (nodes[n].get('launch_window_open') or nodes[n].get('window_open'))), None)
    if node is None:
        return []
    edge = round((price - BEAM_BREAKEVEN) * BEAM1_MWH * left)
    return [dict(kind='fleet', title=f"fleet: one-transmitter beam unit to {node}",
                 why=f"beam ${price:,.0f}/MWh > break-even ${BEAM_BREAKEVEN:,.0f} with tender; ~{BEAM1_MWH} MWh/tick x "
                     f"{left:.0f} ticks -> edge ~${edge:,.0f}. bp-44947 never built: first build_assembly goes alone",
                 action='propose', kit='beam1', site='beam_site_v1b', tag_prefix='ap', node=node,
                 beam_usd_mwh=price, est_edge_usd=edge)]


def opportunities(snap, orderbook, rfps, ticks_left=None):
    try:
        return _opportunities(snap, orderbook, rfps, ticks_left)
    except Exception:  # noqa: BLE001 -- a scout must never take the autopilot down; malformed reads mean "nothing seen"
        return []
