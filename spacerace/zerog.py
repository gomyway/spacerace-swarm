"""Zero-g factory calculators: pure functions over the /v1/catalog snapshot (same rules as economy.py).

An orbital assembly with one `shipyard_core` at `leo_freeflyer` turns Earth-bought refined_rare,
silicon and water_ice into zero_g_semiconductors / zblan_fiber / zero_g_biopharma, which a reentry
capsule returns to Earth for sale into the zero_g_manufacturing demand curve (/docs/physics 5, 6).

Nothing here posts, opens a socket, reads a clock or draws a random number. Every function returns
action dicts or numbers; control.dispatch (or scripts/zerog_factory.py --execute) is the only path
to the server. Action shapes follow /docs/actions (deny_unknown_fields: no extra keys in an action).
"""

import math

from spacerace.economy import HOME_SPACEPORT_ID, MAX_ORDERS, SPOT_TRADE_MAX_T

BLUEPRINT_NAME = 'ancientscience-zerog-1'
FRAME = 'frame_orbital'
FACTORY_NODE = 'leo_freeflyer'          # 28.5 deg: median risk 34.5%, debris ~0 t (tick ~4100). From Woomera (-30.955) the best ascent is due east (az 90, inc 30.955) plus a 2.46 deg plane change (~325 m/s, passes preflight). leo_return is out (median risk 71%).
DEFAULT_RECIPE = 'zero_g_biopharma'
L1_BATCHES = 3                          # recipe runs of inputs that ride with the kit on L1
REQUIRED_MODULE = 'shipyard_core'
SECTOR = 'zero_g_manufacturing'
ZERO_G_EXPORTS = ('zero_g_semiconductors', 'zblan_fiber', 'zero_g_biopharma')
MAX_KIT_MASS_T = 12.0                   # Starter Lifter flew an 11.9 t kit; the twin holds 13.5 t
PAYLOAD_T = 12.0
LEO_SOLAR_DUTY = 0.66                   # /docs/physics 5: ContinuousOrbital sunlit duty-cycle, LEO
POWER_MARGIN = 1.5                      # average solar must cover the full-duty draw by this factor
ASK_MULT_FALLBACK = 1.07                # /docs/physics 6: 1 + bid_ask_spread / 2
AMM_K = 0.0052                          # /docs/physics 6: impact k for non-propellant goods
EXPORT_ELASTICITY = 0.65                # /docs/physics 6: P(Q) = P_base / (1 + 0.65 * Q_world / Q_cap)
EARTH_MU_KM3_S2 = 398600.4418


def _modules(catalog) -> dict:
    return {m['kind']: m for m in catalog.get('modules') or []}


def _module(catalog, kind) -> dict:
    mods = _modules(catalog)
    if kind not in mods:
        raise KeyError(f'catalog has no module kind {kind!r}')
    return mods[kind]


def _kinds(blueprint) -> list:
    return [blueprint['frame']] + list(blueprint['modules'])


def recipes(catalog) -> dict:
    return {r['id']: r for r in catalog.get('recipes') or []}


def zero_g_recipes(catalog) -> list:
    """Ids of the recipes a shipyard_core runs whose every output is a zero-g export."""
    return sorted(r['id'] for r in catalog.get('recipes') or []
                  if r.get('required_module') == REQUIRED_MODULE and set(r['outputs']) <= set(ZERO_G_EXPORTS))


def _recipe(catalog, recipe_id) -> dict:
    rs = recipes(catalog)
    if recipe_id not in rs:
        raise KeyError(f'catalog has no recipe {recipe_id!r}')
    return rs[recipe_id]


# ---------------------------------------------------------------- blueprint, mass, power, heat

def factory_mass_t(catalog, blueprint) -> float:
    """Packed mass of a register_blueprint action: frame plus modules, catalog mass_t.

    Same sum as the flown compute kit (3.0 + 2.4 + 3 x 0.85 + 2.0 + 2 x 1.0 = 11.95, logged 11.9 t).
    """
    return round(sum(float(_module(catalog, k)['mass_t']) for k in _kinds(blueprint)), 6)


def factory_build_cost(catalog, blueprint, spaceport_id=HOME_SPACEPORT_ID) -> float:
    """USD cash build on Earth: sum of import_cost times the spaceport manufacturing_cost_mult.

    Checks against the flown compute kit: 185,000 x 0.91 = 168,350 (docs/qualification.md).
    """
    mult = 1.0
    for sp in catalog.get('earth_spaceports') or []:
        if sp.get('id') == spaceport_id:
            mult = float(sp.get('manufacturing_cost_mult', 1.0))
    return round(sum(float(_module(catalog, k)['import_cost']) for k in _kinds(blueprint)) * mult, 2)


def power_heat_budget(catalog, blueprint, recipe_id=None, duty_cycle=1.0, solar_duty=LEO_SOLAR_DUTY) -> dict:
    """Average power and heat balance of the blueprint at a duty cycle.

    Conservative: the recipe energy_multiplier and heat_multiplier (the worst zero-g recipe when
    recipe_id is None) scale the whole draw and the whole heat load, not only the shipyard_core.
    `power_ok` means average solar (peak x solar_duty) covers the draw; `heat_ok` means the radiator
    capacity covers the heat. `eclipse_hours` is how long the batteries alone carry the draw.
    """
    kinds = _kinds(blueprint)
    mods = [_module(catalog, k) for k in kinds]
    rs = [_recipe(catalog, recipe_id)] if recipe_id else [recipes(catalog)[i] for i in zero_g_recipes(catalog)]
    e_mult = max([float(r.get('energy_multiplier', 1.0)) for r in rs] or [1.0])
    h_mult = max([float(r.get('heat_multiplier', 1.0)) for r in rs] or [1.0])
    duty = float(duty_cycle)
    draw = sum(float(m['power_draw_kw']) for m in mods) * e_mult * duty
    peak = sum(float(m['power_gen_kw']) for m in mods)
    avg = peak * float(solar_duty)
    heat = sum(float(m['heat_gen_kw']) for m in mods) * h_mult * duty
    reject = sum(float(m['heat_reject_kw']) for m in mods)
    storage = sum(float(m['storage_kwh']) for m in mods)
    return {
        'duty_cycle': duty, 'solar_duty': float(solar_duty),
        'energy_multiplier': e_mult, 'heat_multiplier': h_mult,
        'draw_kw': round(draw, 3), 'solar_peak_kw': round(peak, 3), 'solar_avg_kw': round(avg, 3),
        'power_margin': round(avg / draw, 3) if draw > 0 else math.inf,
        'power_ok': avg >= draw,
        'storage_kwh': round(storage, 3),
        'eclipse_hours': round(storage / draw, 2) if draw > 0 else math.inf,
        'heat_gen_kw': round(heat, 3), 'heat_reject_kw': round(reject, 3),
        'heat_margin': round(reject / heat, 3) if heat > 0 else math.inf,
        'heat_ok': reject >= heat,
    }


def factory_blueprint(catalog, max_mass_t=MAX_KIT_MASS_T, power_margin=POWER_MARGIN, battery=False) -> dict:
    """register_blueprint action for the factory: frame_orbital + shipyard_core + power + cooling.

    Agreed plan: no battery_bank (frame_orbital + shipyard_core + solar_array + radiator, 9.05 t,
    ~$100.1k at Woomera); a battery costs about one batch of inputs. battery=True adds one.
    Starts from one shipyard_core, one solar_array and one radiator, then adds solar arrays until
    average LEO solar covers `power_margin` x the full-duty draw, and radiators until rejection
    covers the heat. A cargo_bay is added only when the frame and core hold less than one payload
    (on the v1 catalog they hold 18 + 32 = 50 t, so none is needed). Raises ValueError when the
    result breaks the mass cap or the frame slot_capacity.
    """
    modules = [REQUIRED_MODULE, 'solar_array', 'radiator'] + (['battery_bank'] if battery else [])

    def bp():
        return {'kind': 'register_blueprint', 'name': BLUEPRINT_NAME, 'frame': FRAME, 'modules': list(modules)}

    slots = int(_module(catalog, FRAME)['slot_capacity'])
    cargo = sum(float(_module(catalog, k)['cargo_capacity_t']) for k in _kinds(bp()))
    if cargo < PAYLOAD_T:
        modules.append('cargo_bay')
    while len(modules) < slots:
        b = power_heat_budget(catalog, bp())
        if b['power_margin'] < power_margin:
            modules.insert(1, 'solar_array')
        elif not b['heat_ok']:
            modules.append('radiator')
        else:
            break
    out = bp()
    b = power_heat_budget(catalog, out)
    mass = factory_mass_t(catalog, out)
    if len(modules) > slots:
        raise ValueError(f'{len(modules)} modules exceed {FRAME} slot_capacity {slots}')
    if mass > max_mass_t + 1e-9:
        raise ValueError(f'factory kit {mass} t exceeds the {max_mass_t} t cap')
    if b['power_margin'] < power_margin or not b['heat_ok']:
        raise ValueError(f'no blueprint within {slots} slots closes power and heat: {b}')
    return out


# ---------------------------------------------------------------- prices and margins

def ask_mult(catalog) -> float:
    spread = ((catalog.get('economy') or {}).get('market') or {}).get('bid_ask_spread')
    return 1.0 + float(spread) / 2.0 if spread is not None else ASK_MULT_FALLBACK


def earth_mid_price(catalog, commodity, spaceport_id=HOME_SPACEPORT_ID) -> float:
    """Mid price at the home spaceport (spot_prices_by_hub carries the regional multiplier)."""
    hub = (catalog.get('spot_prices_by_hub') or {}).get(spaceport_id) or catalog['spot_prices_earth']
    return float(hub[commodity])


def earth_ask_price(catalog, commodity, spaceport_id=HOME_SPACEPORT_ID) -> float:
    """What Earth charges for the first tonne: mid x 1.07, before AMM impact."""
    return earth_mid_price(catalog, commodity, spaceport_id) * ask_mult(catalog)


def buy_cost(catalog, commodity, tonnes, spaceport_id=HOME_SPACEPORT_ID, k=AMM_K) -> float:
    """USD for buying `tonnes` in one sweep: ask x integral of exp(k q) dq (path-independent AMM).

    The exponential form and k for refined_rare / silicon / water_ice are read from /docs/physics 6
    ("k = 0.0052 xenon/metals/parts"); it is an estimate, about +3 percent on a 12 t order.
    """
    q = float(tonnes)
    ask = earth_ask_price(catalog, commodity, spaceport_id)
    return ask * (math.expm1(k * q) / k if k > 0 else q)


def _sector(catalog, macro):
    """The zero_g_manufacturing sector from a /v1/market/macro body, a sectors dict or the sector."""
    if macro is None:
        return None
    if 'sectors' in macro:
        macro = macro['sectors']
    if SECTOR in macro:
        macro = macro[SECTOR]
    if 'clearing_price_usd' not in macro or 'base_price_usd' not in macro:
        raise KeyError(f'macro has no {SECTOR} clearing_price_usd / base_price_usd')
    return macro


def price_index(catalog, macro=None, extra_supply_t=0.0) -> float:
    """Sector clearing price over base price (1.0 without macro), after we add extra_supply_t.

    extra_supply_t applies P(Q) = P_base / (1 + 0.65 * Q_world / Q_cap) with our tonnes on top of
    the world supply of that tick.
    """
    sec = _sector(catalog, macro)
    if sec is None:
        return 1.0
    base = float(sec['base_price_usd'])
    idx = float(sec['clearing_price_usd']) / base
    extra = float(extra_supply_t)
    cap = float(sec.get('demand_capacity') or 0.0)
    if extra > 0 and cap > 0:
        world = float(sec.get('tick_world_supply') or 0.0)
        idx = min(idx, 1.0 / (1.0 + EXPORT_ELASTICITY * (world + extra) / cap))
    return idx


def export_price(catalog, product, macro=None, extra_supply_t=0.0) -> float:
    """USD per tonne Earth pays for a returned zero-g export at the current clearing price."""
    return earth_mid_price(catalog, product) * price_index(catalog, macro, extra_supply_t)


def recipe_margin(catalog, recipe_id, macro=None) -> dict:
    """Economics of one run of a recipe: inputs at Earth ask, outputs at the clearing price.

    Launch, capsule and factory costs are not in here: this is the materials margin only.
    """
    r = _recipe(catalog, recipe_id)
    idx = price_index(catalog, macro)
    inputs_cost = sum(t * earth_ask_price(catalog, c) for c, t in r['inputs'].items())
    output_value = sum(t * earth_mid_price(catalog, c) * idx for c, t in r['outputs'].items())
    feed_t = sum(r['inputs'].values())
    out_t = sum(r['outputs'].values())
    margin = output_value - inputs_cost
    return {
        'recipe_id': recipe_id,
        'inputs': dict(r['inputs']), 'outputs': dict(r['outputs']),
        'feedstock_t_per_run': round(feed_t, 6), 'output_t_per_run': round(out_t, 6),
        'price_index': round(idx, 6),
        'inputs_cost_usd': round(inputs_cost, 2),
        'output_value_usd': round(output_value, 2),
        'margin_per_run_usd': round(margin, 2),
        'margin_per_feedstock_t_usd': round(margin / feed_t, 2),
        'value_multiple': round(output_value / inputs_cost, 3),
    }


def best_recipe(catalog, macro=None) -> dict:
    """The zero-g recipe with the highest margin per tonne of feedstock (launch mass is the limit).

    Returns that recipe's recipe_margin dict plus 'ranking': every zero-g recipe, best first.
    """
    table = sorted((recipe_margin(catalog, rid, macro) for rid in zero_g_recipes(catalog)),
                   key=lambda m: (-m['margin_per_feedstock_t_usd'], m['recipe_id']))
    if not table:
        raise KeyError(f'catalog has no {REQUIRED_MODULE} recipe with a zero-g export')
    return dict(table[0], ranking=[m['recipe_id'] for m in table])


# ---------------------------------------------------------------- orders

def feedstock_plan(catalog, recipe_id, payload_t=PAYLOAD_T) -> dict:
    """Whole runs that fit a payload, and the tonnes of each input and output for those runs."""
    r = _recipe(catalog, recipe_id)
    per_run = sum(r['inputs'].values())
    runs = int(math.floor(float(payload_t) / per_run + 1e-9))
    inputs = {c: round(t * runs, 3) for c, t in sorted(r['inputs'].items())}
    outputs = {c: round(t * runs, 3) for c, t in sorted(r['outputs'].items())}
    return {'recipe_id': recipe_id, 'runs': runs, 'inputs_t': inputs, 'outputs_t': outputs,
            'feedstock_t': round(sum(inputs.values()), 3), 'payload_t': float(payload_t)}


def feedstock_runs(catalog, recipe_id, payload_t=PAYLOAD_T) -> int:
    """Recipe runs that feedstock_order(catalog, recipe_id, payload_t) supports."""
    return feedstock_plan(catalog, recipe_id, payload_t)['runs']


def _split(commodity, tonnes, sign):
    actions, remaining = [], round(float(tonnes), 3)
    while remaining > 1e-9:
        qty = min(remaining, SPOT_TRADE_MAX_T)
        actions.append({'kind': 'spot_trade', 'node_id': 'earth', 'commodity': commodity,
                        'delta_tonnes': sign * round(qty, 3)})
        remaining = round(remaining - qty, 6)
    if len(actions) > MAX_ORDERS:
        raise ValueError(f'{len(actions)} orders exceed the {MAX_ORDERS} cap')
    return actions


def feedstock_order(catalog, recipe_id, payload_t=PAYLOAD_T) -> list:
    """spot_trade buys on node earth that fill a payload with the recipe inputs in recipe ratio.

    Each order is at most 500 t. The run count is feedstock_runs() with the same arguments.
    """
    plan = feedstock_plan(catalog, recipe_id, payload_t)
    actions = []
    for commodity, tonnes in plan['inputs_t'].items():
        actions += _split(commodity, tonnes, 1.0)
    if len(actions) > MAX_ORDERS:
        raise ValueError(f'{len(actions)} orders exceed the {MAX_ORDERS} cap')
    return actions


def feedstock_cost(catalog, order) -> float:
    """USD for a feedstock_order at Earth ask with AMM impact, per commodity."""
    totals = {}
    for a in order:
        if a.get('kind') == 'spot_trade' and a['delta_tonnes'] > 0:
            totals[a['commodity']] = totals.get(a['commodity'], 0.0) + a['delta_tonnes']
    return round(sum(buy_cost(catalog, c, t) for c, t in totals.items()), 2)


def sell_actions(product, tonnes) -> list:
    """spot_trade sells (negative delta_tonnes) of a returned zero-g export on node earth."""
    if product not in ZERO_G_EXPORTS:
        raise ValueError(f'{product!r} is not a zero-g export {ZERO_G_EXPORTS}')
    if float(tonnes) <= 0:
        raise ValueError(f'tonnes must be positive: {tonnes}')
    return _split(product, tonnes, -1.0)


# ---------------------------------------------------------------- launch geometry

def launch_geometry(catalog, node_id=FACTORY_NODE, spaceport_id=HOME_SPACEPORT_ID) -> dict:
    """Launch azimuth to the node shell and the plane-change dv the upper stage still owes.

    /docs/physics 2: cos(inc_achieved) = cos(lat) * sin(az); dv_plane = 2 v_orb sin(|d_inc| / 2).
    When the shell inclination is below |lat| (Woomera 30.955 deg vs leo_freeflyer 28.5 deg) the
    best direct ascent is due east (az 90, inc = |lat|) and the rest is a plane change.
    """
    sp = next(s for s in catalog['earth_spaceports'] if s['id'] == spaceport_id)
    node = next(n for n in catalog['nodes'] if n['id'] == node_id)
    lat = float(sp['lat_deg'])
    el = node['orbital_elements']
    inc = float(el['inc_deg'])
    if inc >= abs(lat):
        az = math.degrees(math.asin(math.cos(math.radians(inc)) / math.cos(math.radians(lat))))
    else:
        az = 90.0
    az = min(max(az, float(sp['min_azimuth_deg'])), float(sp['max_azimuth_deg']))
    achieved = math.degrees(math.acos(math.cos(math.radians(lat)) * math.sin(math.radians(az))))
    v_orb = math.sqrt(EARTH_MU_KM3_S2 / float(el['a'])) * 1000.0
    dv = 2.0 * v_orb * math.sin(math.radians(abs(achieved - inc)) / 2.0)
    return {'spaceport_id': spaceport_id, 'node_id': node_id, 'launch_azimuth_deg': round(az, 2),
            'inc_target_deg': inc, 'inc_achieved_deg': round(achieved, 3),
            'direct_ascent': inc >= abs(lat), 'dv_plane_ms': round(dv, 1)}
