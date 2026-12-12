"""Online calibration from free poll data only (catalog snapshots + our own health series). Pure functions, no I/O.

history: list of snapshots shaped like profit_watch.snapshot():
  {tick, nodes{id:{collision_risk_pct, orbital_debris_t}}, impacts[{id,node_id,tick}],
   macro{sector:{clearing_price_usd, tick_world_supply, saturation_ratio}}}
Malformed entries are skipped; nothing here raises on bad input.
"""
import math

PRIOR_KILL, PRIOR_TICKS = 0.002, 50.0    # Gamma prior: mean 0.002/tick worth 50 exposed ticks (200 biased ~30 % low)
HIT_SHARE = 0.2                          # share of a node's impacts that would land on our craft (profit_watch)
HALF_LIFE = 600.0                        # ticks
STEP_JUMP = 0.25                         # supply step: > 25 % change between consecutive polls
ELASTICITY = 0.65                        # P = P_base / (1 + 0.65 Q / Qcap)
WEAR_FALLBACK = (0.002, 0.000155)        # profit_watch WEAR_CLEAN and (WEAR_FULL - WEAR_CLEAN) / 100
WEAR_MIN_N, WEAR_MAX_GAP = 10, 5         # samples for a fit; a health pair further apart than this is a gap
HORIZONS = (0, 50, 100, 200, 300)        # price_path ticks ahead
REPAIR_PARTS_FRAC = 0.10                 # profit_watch: a tender repairs health for ~10 % of the value restored


def _num(x):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _snaps(history):
    """Valid snapshots sorted by tick, one per tick."""
    out = {}
    for s in history if isinstance(history, (list, tuple)) else []:
        if isinstance(s, dict) and _num(s.get('tick')) is not None:
            out[_num(s['tick'])] = s
    return [out[t] for t in sorted(out)]


def _dict(x):
    return x if isinstance(x, dict) else {}


def _gamma_p(a, x):
    """Regularized lower incomplete gamma P(a, x) by series (fine for the x range the quantile search needs)."""
    if x <= 0:
        return 0.0
    term = total = 1.0 / a
    n = 0
    while abs(term) > 1e-12 * abs(total) and n < 5000:
        n += 1
        term *= x / (a + n)
        total += term
    return min(1.0, total * math.exp(-x + a * math.log(x) - math.lgamma(a)))


def _gamma_q(a, b, q):
    """q-quantile of Gamma(shape a, rate b) by bisection."""
    lo, hi = 0.0, (a + 10 * math.sqrt(a) + 20)
    for _ in range(100):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if _gamma_p(a, mid) < q else (lo, mid)
    return (lo + hi) / 2 / b


def kill_rate(history, node, now=None):
    """Destructive events per exposed tick at `node`: Gamma posterior, impacts x HIT_SHARE, decayed with HALF_LIFE.
    Exposure runs from the first tick we know of (first poll or oldest impact) to now."""
    snaps = _snaps(history)
    seen = {}
    for s in snaps:
        for i in s.get('impacts') or []:
            if isinstance(i, dict) and i.get('node_id') == node and _num(i.get('tick')) is not None:
                seen[(i.get('id'), _num(i['tick']))] = _num(i['tick'])  # recent_impacts repeats across polls
    ticks = [_num(s['tick']) for s in snaps] + list(seen.values())
    now = _num(now) if _num(now) is not None else (max(ticks) if ticks else 0.0)
    r = 0.5 ** (1.0 / HALF_LIFE)
    span = max(0.0, now - min(ticks)) if ticks else 0.0
    exposure = (1 - r ** span) / (1 - r)                # sum of decay weights over the watched ticks
    events = sum(HIT_SHARE * 0.5 ** (max(0.0, now - t) / HALF_LIFE) for t in seen.values())
    a, b = PRIOR_KILL * PRIOR_TICKS + events, PRIOR_TICKS + exposure
    return {'mean': a / b, 'p90': _gamma_q(a, b, 0.9), 'events': len(seen), 'exposure_ticks': round(exposure, 1),
            'est.': exposure < PRIOR_TICKS}


def _theil_sen(pts):
    slopes = sorted((y2 - y1) / (t2 - t1) for i, (t1, y1) in enumerate(pts) for t2, y2 in pts[i + 1:] if t2 != t1)
    if not slopes:
        return 0.0
    m = len(slopes) // 2
    return slopes[m] if len(slopes) % 2 else (slopes[m - 1] + slopes[m]) / 2  # ponytail: O(n^2), fine for ~400 polls


def supply_trend(history, sector, ahead=HORIZONS):
    """{slope, steps, last_step_tick, base, qcap, price{N: projected price at tick+N}}; None if no supply seen."""
    pts, last = [], None
    for s in _snaps(history):
        m = _dict(_dict(s.get('macro')).get(sector))
        q = _num(m.get('tick_world_supply'))
        if q is not None:
            pts.append((_num(s['tick']), q))
            last = m
    if not pts:
        return None
    steps = [t2 for (t1, q1), (t2, q2) in zip(pts, pts[1:]) if q1 > 0 and abs(q2 - q1) / q1 > STEP_JUMP]
    slope = _theil_sen(pts)
    q0 = pts[-1][1]
    # Curve from the latest poll: saturation = Q / Qcap, so Qcap = Q / sat and P_base = P (1 + 0.65 sat).
    # Explicit base_price_usd / demand_capacity win when the catalog gives them.
    p, sat = _num(last.get('clearing_price_usd')), _num(last.get('saturation_ratio'))
    qcap = _num(last.get('demand_capacity')) or (q0 / sat if sat and q0 > 0 else None)
    base = _num(last.get('base_price_usd')) or (p * (1 + ELASTICITY * q0 / qcap) if p is not None and qcap else None)
    price = {}
    if base is not None and qcap:
        price = {n: base / (1 + ELASTICITY * max(0.0, q0 + slope * n) / qcap) for n in ahead}
    return {'slope': slope, 'steps': steps, 'last_step_tick': steps[-1] if steps else None,
            'base': base, 'qcap': qcap, 'price': price, 'n': len(pts), 'est.': len(pts) < 5 or not price}


def _pairs(series):
    out = {}
    for x in series if isinstance(series, (list, tuple)) else []:
        if isinstance(x, (list, tuple)) and len(x) == 2 and _num(x[0]) is not None and _num(x[1]) is not None:
            out[_num(x[0])] = _num(x[1])
    return sorted(out.items())


def wear_fit(health, risk):
    """Least squares of per-tick health loss on risk %. health, risk: [(tick, value)].
    Skips repairs (dh > 0) and gaps (> WEAR_MAX_GAP ticks or no risk read at/before the start).
    Returns (clean, per_pct, n); falls back to WEAR_FALLBACK under WEAR_MIN_N samples or a degenerate fit."""
    h, rk = _pairs(health), _pairs(risk)
    xs, ys = [], []
    for (t1, h1), (t2, h2) in zip(h, h[1:]):
        dt, dh = t2 - t1, h2 - h1
        before = [v for t, v in rk if t <= t1]
        if dh > 0 or dt <= 0 or dt > WEAR_MAX_GAP or not before:
            continue
        xs.append(before[-1])
        ys.append(-dh / dt)
    n = len(xs)
    if n < WEAR_MIN_N:
        return WEAR_FALLBACK + (n,)
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx <= 1e-12:
        return WEAR_FALLBACK + (n,)
    per = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    return (my - per * mx, per, n)


def params(history, health=None, node=None, risk=None):
    """Calibrated inputs for the appraisal. health: our asset's [(tick, health)]; its risk series is `risk`
    or, by default, `node`'s collision_risk_pct from the polls. 'est.' is True wherever data is thin."""
    snaps = _snaps(history)
    nodes = sorted({k for s in snaps for k in _dict(s.get('nodes'))} |
                   {i.get('node_id') for s in snaps for i in (s.get('impacts') or []) if isinstance(i, dict)} - {None},
                   key=str)
    sectors = sorted({k for s in snaps for k in _dict(s.get('macro'))}, key=str)
    if risk is None and node is not None:
        risk = [(s['tick'], _dict(_dict(s.get('nodes')).get(node)).get('collision_risk_pct')) for s in snaps]
    kr = {k: kill_rate(snaps, k) for k in nodes}
    pp = {k: v for k in sectors for v in [supply_trend(snaps, k)] if v}
    w = wear_fit(health, risk)
    last_risk = {k: v for k in nodes for v in [next((r for s in reversed(snaps) for r in
                 [_num(_dict(_dict(s.get('nodes')).get(k)).get('collision_risk_pct'))] if r is not None), None)]
                 if v is not None}
    out = {'kill_rate': kr, 'price_path': pp, 'wear': w, 'risk': last_risk}
    out['est.'] = (not snaps or w[2] < WEAR_MIN_N or any(v['est.'] for v in kr.values()) or
                   any(v['est.'] for v in pp.values()))
    return out


def beam_floor(params, node, units=1.43, book=111_000, tender=True, risk_pct=None):
    """Break-even beam price ($/MWh) at `node`: book x (wear x (0.1 with a tender, else 1) + kill rate) / units.
    Wear is the learned fit at risk_pct (default: the node's last polled risk, else 100 %); kill rate the learned mean
    (prior when the node was never seen)."""
    p = _dict(params)
    clean, per = (tuple(p.get('wear') or WEAR_FALLBACK) + WEAR_FALLBACK)[:2]
    risk = _num(risk_pct)
    if risk is None:
        risk = _num(_dict(p.get('risk')).get(node))
    risk = 100.0 if risk is None else min(max(risk, 0.0), 100.0)
    kill = _num(_dict(_dict(p.get('kill_rate')).get(node)).get('mean'))
    kill = PRIOR_KILL if kill is None else kill
    wear = max(0.0, clean + per * risk) * (REPAIR_PARTS_FRAC if tender else 1.0)
    return book * (wear + kill) / units
