"""Stream ingest (CONTRACTS.md section 3, infra): persist packets, keep stream_cursor, report gaps.

apply_packets(conn, packets) is idempotent: replaying the same packets into the same DB changes nothing.
"""
import json
import time

MAX_BACKFILL = 1000


def _cursor(conn):
    row = conn.execute('SELECT stream_epoch, last_seq FROM stream_cursor WHERE id = 1').fetchone()
    return (row[0], row[1]) if row else None


def _set_cursor(conn, epoch, last_seq):
    conn.execute('INSERT INTO stream_cursor (id, stream_epoch, last_seq) VALUES (1, ?, ?) '
                 'ON CONFLICT(id) DO UPDATE SET stream_epoch = excluded.stream_epoch, last_seq = excluded.last_seq',
                 (epoch, last_seq))


def _store(conn, p):
    epoch, seq = int(p['stream_epoch']), int(p['seq'])
    payload = p.get('payload') or {}
    cur = conn.execute('INSERT OR IGNORE INTO stream_packets (stream_epoch, seq, tick, kind, payload, received_at) '
                       'VALUES (?, ?, ?, ?, ?, ?)',
                       (epoch, seq, p.get('tick'), p['kind'], json.dumps(payload, sort_keys=True), time.time()))
    if cur.rowcount == 0:
        return
    if p['kind'] == 'action_receipt' and isinstance(payload, dict) and 'idempotency_key' in payload:
        ok = payload.get('ok')
        conn.execute('INSERT OR IGNORE INTO receipts (idempotency_key, action_index, ok, payload, tick) VALUES (?, ?, ?, ?, ?)',
                     (str(payload['idempotency_key']), int(payload.get('action_index', 0)),
                      None if ok is None else int(bool(ok)), json.dumps(payload, sort_keys=True), p.get('tick')))
    if isinstance(payload, dict) and 'cash_usd' in payload and p.get('tick') is not None:
        conn.execute('INSERT OR REPLACE INTO company_snapshots (tick, cash_usd, payload) VALUES (?, ?, ?)',
                     (int(p['tick']), payload.get('cash_usd'), json.dumps(payload, sort_keys=True)))


def _advance(conn, epoch, last_seq):
    """Walk the cursor forward over stored contiguous seqs of this epoch."""
    seqs = [r[0] for r in conn.execute('SELECT seq FROM stream_packets WHERE stream_epoch = ? AND seq > ? ORDER BY seq',
                                       (epoch, last_seq))]
    for s in seqs:
        if s != last_seq + 1:
            break
        last_seq = s
    return last_seq, seqs


def _gaps(last_seq, seqs):
    """Backfill requests for every hole after last_seq, each limit in 1..MAX_BACKFILL."""
    out, prev = [], last_seq
    for s in seqs:
        if s <= prev:
            continue
        after = prev
        while s - after - 1 > 0:
            n = min(MAX_BACKFILL, s - after - 1)
            out.append({'after_seq': after, 'limit': n})
            after += n
        prev = s
    return out


def apply_packets(conn, packets):
    cursor = _cursor(conn)
    conn.execute('BEGIN')
    try:
        for p in packets:
            epoch, seq = int(p['stream_epoch']), int(p['seq'])
            if p['kind'] == 'hello' and (cursor is None or cursor[0] != epoch):
                cursor = (epoch, 0)
                _set_cursor(conn, epoch, 0)
            elif cursor is None:
                cursor = (epoch, seq - 1)
                _set_cursor(conn, *cursor)
            _store(conn, p)
        if cursor is None:
            conn.execute('COMMIT')
            return []
        last_seq, seqs = _advance(conn, *cursor)
        _set_cursor(conn, cursor[0], last_seq)
        conn.execute('COMMIT')
    except BaseException:
        conn.execute('ROLLBACK')
        raise
    return _gaps(last_seq, seqs)
