"""RFP watcher: never bids by itself, but makes sure no open RFP goes unseen.

python3 -m spacerace.rfp_watch --capabilities caps.json [--interval 30] [--db data/spacerace.sqlite]

GET /v1/rfps (free, public) lists the sealed-bid reverse auctions. For every RFP that is still
biddable and that the team can deliver (feasibility against a caller-supplied capabilities dict),
propose() writes ONE directives row with status 'proposed' holding the submit_rfp_bid action
(/docs/actions section 4.6: ask 35..100 percent of the ceiling, sent before bid_deadline_tick, 10
percent performance bond). Every open RFP the team cannot deliver is logged to decisions_log with
the reason. A human or rule approves the directive and the daemon posts it through control.dispatch
(CONTRACTS.md section 1): this module only GETs, and never writes action_batches.
"""
import argparse
import hashlib
import json
import math
import sys
import time

from spacerace import economy

AGENT = 'rfp_watch'
KIND = 'submit_rfp_bid'
RFPS_PATH = '/v1/rfps'
BOND_FRAC = 0.10  # /docs/actions 4.6: the bid escrows a 10 percent performance bond


def _rfp_list(rfps_json):
    if isinstance(rfps_json, dict):
        rfps_json = rfps_json.get('rfps')
    return [r for r in rfps_json or [] if isinstance(r, dict) and r.get('id') is not None]


def _num(x, default=0.0):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return default
    return v if math.isfinite(v) else default


def _lowest_ask(bids):
    """Lowest visible rival ask, or None (rival bids are redacted while the auction is open)."""
    values = bids.values() if isinstance(bids, dict) else bids if isinstance(bids, list) else []
    asks = []
    for b in values:
        a = b.get('ask_payout') if isinstance(b, dict) else b
        if isinstance(a, (int, float)) and not isinstance(a, bool):
            asks.append(float(a))
    return min(asks) if asks else None


def open_rfps(rfps_json, tick) -> list:
    """RFPs still biddable at `tick`: before bid_deadline_tick, no bid of ours, winners not full.

    Each is a copy annotated with ticks_left, bond_usd (10 percent of the ask; here the ceiling ask,
    so the largest bond the bid can escrow) and competition {bid_count, lowest_ask}.
    """
    out = []
    for r in _rfp_list(rfps_json):
        deadline = r.get('bid_deadline_tick')
        if deadline is None or tick is None or tick >= deadline:
            continue
        if r.get('my_bid') is not None:
            continue
        winners = len(r.get('winners') or []) or len(r.get('awarded_bidders') or {})
        if winners >= int(r.get('max_winners') or 1):
            continue
        ceiling = _num(r.get('payout'))
        if ceiling <= 0:
            continue
        bids = r.get('bids')
        count = r.get('bid_count')
        out.append(dict(
            r,
            ticks_left=int(deadline - tick),
            bond_usd=round(ceiling * BOND_FRAC, 2),
            competition={'bid_count': int(count if count is not None else len(bids or {})),
                         'lowest_ask': _lowest_ask(bids)}))
    return out


def _verdict(feasible, reason, slack):
    return {'feasible': bool(feasible), 'reason': reason, 'slack_ticks': int(slack)}


def _asset(table, node):
    """A per-node capability: a list of node ids, {node: number} or {node: {...}} all work."""
    if isinstance(table, (list, tuple, set)):
        return {} if node in table else None
    if isinstance(table, dict) and node in table:
        v = table[node]
        return v if isinstance(v, dict) else {'value': v}
    return None


def _done_tick(rfp, capabilities, now):
    """(tick at which the work would be complete, or None, and the reason text)."""
    kind = rfp.get('kind')
    node = rfp.get('target_node')
    if kind == 'commodity_delivery':
        commodity = rfp.get('commodity')
        cap = (capabilities.get('commodities') or {}).get(commodity)
        if not isinstance(cap, dict):
            return None, f'no capability for commodity {commodity}'
        need = max(0.0, _num(rfp.get('quantity')) - _num(cap.get('stock_tonnes')))
        start = max(now, int(_num(cap.get('first_delivery_tick'))))
        if need <= 0:
            return start, f'{commodity} already in stock'
        rate = _num(cap.get('tonnes_per_100_ticks'))
        if rate <= 0:
            return None, f'no production rate for commodity {commodity}'
        done = start + int(math.ceil(need / rate * 100.0 - 1e-9))
        return done, f'{need:g} t {commodity} at {rate:g} t/100 ticks from tick {start}'
    if kind == 'sustained_power':
        cap = _asset(capabilities.get('power_nodes'), node)
        if cap is None:
            return None, f'no power asset at {node}'
        need, have = _num(rfp.get('min_kw')), cap.get('kw', cap.get('value'))
        if have is not None and _num(have) < need:
            return None, f'{_num(have):g} kW at {node} is below min_kw {need:g}'
        start = max(now, int(_num(cap.get('online_tick'))))
        return start + int(_num(rfp.get('sustain_ticks'))), (
            f'power at {node} from tick {start}' + ('' if have is not None else ' (kW not checked)'))
    if kind == 'comms_coverage':
        cap = _asset(capabilities.get('relay_nodes'), node)
        if cap is None:
            return None, f'no relay at {node}'
        need, have = _num(rfp.get('min_bandwidth')), cap.get('bandwidth', cap.get('value'))
        if have is not None and _num(have) < need:
            return None, f'bandwidth {_num(have):g} at {node} is below min_bandwidth {need:g}'
        start = max(now, int(_num(cap.get('online_tick'))))
        return start + int(_num(rfp.get('sustain_ticks'))), (
            f'relay at {node} from tick {start}' + ('' if have is not None else ' (bandwidth not checked)'))
    if kind == 'body_survey':
        need = _num(rfp.get('min_nodes_surveyed'))
        have = _num(capabilities.get('nodes_surveyed'))
        if have >= need:
            return now, f'{have:g} nodes already surveyed'
        rate = _num(capabilities.get('survey_nodes_per_100_ticks'))
        if rate <= 0:
            return None, f'{have:g} of {need:g} nodes surveyed and no survey rate'
        return now + int(math.ceil((need - have) / rate * 100.0 - 1e-9)), (
            f'{need - have:g} more nodes at {rate:g} nodes/100 ticks')
    return None, f'unknown rfp kind {kind}'


def feasibility(rfp, capabilities, tick=None) -> dict:
    """{"feasible", "reason", "slack_ticks"}: can we deliver by deadline_tick and cover the bond?

    slack_ticks is deadline_tick minus the tick the work would be complete (0 when unknown).
    `tick` (else capabilities["tick"], else 0) is the earliest tick any work can start.
    """
    capabilities = capabilities or {}
    now = int(_num(tick if tick is not None else capabilities.get('tick')))
    done, why = _done_tick(rfp, capabilities, now)
    if done is None:
        return _verdict(False, why, 0)
    deadline = rfp.get('deadline_tick')
    slack = int(deadline - done) if deadline is not None else 0
    if slack < 0:
        return _verdict(False, f'late by {-slack} ticks: {why}, done tick {done} > deadline {deadline}', slack)
    bond = _num(rfp.get('bond_usd'), None) if rfp.get('bond_usd') is not None else None
    if bond is None:
        bond = round(_num(rfp.get('payout')) * BOND_FRAC, 2)
    cash = capabilities.get('cash_usd')
    if cash is None:
        return _verdict(False, f'cash_usd unknown, cannot cover the ${bond:,.0f} bond', slack)
    if bond > _num(cash):
        return _verdict(False, f'bond ${bond:,.0f} exceeds cash ${_num(cash):,.0f}', slack)
    return _verdict(True, why + (f', {slack} ticks of slack' if deadline is not None else ', no deadline_tick'),
                    slack)


def ask_for(rfp, aggressiveness=0.0) -> float:
    """ask_payout: the full ceiling when nobody else has bid, else economy.rfp_bid; always 35..100 percent."""
    ceiling = _num(rfp.get('payout'))
    comp = rfp.get('competition') or {}
    count = comp.get('bid_count', rfp.get('bid_count') or 0)
    ask = economy.rfp_bid(ceiling, aggressiveness if count else 0.0)
    return round(min(ceiling * economy.RFP_CEIL, max(ceiling * economy.RFP_FLOOR, ask)), 2)


def directive_id(rfp_id) -> str:
    """Same 'dir-' + 16 hex shape as strategist ids, but derived from the rfp id (a second guard on dedupe)."""
    return 'dir-' + hashlib.sha256(f'{AGENT}:{rfp_id}'.encode()).hexdigest()[:16]


def _proposed_rfp_ids(conn):
    """rfp ids that already have a submit_rfp_bid directive, whoever wrote it and whatever its status."""
    seen = set()
    for row in conn.execute('SELECT params FROM directives WHERE kind = ?', (KIND,)):
        try:
            params = json.loads(row[0]) if row[0] else {}
        except ValueError:
            continue
        if not isinstance(params, dict):
            continue
        actions = params['actions'] if isinstance(params.get('actions'), list) else [params]
        seen.update(a['rfp_id'] for a in actions if isinstance(a, dict) and a.get('rfp_id') is not None)
    return seen


def _pass(conn, rfps_json, tick, capabilities, aggressiveness):
    proposed, infeasible, already = [], [], []
    seen = _proposed_rfp_ids(conn)
    for rfp in open_rfps(rfps_json, tick):
        rid = rfp['id']
        if rid in seen:
            already.append(rid)
            continue
        verdict = feasibility(rfp, capabilities, tick)
        facts = {'rfp_id': rid, 'rfp_kind': rfp.get('kind'), 'title': rfp.get('title'),
                 'ceiling_usd': _num(rfp.get('payout')), 'ticks_left': rfp['ticks_left'],
                 'bid_deadline_tick': rfp['bid_deadline_tick'], 'deadline_tick': rfp.get('deadline_tick'),
                 'competition': rfp['competition'], 'feasibility': verdict}
        if not verdict['feasible']:
            summary = f"rfp {rid} open but infeasible: {verdict['reason']}"
            infeasible.append({'rfp_id': rid, 'reason': verdict['reason']})
            # one row per (rfp, reason): a pass every few seconds must not flood the log
            if conn.execute('SELECT 1 FROM decisions_log WHERE agent = ? AND summary = ? LIMIT 1',
                            (AGENT, summary)).fetchone() is None:
                conn.execute('INSERT INTO decisions_log (tick, agent, summary, payload) VALUES (?, ?, ?, ?)',
                             (tick, AGENT, summary, json.dumps(dict(facts, bond_usd=rfp['bond_usd']))))
            continue
        ask = ask_for(rfp, aggressiveness)
        params = dict(facts, actions=[{'kind': KIND, 'rfp_id': rid, 'ask_payout': ask}],
                      rationale=f"open RFP, {rfp['competition']['bid_count']} competing bid(s), "
                                f"{rfp['ticks_left']} ticks left to bid: {verdict['reason']}",
                      bond_usd=round(ask * BOND_FRAC, 2))
        did = directive_id(rid)
        # the last tick a bid is still accepted is bid_deadline_tick - 1; the daemon expires it after that
        cur = conn.execute(
            'INSERT OR IGNORE INTO directives (directive_id, kind, params, proposed_by, created_tick, '
            "expires_tick, status) VALUES (?, ?, ?, ?, ?, ?, 'proposed')",
            (did, KIND, json.dumps(params), AGENT, tick, rfp['bid_deadline_tick'] - 1))
        if cur.rowcount:
            proposed.append(did)
            seen.add(rid)
        else:
            already.append(rid)
    return proposed, infeasible, already


def propose(conn, rfps_json, tick, capabilities, aggressiveness=0.0) -> list:
    """Writes one 'proposed' submit_rfp_bid directive per open, feasible, not yet proposed RFP.

    Open but infeasible RFPs go to decisions_log (agent 'rfp_watch') with the reason. Returns the
    new directive ids. Never writes action_batches and never touches the network.
    """
    return _pass(conn, rfps_json, tick, capabilities, aggressiveness)[0]


def watch_once(conn, http_get, capabilities, aggressiveness=0.0) -> dict:
    """One pass: http_get('/v1/rfps') -> (status, json), then propose. Returns a short summary."""
    status, body = http_get(RFPS_PATH)
    if status != 200 or not isinstance(body, dict):
        return {'ok': False, 'http_status': status, 'tick': None, 'open': 0, 'proposed': [],
                'infeasible': [], 'already_proposed': []}
    tick = body.get('tick')
    caps = dict(capabilities or {})
    if caps.get('cash_usd') is None:  # fall back to the last snapshot the stream ingestor stored
        snap = conn.execute('SELECT cash_usd FROM company_snapshots ORDER BY tick DESC LIMIT 1').fetchone()
        if snap is not None and snap[0] is not None:
            caps['cash_usd'] = snap[0]
    n_open = len(open_rfps(body, tick))
    proposed, infeasible, already = _pass(conn, body, tick, caps, aggressiveness)
    return {'ok': True, 'http_status': status, 'tick': tick, 'open': n_open, 'proposed': proposed,
            'infeasible': infeasible, 'already_proposed': already}


def _load_capabilities(path):
    if not path:
        return {}
    with open(path) as f:
        caps = json.load(f)
    if not isinstance(caps, dict):
        raise ValueError('capabilities file must hold a JSON object')
    return caps


def main(argv=None):
    ap = argparse.ArgumentParser(prog='python3 -m spacerace.rfp_watch')
    ap.add_argument('--db', default=None, help='SQLite file (default: the shared ./data/spacerace.sqlite)')
    ap.add_argument('--capabilities', default=None, help='JSON file with the capabilities dict, re-read every pass')
    ap.add_argument('--interval', type=float, default=30.0, help='seconds between passes')
    ap.add_argument('--aggressiveness', type=float, default=0.0, help='0 asks the ceiling, 1 the 35 percent floor')
    ap.add_argument('--once', action='store_true', help='one pass, then exit')
    args = ap.parse_args(argv)

    from spacerace import stream
    from spacerace.client import Client
    client = Client()
    conn = stream.open_db(args.db or stream.DEFAULT_DB)

    def http_get(path):  # GET only: this process never posts
        return client.request('GET', path)

    while True:
        try:
            line = watch_once(conn, http_get, _load_capabilities(args.capabilities), args.aggressiveness)
        except Exception as e:  # keep watching: a bad pass must not stop the next one
            line = {'ok': False, 'error': f'{type(e).__name__}: {e}'[:200]}
        print(json.dumps(dict(line, at=round(time.time(), 1)), separators=(',', ':')), flush=True)
        if args.once:
            return 0 if line.get('ok') else 1
        try:
            time.sleep(max(1.0, args.interval))
        except KeyboardInterrupt:
            return 0


if __name__ == '__main__':
    sys.exit(main())
