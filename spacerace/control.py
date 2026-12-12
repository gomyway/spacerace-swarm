"""Action control (CONTRACTS.md section 3, infra): the only writer of action_batches.

dispatch() POSTs one batch per (ref_id, step_name, target_tick) through an injected post(body) -> (status, json).
"""
import hashlib
import json
import time

MAX_ACTIONS = 64


def idempotency_key(ref_id, step_name, target_tick):
    raw = json.dumps([str(ref_id), str(step_name), int(target_tick)], separators=(',', ':'))
    return 'as-' + hashlib.sha256(raw.encode()).hexdigest()[:32]


def _row(conn, key):
    row = conn.execute('SELECT * FROM action_batches WHERE idempotency_key = ?', (key,)).fetchone()
    return dict(row) if row is not None else None


def dispatch(conn, post, ref_id, step_name, target_tick, actions):
    actions = list(actions)
    if len(actions) > MAX_ACTIONS:
        raise ValueError(f'{len(actions)} actions > {MAX_ACTIONS} per batch')
    from spacerace import policy
    policy.check_actions(actions)  # HOLD / data/STOP: refuse before claiming the key, so a later retry is still possible
    key = idempotency_key(ref_id, step_name, target_tick)
    existing = _row(conn, key)
    if existing is not None:
        return existing
    # Claim the key before the POST so a crash between the two can never send it twice.
    conn.execute('INSERT INTO action_batches (idempotency_key, ref_id, step_name, target_tick, actions) VALUES (?, ?, ?, ?, ?)',
                 (key, str(ref_id), str(step_name), int(target_tick), json.dumps(actions, sort_keys=True)))
    status, body = post({'idempotency_key': key, 'actions': actions})
    dedup = body.get('deduplicated') if isinstance(body, dict) else None
    conn.execute('UPDATE action_batches SET http_status = ?, deduplicated = ?, response = ?, posted_at = ? '
                 'WHERE idempotency_key = ?',
                 (int(status), None if dedup is None else int(bool(dedup)), json.dumps(body, sort_keys=True),
                  time.time(), key))
    return _row(conn, key)
