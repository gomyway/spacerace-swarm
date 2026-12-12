"""$0 competitor intel: poll the free public endpoints into data/intel.sqlite and report trends.

Only the five paths in ENDPOINTS are ever fetched (all $0 per /docs/protocol 3.1). Never add
/v1/company/state or /v1/company/telemetry here: they are metered.
HTTP is injected: get(path, params) -> (http_status, json_body). Standard library only.
"""
import hashlib
import json
import sqlite3
import time

OUR_ID = 'co-36906'
ENDPOINTS = {
    'leaderboard': '/v1/leaderboard',
    'macro': '/v1/market/macro',
    'listings': '/v1/p2p/listings',
    'rfps': '/v1/rfps',
    'comms': '/v1/comms',
}
WATCH_SECTORS = ('orbital_compute', 'beamed_energy')

SCHEMA = """
CREATE TABLE IF NOT EXISTS intel_raw (endpoint TEXT, tick INTEGER, fetched_at REAL, body TEXT,
    PRIMARY KEY (endpoint, tick));
CREATE TABLE IF NOT EXISTS intel_leaderboard (tick INTEGER, company_id TEXT, name TEXT, rank INTEGER,
    nev REAL, off_earth REAL, PRIMARY KEY (tick, company_id));
CREATE TABLE IF NOT EXISTS intel_macro (tick INTEGER, sector TEXT, clearing_price REAL, base_price REAL,
    saturation REAL, world_supply REAL, demand_capacity REAL, PRIMARY KEY (tick, sector));
CREATE TABLE IF NOT EXISTS intel_items (endpoint TEXT, item_key TEXT, first_tick INTEGER, body TEXT,
    PRIMARY KEY (endpoint, item_key));
"""


def connect(path):
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    return conn


def _pick(d, *keys):
    """First non-None value among keys, looking in d then d['score'] (leaderboard rows nest it)."""
    for src in (d, d.get('score') if isinstance(d.get('score'), dict) else {}):
        for k in keys:
            if src.get(k) is not None:
                return src[k]
    return None


def _items(body, *keys):
    """The list of records in a response: body itself, or the first named (else first) list field."""
    if isinstance(body, list):
        return body
    if not isinstance(body, dict):
        return []
    for k in keys:
        if isinstance(body.get(k), list):
            return body[k]
    return next((v for v in body.values() if isinstance(v, list)), [])


def _key(item):
    if isinstance(item, dict):
        k = _pick(item, 'listing_id', 'rfp_id', 'message_id', 'id')
        if k is not None:
            return str(k)
    return hashlib.sha1(json.dumps(item, sort_keys=True).encode()).hexdigest()


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _store_leaderboard(conn, tick, body):
    for i, row in enumerate(_items(body, 'leaderboard', 'rankings', 'entries')):
        if not isinstance(row, dict):
            continue
        cid = _pick(row, 'company_id', 'id') or _pick(row, 'name') or f'#{i + 1}'
        conn.execute('INSERT OR IGNORE INTO intel_leaderboard VALUES (?,?,?,?,?,?)', (
            tick, str(cid), _pick(row, 'name', 'company_name'), _pick(row, 'rank') or i + 1,
            _num(_pick(row, 'net_economic_value', 'nev', 'total')),
            _num(_pick(row, 'physical_off_earth_assets_value', 'off_earth_assets_value', 'off_earth'))))


def _store_macro(conn, tick, body):
    sectors = (body or {}).get('sectors')
    if sectors is None and isinstance((body or {}).get('macro_economy'), dict):
        sectors = body['macro_economy'].get('sectors')
    if isinstance(sectors, list):
        sectors = {s.get('sector_id'): s for s in sectors if isinstance(s, dict)}
    for sid, s in (sectors or {}).items():
        conn.execute('INSERT OR IGNORE INTO intel_macro VALUES (?,?,?,?,?,?,?)', (
            tick, sid, _num(s.get('clearing_price_usd')), _num(s.get('base_price_usd')),
            _num(s.get('saturation_ratio')), _num(s.get('tick_world_supply')), _num(s.get('demand_capacity'))))


def _store_items(conn, endpoint, tick, body):
    new = 0
    for it in _items(body, endpoint, 'messages', 'broadcasts', 'rfps'):
        cur = conn.execute('INSERT OR IGNORE INTO intel_items VALUES (?,?,?,?)',
                           (endpoint, _key(it), tick, json.dumps(it, sort_keys=True)))
        new += cur.rowcount
    return new


def poll_once(conn, get, now=time.time):
    """One sweep of all endpoints. Returns {endpoint: 'stored'|'dup'|'http <n>'|'error'}.

    Every response is keyed by the leaderboard tick (or the body's own tick), so re-polling inside
    one game tick stores nothing new.
    """
    out, tick = {}, None
    for name, path in ENDPOINTS.items():
        params = None
        if name == 'comms':
            last = conn.execute("SELECT MAX(first_tick) FROM intel_items WHERE endpoint='comms'").fetchone()[0]
            params = {'since_tick': max(0, last - 16)} if last is not None else None
        try:
            status, body = get(path, params)
        except Exception as e:  # a flaky endpoint must not kill the poller
            out[name] = f'error {type(e).__name__}'
            continue
        if status != 200:
            out[name] = f'http {status}'
            continue
        t = body.get('tick', body.get('current_tick')) if isinstance(body, dict) else None
        if isinstance(t, int):
            tick = t if tick is None else tick
        else:
            t = tick
        if t is None:
            out[name] = 'no tick'
            continue
        cur = conn.execute('INSERT OR IGNORE INTO intel_raw VALUES (?,?,?,?)',
                           (name, t, now(), json.dumps(body, sort_keys=True)))
        if not cur.rowcount:
            out[name] = 'dup'
            continue
        if name == 'leaderboard':
            _store_leaderboard(conn, t, body)
        elif name == 'macro':
            _store_macro(conn, t, body)
        else:
            _store_items(conn, name, t, body)
        out[name] = 'stored'
    conn.commit()
    return out


def _fmt(x):
    return '-' if x is None else f'{x:,.0f}'


def _delta(a, b):
    return '-' if a is None or b is None else f'{a - b:+,.0f}'


def report(conn, our_id=OUR_ID, window=200, top=5):
    """Plain-text report over the last `window` ticks of stored data."""
    lines = []
    ticks = [r[0] for r in conn.execute('SELECT DISTINCT tick FROM intel_leaderboard ORDER BY tick DESC LIMIT 2')]
    if not ticks:
        return 'no leaderboard data yet'
    last, prev = ticks[0], (ticks[1] if len(ticks) > 1 else None)
    since = last - window
    first = conn.execute('SELECT MIN(tick) FROM intel_leaderboard WHERE tick >= ?', (since,)).fetchone()[0]

    def row(tick, cid):
        return conn.execute('SELECT rank, nev, off_earth, name FROM intel_leaderboard WHERE tick=? AND company_id=?',
                            (tick, cid)).fetchone() or (None, None, None, None)

    lines.append(f'== us ({our_id}) tick {last} ==')
    hist = conn.execute('SELECT tick, rank, nev, off_earth FROM intel_leaderboard WHERE company_id=? AND tick>=? '
                        'ORDER BY tick', (our_id, since)).fetchall()
    for t, rk, nev, oe in hist[-10:]:
        lines.append(f'  t{t:<7} rank {rk!s:>3}  NEV {_fmt(nev):>14}  off-Earth {_fmt(oe):>12}')
    if not hist:
        lines.append('  (not on board)')

    lines.append(f'== top {top}: NEV / off-Earth, d(prev tick {prev}), d(window start {first}) ==')
    for cid, rk, nev, oe, name in conn.execute(
            'SELECT company_id, rank, nev, off_earth, name FROM intel_leaderboard WHERE tick=? ORDER BY rank LIMIT ?',
            (last, top)):
        p, f = row(prev, cid), row(first, cid)
        lines.append(f'  #{rk} {(name or cid)[:24]:<24} NEV {_fmt(nev):>14} ({_delta(nev, p[1])}/tick, '
                     f'{_delta(nev, f[1])} window)  off-Earth {_fmt(oe):>12} ({_delta(oe, p[2])}, {_delta(oe, f[2])})')

    lines.append('== macro (clearing $ / saturation) ==')
    for sec in WATCH_SECTORS:
        rs = conn.execute('SELECT tick, clearing_price, saturation, base_price FROM intel_macro WHERE sector=? '
                          'AND tick>=? ORDER BY tick', (sec, since)).fetchall()
        if not rs:
            lines.append(f'  {sec}: no data')
            continue
        (t0, p0, s0, _), (t1, p1, s1, base) = rs[0], rs[-1]
        lines.append(f'  {sec}: ${p1:,.1f} sat {s1:.3f} (base ${_fmt(base)})  '
                     f'window t{t0}: ${p0:,.1f} sat {s0:.3f}  -> d${p1 - p0:+,.1f} dsat {s1 - s0:+.3f}')

    for ep in ('listings', 'rfps', 'comms'):
        new = conn.execute('SELECT first_tick, body FROM intel_items WHERE endpoint=? AND first_tick>=? '
                           'ORDER BY first_tick DESC LIMIT 10', (ep, since)).fetchall()
        lines.append(f'== new {ep} since t{since}: {len(new)} shown ==')
        for t, b in new:
            lines.append(f'  t{t}: {b[:160]}')
    return '\n'.join(lines)
