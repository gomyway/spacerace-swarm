"""Fleet guardian: propose (and optionally post) corrective actions for in-orbit assemblies from stream packets.

    python3 scripts/fleet_health.py                          # dry run on data/spacerace.sqlite (stream.py ingestor DB)
    python3 scripts/fleet_health.py --sync                   # first catch the DB up via GET /v1/company/stream
    python3 scripts/fleet_health.py --packets rec.json       # dry run on recorded packets (JSON list)
    python3 scripts/fleet_health.py --execute                # post; asks you to type FIX

Only 'fleet-*' assemblies unless --include-team (teammate assemblies need their agreement).
Posts go through control.dispatch with deterministic keys (re-runs dedupe), and each batch is confirmed from
action_receipt packets on the company stream. Never reads /v1/company/state or /v1/company/telemetry.
"""
import argparse
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from spacerace import control, fleet_health, stream  # noqa: E402

PHRASE = 'FIX'


def load_packets(args, conn):
    if args.packets:
        with open(args.packets) as f:
            return json.load(f)
    rows = conn.execute('SELECT stream_epoch, seq, tick, kind, payload FROM stream_packets '
                        'ORDER BY stream_epoch DESC, seq DESC LIMIT ?', (args.last,)).fetchall()
    return [{'stream_epoch': r[0], 'seq': r[1], 'tick': r[2], 'kind': r[3], 'payload': json.loads(r[4])}
            for r in reversed(rows)]


def confirm(conn, ingestor, after_seq, batches, timeout_s):
    """Wait for an action_receipt naming each batch's key or assembly; returns {key: [receipt data]}."""
    got = {k: [] for k in batches}
    deadline = time.time() + timeout_s
    while time.time() < deadline and not all(got.values()):
        ingestor.catch_up()
        for (payload,) in conn.execute("SELECT payload FROM stream_packets WHERE kind = 'action_receipt' AND seq > ?",
                                       (after_seq,)):
            for key, asm in batches.items():
                if (key in payload or asm in payload) and payload not in got[key]:
                    got[key].append(payload)
        if not all(got.values()):
            time.sleep(2.5)
    return got


def main(argv=None, client=None, ask=input):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--db', default=stream.DEFAULT_DB)
    ap.add_argument('--packets', help='JSON list of recorded packets instead of the DB')
    ap.add_argument('--last', type=int, default=3000, help='newest N DB packets to read')
    ap.add_argument('--sync', action='store_true', help='catch the DB up from GET /v1/company/stream first')
    ap.add_argument('--include-team', action='store_true', help='also act on non fleet-* assemblies')
    ap.add_argument('--site-program', default=fleet_health.SITE_PROGRAM)
    ap.add_argument('--site-source', default=os.path.join(ROOT, 'programs', 'compute_site_v1.py'),
                    help="file to upload before binding ('' = bind the already-uploaded name only)")
    ap.add_argument('--execute', action='store_true')
    ap.add_argument('--confirm-timeout', type=float, default=60.0)
    args = ap.parse_args(argv)

    conn = stream.open_db(args.db)
    if (args.sync or args.execute) and client is None:
        from spacerace.client import Client
        client = Client()
    ingestor = stream.Ingestor(conn, client) if client is not None else None
    if args.sync and ingestor:
        ingestor.catch_up()

    source = open(args.site_source).read() if args.site_source else None
    proposals = fleet_health.plan(load_packets(args, conn), args.include_team, args.site_program, source)
    if any(p['step'].startswith('rebind') and 'coolant' in p['reason'] for p in proposals) \
            and not fleet_health.handles_coolant(source):
        print(f'WARNING: {args.site_program} does not read loop_a_kpa; it cannot isolate a leaking coolant loop.')
    total = 0.0
    for p in proposals:
        key = control.idempotency_key(p['ref_id'], p['step'], p['target_tick'])
        total += p['est_cost_usd']
        kinds = ', '.join(a['kind'] for a in p['actions'])
        print(f"{p['label'] or '?'} ({p['assembly_id']}) {p['step']}: {p['reason']} -> {kinds} "
              f"~${p['est_cost_usd']:,.0f} key {key}")
    print(f'{len(proposals)} proposals, est ${total:,.0f}')
    if not proposals or not args.execute:
        if proposals:
            print('dry run: pass --execute to post')
        return proposals
    if ask(f'Type {PHRASE} to post {len(proposals)} batches: ').strip() != PHRASE:
        print('aborted')
        return proposals

    after = stream.cursor(conn)[1]
    batches = {}
    for p in proposals:
        key = control.idempotency_key(p['ref_id'], p['step'], p['target_tick'])
        if conn.execute('SELECT 1 FROM action_batches WHERE idempotency_key = ?', (key,)).fetchone():
            print(f"skip {p['assembly_id']} {p['step']}: already posted as {key}")
            continue
        row = control.dispatch(conn, client.post_actions, p['ref_id'], p['step'], p['target_tick'], p['actions'])
        print(f"posted {p['assembly_id']} {p['step']}: HTTP {row.get('http_status')} dedup {row.get('deduplicated')}")
        if row.get('http_status') == 200:
            batches[row['idempotency_key']] = p['assembly_id']
    for key, receipts in confirm(conn, ingestor, after, batches, args.confirm_timeout).items():
        print(f"{batches[key]} {key}: " + ('; '.join(receipts) if receipts else 'NO RECEIPT YET (check the stream)'))
    return proposals


if __name__ == '__main__':
    main()
