"""status(conn): one-glance state from the shared DB (CONTRACTS.md section 3, infra)."""

TERMINAL = ('DEPLOYED', 'FAILED', 'ABORTED', 'LOST')


def status(conn):
    cur = conn.execute('SELECT stream_epoch, last_seq FROM stream_cursor WHERE id = 1').fetchone()
    snap = conn.execute('SELECT tick, cash_usd FROM company_snapshots ORDER BY tick DESC LIMIT 1').fetchone()
    pkt_tick = conn.execute('SELECT MAX(tick) FROM stream_packets').fetchone()[0]
    ticks = [t for t in (pkt_tick, snap[0] if snap else None) if t is not None]
    marks = ','.join('?' * len(TERMINAL))
    open_missions = [r[0] for r in conn.execute(
        f'SELECT mission_id FROM missions WHERE state NOT IN ({marks}) ORDER BY mission_id', TERMINAL)]
    return {
        'tick': max(ticks) if ticks else None,
        'cash_usd': snap[1] if snap else None,
        'stream_epoch': cur[0] if cur else None,
        'last_seq': cur[1] if cur else None,
        'open_missions': open_missions,
    }
