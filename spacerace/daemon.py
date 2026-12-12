"""The integration daemon (CONTRACTS.md section 3, infra): python3 -m spacerace.daemon

Every second it executes approved directives through control.dispatch, exactly once each: the
idempotency key is derived from the directive id, and the row leaves status 'approved' in the same tick.
A background thread runs the live stream ingestor into the same SQLite file (default ./data/spacerace.sqlite).

A directive's params is either {"actions": [...], "target_tick": n} or the fields of one action of `kind`.
"""
import argparse
import json
import logging
import os
import threading
import time

from spacerace import control, status, stream

TICK_S = 1.0

log = logging.getLogger('spacerace.daemon')


def _actions(kind, params):
    if isinstance(params, dict) and isinstance(params.get('actions'), list):
        return params['actions']
    action = {k: v for k, v in (params or {}).items() if k != 'target_tick'}
    action.setdefault('kind', kind)
    return [action]


def _finish(conn, directive_id, new_status, ref):
    conn.execute("UPDATE directives SET status = ?, result_ref = ? WHERE directive_id = ? AND status = 'approved'",
                 (new_status, ref, directive_id))


def tick(conn, post):
    """One pass over approved directives. Returns the ids it handled."""
    now = status.status(conn)['tick']
    rows = conn.execute("SELECT directive_id, kind, params, created_tick, expires_tick FROM directives "
                        "WHERE status = 'approved' ORDER BY created_tick, directive_id").fetchall()
    done = []
    for r in rows:
        did = r['directive_id']
        if r['expires_tick'] is not None and now is not None and now > r['expires_tick']:
            _finish(conn, did, 'expired', None)
            done.append(did)
            continue
        target = int(r['created_tick'] or 0)
        try:
            params = json.loads(r['params']) if r['params'] else {}
            actions = _actions(r['kind'], params)
            target = params.get('target_tick') if isinstance(params, dict) else None
            target = int(target if target is not None else (r['created_tick'] or 0))
            row = control.dispatch(conn, post, did, 'directive:' + r['kind'], target, actions)
        except ValueError as e:
            log.warning('directive %s rejected: %s', did, e)
            _finish(conn, did, 'rejected', str(e)[:200])
            done.append(did)
            continue
        except Exception as e:  # a network failure leaves the batch claimed; never re-POST it
            log.warning('directive %s dispatch error: %s', did, type(e).__name__)
            _finish(conn, did, 'failed', control.idempotency_key(did, 'directive:' + r['kind'], target))
            done.append(did)
            continue
        ok = row.get('http_status') is not None and 200 <= row['http_status'] < 300
        _finish(conn, did, 'executed' if ok else 'failed', row['idempotency_key'])
        log.info('directive %s -> HTTP %s', did, row.get('http_status'))
        done.append(did)
    return done


def run(conn, post, stop=None, tick_s=TICK_S, clock=time.monotonic, sleep=time.sleep):
    while stop is None or not stop.is_set():
        start = clock()
        try:
            tick(conn, post)
        except Exception:
            log.exception('tick failed')
        sleep(max(0.0, tick_s - (clock() - start)))


def main(argv=None):
    ap = argparse.ArgumentParser(prog='python3 -m spacerace.daemon')
    ap.add_argument('--db', default=stream.DEFAULT_DB)
    ap.add_argument('--no-stream', action='store_true', help='do not run the live stream ingestor')
    args = ap.parse_args(argv)
    from spacerace.lock import single_instance
    single_instance("daemon", os.path.dirname(args.db) or ".")  # one watcher (docs/DESIGN.md section 5)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(name)s %(message)s')
    from spacerace.client import Client
    client = Client()
    log.info('match server %s, db %s', client.url, args.db)
    stop = threading.Event()
    if not args.no_stream:
        def _ingest():
            stream.Ingestor(stream.open_db(args.db), Client()).run_forever(stop)
        threading.Thread(target=_ingest, name='stream', daemon=True).start()
    try:
        run(stream.open_db(args.db), client.post_actions, stop)
    except KeyboardInterrupt:
        stop.set()


if __name__ == '__main__':
    main()
