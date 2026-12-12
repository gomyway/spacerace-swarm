"""Trusted acceptance oracle for the four MVP tracks (CONTRACTS.md section 3). Standard library only, no network.

Usage: python3 check.py --track infra|gnc|agents|economy
"""
import argparse
import importlib
import json
import math
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
FIX = os.path.join(ROOT, 'fixtures')


def fixture(name):
    with open(os.path.join(FIX, name)) as f:
        return json.load(f)


def ok(cond, msg):
    if not cond:
        raise AssertionError(msg)


def pkt(epoch, seq, kind='telemetry_pulse', tick=None, payload=None):
    return {'stream_epoch': epoch, 'seq': seq, 'tick': tick if tick is not None else seq, 'kind': kind,
            'payload': payload or {}}


def check_infra():
    from spacerace import db
    ingest = importlib.import_module('spacerace.ingest')
    control = importlib.import_module('spacerace.control')
    status = importlib.import_module('spacerace.status')

    packets = [pkt(0, 0, 'hello')] + [pkt(0, s) for s in (1, 2, 3, 3, 4)] + [pkt(0, 9)]
    packets.append(pkt(0, 10, 'action_receipt', payload={'idempotency_key': 'k1', 'action_index': 0, 'ok': True}))
    rows = []
    for _ in range(2):
        conn = db.connect()
        backfill = ingest.apply_packets(conn, packets)
        backfill2 = ingest.apply_packets(conn, packets)  # replaying into the same DB changes nothing
        rows.append(sorted(tuple(r) for r in conn.execute('SELECT stream_epoch, seq, kind FROM stream_packets')))
        ok(rows[-1] == sorted({(p['stream_epoch'], p['seq'], p['kind']) for p in packets}),
           f'stream_packets must hold each (stream_epoch, seq) once: {rows[-1]}')
        ok(backfill and all(1 <= b['limit'] <= 1000 for b in backfill), f'gap 4 -> 9 needs a backfill (limit 1..1000): {backfill}')
        ok(any(b['after_seq'] == 4 for b in backfill), f'backfill must start after the last contiguous seq 4: {backfill}')
        ok(conn.execute("SELECT COUNT(*) FROM receipts WHERE idempotency_key='k1'").fetchone()[0] == 1,
           'action_receipt packet must land in receipts once')
    ok(rows[0] == rows[1], 'two fresh replays must give identical rows')
    ingest.apply_packets(conn, [pkt(1, 0, 'hello'), pkt(1, 1)])
    cur = conn.execute('SELECT stream_epoch, last_seq FROM stream_cursor').fetchone()
    ok(tuple(cur) == (1, 1), f'epoch change must reset the cursor to (1, ...) and continue: {tuple(cur)}')

    k1 = control.idempotency_key('m1', 'launch', 120)
    ok(k1 == control.idempotency_key('m1', 'launch', 120), 'idempotency_key must be deterministic')
    ok(k1 != control.idempotency_key('m1', 'launch', 121), 'idempotency_key must depend on target_tick')
    calls = []

    def post(body):
        calls.append(body)
        return 200, {'ok': True, 'queued': len(body['actions']), 'deduplicated': False}
    acts = [{'kind': 'spot_trade', 'node_id': 'earth', 'commodity': 'lox', 'delta_tonnes': 10.0}]
    r1 = control.dispatch(conn, post, 'm1', 'fuel', 120, acts)
    r2 = control.dispatch(conn, post, 'm1', 'fuel', 120, acts)
    ok(len(calls) == 1, f'second dispatch of the same step must not POST again ({len(calls)} posts)')
    ok(calls[0]['idempotency_key'] == control.idempotency_key('m1', 'fuel', 120), 'POST body must carry the key')
    ok(conn.execute('SELECT COUNT(*) FROM action_batches').fetchone()[0] == 1, 'one action_batches row per key')
    ok(dict(r1).get('idempotency_key') == dict(r2).get('idempotency_key'), 'both dispatches return the same row')
    try:
        control.dispatch(conn, post, 'm2', 'big', 1, acts * 65)
        raise AssertionError('65 actions must raise ValueError')
    except ValueError:
        pass
    st = status.status(conn)
    for k in ('tick', 'cash_usd', 'stream_epoch', 'last_seq', 'open_missions'):
        ok(k in st, f'status() missing {k}')


NULL_PROGRAM = 'def step(telem, mem):\n    return {"throttle": 0.0, "pitch_deg": 90.0}\n'


def check_gnc():
    lint = importlib.import_module('spacerace.vm_lint').lint
    twin = importlib.import_module('spacerace.twin')
    astro = importlib.import_module('spacerace.astro')
    path = os.path.join(ROOT, 'programs', 'ascent_v1.py')
    src = open(path).read()
    ok(len(src.encode()) <= 24576, 'ascent_v1 must be <= 24576 bytes')
    ok(lint(src) == [], f'ascent_v1 must lint clean: {lint(src)}')
    ok(lint('import os\n') != [], 'lint must reject a program with no step() and an import')
    peris = set()
    for seed in range(50):
        r = twin.simulate_ascent(src, seed)
        ok(r == twin.simulate_ascent(src, seed), f'twin must be deterministic for seed {seed}')
        ok(r['seco'] is True, f'seed {seed}: explicit SECO required')
        ok(r['periapsis_km'] >= 145.0, f"seed {seed}: periapsis {r['periapsis_km']} < 145 km")
        ok(r['eccentricity'] < 0.22, f"seed {seed}: eccentricity {r['eccentricity']} >= 0.22")
        ok(r['max_q_kpa'] <= 54.0, f"seed {seed}: max Q {r['max_q_kpa']} > 54 kPa")
        peris.add(round(r['periapsis_km'], 3))
    ok(len(peris) > 1, 'seeds must disperse the result (all 50 periapses identical)')
    ok(twin.simulate_ascent(NULL_PROGRAM, 0)['periapsis_km'] < 145.0, 'a program that never burns cannot reach orbit')
    az = astro.launch_azimuth(-30.955, 60.0)
    expect = math.degrees(math.asin(math.cos(math.radians(60.0)) / math.cos(math.radians(-30.955))))
    ok(abs(az - expect) < 0.05, f'launch_azimuth(-30.955, 60) = {az}, expected {expect:.2f}')
    try:
        astro.launch_azimuth(-30.955, 20.0)
        raise AssertionError('incl < |lat| must raise ValueError')
    except ValueError:
        pass


def check_agents():
    from spacerace import db
    missions = importlib.import_module('spacerace.missions')
    strategist = importlib.import_module('spacerace.strategist')
    ok(missions.STATES == ['PLANNED', 'FUELED', 'AWAITING_WEATHER', 'LAUNCHED', 'IN_TRANSIT', 'ARRIVED', 'DEPLOYED'],
       'STATES must match CONTRACTS.md')
    ok(set(missions.VERIFY) == set(missions.STATES[1:]), 'VERIFY must map every state after PLANNED')
    conn = db.connect()
    conn.execute("INSERT INTO missions (mission_id, state) VALUES ('m1', 'PLANNED'), ('m2', 'PLANNED')")
    seq = [pkt(0, i + 1, missions.VERIFY[s]) for i, s in enumerate(missions.STATES[1:])]
    ok(missions.advance(conn, 'm1', seq) == 'DEPLOYED', 'all verifying packets in order must reach DEPLOYED')
    gap = seq[:3] + seq[4:]  # IN_TRANSIT's packet missing
    got = missions.advance(conn, 'm2', gap)
    ok(got == 'LAUNCHED', f'a missing verifying packet must stall the mission at LAUNCHED, got {got}')
    ok(conn.execute("SELECT state FROM missions WHERE mission_id='m2'").fetchone()[0] == 'LAUNCHED', 'state persisted')
    prompts = []

    def llm(prompt):
        prompts.append(prompt)
        return json.dumps([{'kind': 'fuel', 'params': {'assembly_id': 'asm_starter_lifter_1'}}])
    ids = strategist.propose(conn, llm)
    ok(prompts, 'strategist must call the injected llm')
    ok(ids and conn.execute("SELECT COUNT(*) FROM directives WHERE status='proposed'").fetchone()[0] == len(ids),
       'strategist must write its proposals as directives with status proposed')
    ok(conn.execute('SELECT COUNT(*) FROM action_batches').fetchone()[0] == 0, 'agents must never write action_batches')


def check_economy():
    econ = importlib.import_module('spacerace.economy')
    catalog = fixture('v1_catalog.json')
    order = econ.fuel_order(catalog)
    ok(0 < len(order) <= 32, f'1..32 orders: {len(order)}')
    tot = {}
    for a in order:
        ok(a.get('kind') == 'spot_trade' and a.get('node_id') == 'earth', f'bad action {a}')
        ok(0 < a['delta_tonnes'] <= 500, f'order over 500 t: {a}')
        tot[a['commodity']] = tot.get(a['commodity'], 0) + a['delta_tonnes']
    for c, need in (('lox', 414.1), ('lch4', 90.2), ('lh2', 15.8)):
        ok(need <= tot.get(c, 0) <= need * 1.1, f'{c}: ordered {tot.get(c, 0)} t, need {need} t (<= +10%)')
    ok(set(tot) <= {'lox', 'lch4', 'lh2'}, f'no other propellant (RP-1 does not fuel this rocket): {set(tot)}')
    cost = econ.fuel_cost(catalog, order)
    sp = catalog['spot_prices_earth']
    expect = sum(a['delta_tonnes'] * sp[a['commodity']] for a in order) * 0.94
    ok(abs(cost - expect) <= 0.01 * expect, f'fuel_cost {cost} vs {expect:.0f}')
    for g in (0.0, 0.3, 0.7, 1.0):
        b = econ.rfp_bid(1_000_000, g)
        ok(350_000 <= b <= 1_000_000, f'rfp_bid at {g} = {b} outside 35..100% of ceiling')
    for w in ({'a': 1, 'b': 1, 'c': 1}, {'us': 0.62, 'peer': 0.38}, {'solo': 5}):
        s = econ.consortium_shares(w)
        ok(set(s) == set(w) and sum(s.values()) == 10000 and all(isinstance(v, int) for v in s.values()),
           f'consortium_shares({w}) = {s}')


TRACKS = {'infra': check_infra, 'gnc': check_gnc, 'agents': check_agents, 'economy': check_economy}

if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--track', required=True, choices=sorted(TRACKS))
    track = ap.parse_args().track
    try:
        TRACKS[track]()
    except (AssertionError, ImportError, AttributeError, KeyError, TypeError) as e:
        print(f'FAIL {track}: {type(e).__name__}: {e}')
        sys.exit(1)
    print(f'PASS {track}')
