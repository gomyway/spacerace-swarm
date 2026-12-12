"""Economy track: pure calculators over the /v1/catalog snapshot (CONTRACTS.md section 3, Track economy).

Every function returns action dicts, directive-shaped dicts or numbers. Nothing here posts, opens a
socket or reads a URL: control.dispatch (infra) is the only path from these dicts to the server.
Caps are from /docs/actions section 1 (spot_trade <= 500 t), section 3 (StageSpec, share_bps) and
section 4.6 (rfp_bid 35..100 percent of ceiling).
"""

import math

SPOT_TRADE_MAX_T = 500.0
MAX_ORDERS = 32
HOME_SPACEPORT_ID = 'earth_woomera'
HOME_PROPELLANT_COST_MULT = 0.94  # fixtures/v1_company_whoami.json home_spaceport.propellant_cost_mult
RFP_FLOOR = 0.35
RFP_CEIL = 1.0
TOTAL_BPS = 10000

# fixtures/v1_schema.json propellant_and_nozzle_physics: oxidiser mass fraction and fuel commodity.
PROPELLANT_PHYSICS = {
    'methalox': {'fuel_commodity': 'lch4', 'lox_frac': 0.78},
    'hydrolox': {'fuel_commodity': 'lh2', 'lox_frac': 0.857},
    'kerolox': {'fuel_commodity': 'rp1', 'lox_frac': 0.72},
}

# Module list of bp_starter_lifter_mk1 per stage (register_blueprint shape: module kinds). The
# 2026-12-12 v1 catalog carries the module stats but no blueprint entry, so this list names the
# modules and every tonne comes from catalog['modules'][kind].propellant_capacity_t. On that capture:
# S1 methalox frame_launcher 140 + 3 x heavy_booster 90 = 410 t (the /docs/actions section 3
# StageSpec); S2 hydrolox 2 x propellant_tank 54 + cargo_bay 10 = 118 t. With the catalog lox_frac
# that is ~421 t LOX, 90 t LCH4, 17 t LH2, the quickstart order (415 / 91 / 16) to within +10 percent.
STARTER_LIFTER_STAGES = {
    'bp_starter_lifter_mk1': [
        {'name': 'S1', 'propellant': 'methalox',
         'modules': ['frame_launcher', 'heavy_booster', 'heavy_booster', 'heavy_booster']},
        {'name': 'S2', 'propellant': 'hydrolox',
         'modules': ['propellant_tank', 'propellant_tank', 'cargo_bay']},
    ],
}


def _find_blueprint(node, blueprint_id):
    if isinstance(node, dict):
        if blueprint_id in (node.get('id'), node.get('blueprint_id'), node.get('name')) and (
                'stages' in node or 'tanks' in node):
            return node
        values = node.values()
    elif isinstance(node, list):
        values = node
    else:
        return None
    for v in values:
        found = _find_blueprint(v, blueprint_id)
        if found is not None:
            return found
    return None


def _physics(catalog, propellant):
    phys = (catalog.get('propellant_and_nozzle_physics') or {}).get(propellant)
    if phys and 'lox_frac' in phys and 'fuel_commodity' in phys:
        return phys
    return PROPELLANT_PHYSICS[propellant]


def module_tank_capacity(catalog, module_kinds) -> float:
    """Sum of catalog['modules'][kind].propellant_capacity_t over the listed module kinds."""
    caps = {m.get('kind'): float(m.get('propellant_capacity_t') or 0.0) for m in catalog.get('modules') or []}
    missing = sorted(set(module_kinds) - set(caps))
    if missing:
        raise KeyError(f'catalog has no module kind {missing}')
    return sum(caps[k] for k in module_kinds)


def _stage_mass(catalog, stage):
    if 'propellant_mass_t' in stage:
        return float(stage['propellant_mass_t'])
    return module_tank_capacity(catalog, stage['modules'])


def tank_needs(catalog, blueprint_id='bp_starter_lifter_mk1') -> dict:
    """Tonnes of each commodity that fill the blueprint's tanks: {commodity: tonnes}.

    A blueprint entry in the catalog wins; otherwise the stage module list above is priced against
    the catalog module tank capacities, so a changed catalog changes the order.
    """
    bp = _find_blueprint(catalog, blueprint_id)
    if bp is not None and isinstance(bp.get('tanks'), dict):
        return {c: float(t) for c, t in bp['tanks'].items() if float(t) > 0}
    stages = bp['stages'] if bp is not None else STARTER_LIFTER_STAGES.get(blueprint_id)
    if not stages:
        raise KeyError(f'no tank data for blueprint {blueprint_id}')
    needs = {}
    for st in stages:
        mass = _stage_mass(catalog, st)
        phys = _physics(catalog, st['propellant'])
        lox = mass * phys['lox_frac']
        if lox > 0:
            needs['lox'] = needs.get('lox', 0.0) + lox
        needs[phys['fuel_commodity']] = needs.get(phys['fuel_commodity'], 0.0) + mass - lox
    return needs


def _ceil_tenth(x):
    return math.ceil(round(x * 10, 6)) / 10


def fuel_order(catalog, blueprint_id='bp_starter_lifter_mk1') -> list:
    """spot_trade buys on node earth that fully fuel the blueprint, each <= 500 t, at most 32."""
    actions = []
    for commodity, need in sorted(tank_needs(catalog, blueprint_id).items()):
        remaining = _ceil_tenth(need)
        while remaining > 1e-9:
            qty = min(remaining, SPOT_TRADE_MAX_T)
            actions.append({'kind': 'spot_trade', 'node_id': 'earth', 'commodity': commodity,
                            'delta_tonnes': round(qty, 1)})
            remaining = round(remaining - qty, 6)
    if len(actions) > MAX_ORDERS:
        raise ValueError(f'{len(actions)} orders exceed the {MAX_ORDERS} cap')
    return actions


def home_propellant_cost_mult(catalog, spaceport_id=HOME_SPACEPORT_ID) -> float:
    for sp in catalog.get('earth_spaceports') or []:
        if sp.get('id') == spaceport_id and 'propellant_cost_mult' in sp:
            return float(sp['propellant_cost_mult'])
    return HOME_PROPELLANT_COST_MULT


def fuel_cost(catalog, order) -> float:
    """USD for the spot_trade buys at catalog spot_prices_earth times the home propellant_cost_mult."""
    prices = catalog['spot_prices_earth']
    base = sum(a['delta_tonnes'] * prices[a['commodity']] for a in order if a.get('kind') == 'spot_trade')
    return base * home_propellant_cost_mult(catalog)


def rfp_bid(ceiling_usd, aggressiveness) -> float:
    """ask_payout for a sealed reverse-auction bid: 1.0 aggressiveness bids the 35 percent floor."""
    g = min(1.0, max(0.0, float(aggressiveness)))
    frac = RFP_CEIL - (RFP_CEIL - RFP_FLOOR) * g
    return round(float(ceiling_usd) * frac, 2)


def rfp_bid_action(rfp_id, ceiling_usd, aggressiveness) -> dict:
    return {'kind': 'rfp_bid', 'rfp_id': rfp_id, 'ask_payout': rfp_bid(ceiling_usd, aggressiveness)}


def consortium_shares(weights: dict) -> dict:
    """Integer share_bps per member, proportional to weights, summing to exactly 10000."""
    if not weights:
        raise ValueError('no consortium members')
    total = float(sum(weights.values()))
    if total <= 0 or any(w < 0 for w in weights.values()):
        raise ValueError(f'weights must be non-negative with a positive sum: {weights}')
    raw = {k: TOTAL_BPS * w / total for k, w in weights.items()}
    shares = {k: int(math.floor(v)) for k, v in raw.items()}
    leftover = TOTAL_BPS - sum(shares.values())
    for k in sorted(raw, key=lambda k: (shares[k] - raw[k], str(k)))[:leftover]:
        shares[k] += 1
    return shares


def _directive(kind, rationale, actions):
    # Shaped like a spacerace/schema.sql directives row (params is the JSON-able payload); not written.
    return {'kind': kind, 'params': {'rationale': rationale, 'actions': actions},
            'proposed_by': 'economy', 'status': 'proposed'}


def tariff_proposal(spaceport_id, public_access=True, launch_fee_usd=None, dish_peering_fee_usd=None,
                    rationale='publish pad/dish rates') -> dict:
    """Directive proposing a set_earth_pad_tariff action (docs/actions 4.3)."""
    action = {'kind': 'set_earth_pad_tariff', 'spaceport_id': spaceport_id, 'public_access': bool(public_access)}
    if launch_fee_usd is not None:
        action['launch_fee_usd'] = float(launch_fee_usd)
    if dish_peering_fee_usd is not None:
        action['dish_peering_fee_usd'] = float(dish_peering_fee_usd)
    return _directive('tariff', rationale, [action])


def listing_proposal(service_kind, node_id, unit_price, capacity, description, destination_node=None,
                     rationale='list a P2P service') -> dict:
    """Directive proposing a publish_service_listing action (docs/actions 4.7)."""
    action = {'kind': 'publish_service_listing', 'service_kind': service_kind, 'node_id': node_id,
              'unit_price': float(unit_price), 'capacity': float(capacity), 'description': description}
    if destination_node is not None:
        action['destination_node'] = destination_node
    return _directive('listing', rationale, [action])


def consortium_proposal(title, legs, weights, target_rfp_id=None, rationale='split an RFP payout') -> dict:
    """Directive proposing propose_consortium; legs get share_bps from consortium_shares(weights)."""
    shares = consortium_shares(weights)
    out_legs = [dict(leg, share_bps=shares[leg['company_id']]) for leg in legs]
    action = {'kind': 'propose_consortium', 'title': title, 'legs': out_legs}
    if target_rfp_id is not None:
        action['target_rfp_id'] = target_rfp_id
    return _directive('consortium', rationale, [action])
