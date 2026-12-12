"""Launch N compute satellites one after another (spacerace/fleet.py). DRY-RUN BY DEFAULT.

    python3 scripts/fleet.py                         # print every batch, post nothing, no network
    python3 scripts/fleet.py --count 3 --execute     # LIVE: asks you to type LAUNCH FLEET first

Count/blueprint come from flags, else --econ-plan (the --json output of python3 -m spacerace.fleet_econ),
else defaults (1 x bp-37404). The reserve defaults to fleet_econ.RESERVE.
Keys are fixed per (fleet_id, satellite, step); progress is in table fleet_progress of --db, so a re-run
resumes and can never double-buy or double-launch. Receipts are read from the stream (an ingestor thread
writes it into --db; pass --no-stream if spacerace.daemon already ingests into the same file).
"""
import argparse
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from spacerace import fleet, stream  # noqa: E402

CONFIRM = 'LAUNCH FLEET'


def main(argv=None, inp=input):
    d = fleet.DEFAULTS
    ap = argparse.ArgumentParser(prog='python3 scripts/fleet.py')
    ap.add_argument('--count', type=int)
    ap.add_argument('--blueprint')
    ap.add_argument('--start', type=int, default=d['start'], help='first satellite index (labels fleet-*-<i>)')
    ap.add_argument('--fleet-id', default=d['fleet_id'])
    ap.add_argument('--econ-plan', metavar='JSON', help='output of python3 -m spacerace.fleet_econ ... --json')
    ap.add_argument('--reserve', type=float, help='abort below this cash (USD); default fleet_econ.RESERVE')
    ap.add_argument('--sat-cost', type=float, default=d['sat_cost_usd'], help='cash a satellite needs above the reserve')
    ap.add_argument('--ascent-v2', action='store_true', help='fly programs/ascent_v2.py instead of stand-qualified v1')
    ap.add_argument('--booster', metavar='PATH', help='also upload+bind this booster_landing program')
    ap.add_argument('--db', default=stream.DEFAULT_DB)
    ap.add_argument('--no-stream', action='store_true')
    ap.add_argument('--execute', action='store_true', help='post for real (asks for the confirmation phrase)')
    a = ap.parse_args(argv)

    plan = fleet.plan_from_econ(a.econ_plan)
    cfg = {'count': a.count if a.count is not None else plan.get('count', d['count']), 'blueprint_id': a.blueprint or plan.get('blueprint_id') or d['blueprint_id'],
           'start': a.start, 'fleet_id': a.fleet_id,
           'reserve_usd': a.reserve or plan.get('reserve_usd') or d['reserve_usd'], 'sat_cost_usd': a.sat_cost}
    progs = fleet.program_set(ascent=os.path.join(fleet.ROOT, 'programs', 'ascent_v2.py' if a.ascent_v2 else 'ascent_v1.py'),
                              booster=a.booster)
    print(f"fleet {cfg['fleet_id']}: {cfg['count']} x {cfg['blueprint_id']} from #{cfg['start']}, "
          f"programs {[u['name'] for u in progs['uploads']]}, reserve ${cfg['reserve_usd']:,.0f}")

    if not a.execute:
        import sqlite3
        fleet.Fleet(sqlite3.connect(':memory:'), cfg=cfg, programs=progs).run()
        print('dry-run only: nothing posted. Add --execute to launch.')
        return 0
    if inp(f'Type {CONFIRM} to post live actions: ').strip() != CONFIRM:
        print('not confirmed; nothing posted')
        return 1
    from spacerace.client import Client
    client = Client()
    conn = stream.open_db(a.db)
    if not a.no_stream:
        stop = threading.Event()
        threading.Thread(target=lambda: stream.Ingestor(stream.open_db(a.db), Client()).run_forever(stop),
                         name='stream', daemon=True).start()
    f = fleet.Fleet(conn, post=client.post_actions, get=lambda path: client.request('GET', path), cfg=cfg,
                    programs=progs, execute=True)
    try:
        f.run()
    except fleet.FleetAbort as e:
        print(f'FLEET ABORTED: {e}')
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
