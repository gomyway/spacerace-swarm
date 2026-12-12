"""Review queue for directives: the human approval step between proposers and the daemon.

    python3 scripts/directives.py list                      # proposed directives, newest first
    python3 scripts/directives.py list --status approved
    python3 scripts/directives.py show <directive_id>
    python3 scripts/directives.py approve <directive_id> --by pramod
    python3 scripts/directives.py reject  <directive_id> --by pramod

Only touches the local SQLite DB (default ./data/spacerace.sqlite). It never calls the match server:
an approved directive is posted by spacerace.daemon through control.dispatch, exactly once.
Standard library only.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from spacerace import db  # noqa: E402

DEFAULT_DB = 'data/spacerace.sqlite'


def list_directives(conn, status='proposed'):
    rows = conn.execute(
        'SELECT directive_id, kind, params, proposed_by, created_tick, expires_tick, status, approved_by '
        'FROM directives WHERE status = ? ORDER BY created_tick DESC, directive_id', (status,)).fetchall()
    return [dict(r) for r in rows]


def get(conn, directive_id):
    row = conn.execute('SELECT * FROM directives WHERE directive_id = ?', (directive_id,)).fetchone()
    return dict(row) if row else None


def decide(conn, directive_id, new_status, by):
    """Move one directive from 'proposed' to 'approved' or 'rejected'. Returns True if it moved."""
    if new_status not in ('approved', 'rejected'):
        raise ValueError('new_status must be approved or rejected')
    if not by:
        raise ValueError('by is required: every decision is attributed to a person or rule')
    cur = conn.execute(
        "UPDATE directives SET status = ?, approved_by = ? WHERE directive_id = ? AND status = 'proposed'",
        (new_status, by, directive_id))
    return cur.rowcount == 1


def _summary(row):
    try:
        params = json.loads(row['params'])
    except (TypeError, ValueError):
        params = {}
    note = params.get('rationale') or params.get('title') or ''
    return '%s  %-18s by %-10s tick %s..%s  %s' % (
        row['directive_id'], row['kind'], row['proposed_by'], row['created_tick'], row['expires_tick'], note[:90])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--db', default=DEFAULT_DB)
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('list')
    p.add_argument('--status', default='proposed')
    p = sub.add_parser('show')
    p.add_argument('directive_id')
    for name in ('approve', 'reject'):
        p = sub.add_parser(name)
        p.add_argument('directive_id')
        p.add_argument('--by', required=True)
    args = ap.parse_args(argv)
    conn = db.connect(args.db)
    if args.cmd == 'list':
        rows = list_directives(conn, args.status)
        for row in rows:
            print(_summary(row))
        print('%d %s' % (len(rows), args.status))
        return 0
    if args.cmd == 'show':
        row = get(conn, args.directive_id)
        if not row:
            print('no such directive')
            return 1
        row['params'] = json.loads(row['params'])
        print(json.dumps(row, indent=1))
        return 0
    status = 'approved' if args.cmd == 'approve' else 'rejected'
    moved = decide(conn, args.directive_id, status, args.by)
    print('%s %s' % (args.directive_id, status if moved else 'NOT changed (missing or not in proposed)'))
    return 0 if moved else 1


if __name__ == '__main__':
    sys.exit(main())
