"""Offline tests for the fleet guardian. python3 -m unittest tests.test_fleet_health -v (no network)."""
import json
import os
import socket
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, 'scripts'))

from spacerace import control, db, fleet_health, ingest  # noqa: E402
import fleet_health as script  # noqa: E402  (scripts/fleet_health.py)


def _no_network(*a, **k):
    raise AssertionError('network access attempted')


socket.socket.connect = _no_network
socket.create_connection = _no_network

COOLANT = ('TELEMETRY ANOMALY [coolant_loop] on lifter-2 (asm-37406) at leo_return: Coolant Loop-A header pressure '
           'decaying (0.0 kPa, leak 15.6 kPa/tick) — switch coolant_loop=2 to isolate onto Loop-B')


def asm(i, label, **kw):
    a = {'assembly_id': i, 'label': label, 'node_id': 'leo_return', 'in_transit': False, 'link_tier': 'high_gain_pass',
         'health': 0.99, 'battery_kwh': 600.0, 'power_ratio': 1.0, 'bus_temp_k': 298.0, 'has_fault': False}
    a.update(kw)
    return a


# Recorded-shape packets (protocol.md section 5 wire form: {seq, tick, kind, data}).
PACKETS = [
    {'seq': 1, 'tick': 700, 'kind': 'action_receipt',
     'data': {'ok': True, 'summary': 'Bound edge-12 site autonomy to asm-900 (fleet-sat-ok)', 'tick': 700}},
    {'seq': 2, 'tick': 701, 'kind': 'telemetry_pulse', 'data': {'tick': 701, 'cash': 3.4e6, 'assemblies': [
        asm('asm-900', 'fleet-sat-ok'),
        asm('asm-901', 'fleet-sat-hurt', health=0.80),
        asm('asm-902', 'fleet-sat-hot', bus_temp_k=352.0),
        asm('asm-903', 'fleet-sat-cooking', bus_temp_k=381.0, health=0.03),
        asm('asm-904', 'fleet-sat-dim', power_ratio=0.7),
        asm('asm-37432', 'compute-sat-1', health=0.5, bus_temp_k=390.0),
        {'assembly_id': 'asm-905', 'label': 'fleet-sat-dark', 'node_id': 'leo_return',
         'link_tier': 'occluded_blackout', 'status': 'blackout'},
        asm('asm-906', 'fleet-pad', node_id='earth_woomera', health=0.5),  # pad: ignored
        asm('asm-907', 'fleet-cruise', in_transit=True, health=0.5),         # in transit: ignored
    ]}},
    {'seq': 3, 'tick': 702, 'kind': 'event', 'data': {'tick': 702, 'severity': 'warning', 'category': 'anomaly',
                                                       'message': COOLANT}},
    {'seq': 4, 'tick': 702, 'kind': 'event', 'data': {'tick': 702, 'severity': 'warning', 'category': 'sel',
                                                       'message': 'SEL latch on fleet-sat-ok (asm-900) at leo_return'}},
]


def steps(props):
    return {(p['assembly_id'], p['step']) for p in props}


class TestPlan(unittest.TestCase):
    def test_fleet_only(self):
        props = fleet_health.plan(PACKETS)
        self.assertEqual(steps(props), {
            ('asm-901', 'repair'), ('asm-902', 'duty-0.5'), ('asm-903', 'duty-0.2'), ('asm-904', 'duty-0.6'),
            ('asm-901', 'rebind:compute_site_v1'), ('asm-902', 'rebind:compute_site_v1'),
            ('asm-903', 'rebind:compute_site_v1'), ('asm-904', 'rebind:compute_site_v1'),
            ('asm-900', 'rebind:compute_site_v1'),  # bound, but reported an SEL
        })
        rep = next(p for p in props if p['step'] == 'repair' and p['assembly_id'] == 'asm-901')
        self.assertEqual(rep['actions'], [{'kind': 'repair_assembly', 'assembly_id': 'asm-901'}])
        self.assertAlmostEqual(rep['est_cost_usd'], 3600.0)  # 20 % x $180
        self.assertEqual(rep['target_tick'], 672)            # 702 // 32 * 32

    def test_include_team_and_coolant(self):
        props = fleet_health.plan(PACKETS, include_team=True, site_source='def step_site(t, m): pass')
        s = steps(props)
        self.assertIn(('asm-37432', 'repair'), s)
        self.assertIn(('asm-37432', 'duty-0.2'), s)
        rb = next(p for p in props if p['assembly_id'] == 'asm-37406')
        self.assertEqual(rb['label'], 'lifter-2')
        self.assertIn('coolant_loop', rb['reason'])
        self.assertEqual([a['kind'] for a in rb['actions']], ['upload_site_autonomy', 'bind_site_autonomy'])
        self.assertFalse(fleet_health.handles_coolant('def step_site(t, m): pass'))

    def test_stored_shape_and_deterministic_keys(self):
        conn = db.connect()
        ingest.apply_packets(conn, [{'stream_epoch': 1, 'seq': p['seq'], 'tick': p['tick'], 'kind': p['kind'],
                                     'payload': {'data': p['data']}} for p in PACKETS])
        args = type('A', (), {'packets': None, 'last': 100})()
        stored = script.load_packets(args, conn)
        a, b = fleet_health.plan(stored), fleet_health.plan(PACKETS)
        self.assertEqual(a, b)
        keys = [control.idempotency_key(p['ref_id'], p['step'], p['target_tick']) for p in a]
        self.assertEqual(len(set(keys)), len(keys))


class FakeClient:
    def __init__(self):
        self.posts, self.seq = [], 10

    def post_actions(self, body):
        self.posts.append(body)
        return 200, {'queued': len(body['actions'])}

    def get_stream(self, after_seq, limit=1000):
        pk = []
        for body in self.posts:
            self.seq += 1
            pk.append({'stream_epoch': 1, 'seq': self.seq, 'tick': 703, 'kind': 'action_receipt',
                       'payload': {'ok': True, 'idempotency_key': body['idempotency_key'], 'action_index': 0}})
        pk = [p for p in pk if p['seq'] > after_seq]
        return 200, {'stream_epoch': 1, 'packets': pk}


class TestScript(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.rec = os.path.join(self.dir, 'rec.json')
        with open(self.rec, 'w') as f:
            json.dump(PACKETS, f)
        self.base = ['--db', os.path.join(self.dir, 'h.sqlite'), '--packets', self.rec, '--confirm-timeout', '1']

    def test_dry_run_posts_nothing(self):
        c = FakeClient()
        props = script.main(self.base, client=c, ask=lambda _: self.fail('must not prompt'))
        self.assertTrue(props)
        self.assertEqual(c.posts, [])

    def test_execute_needs_phrase_and_dedupes(self):
        c = FakeClient()
        script.main(self.base + ['--execute'], client=c, ask=lambda _: 'fix')
        self.assertEqual(c.posts, [])
        props = script.main(self.base + ['--execute'], client=c, ask=lambda _: 'FIX')
        self.assertEqual(len(c.posts), len(props))
        script.main(self.base + ['--execute'], client=c, ask=lambda _: 'FIX')  # re-run: same keys, no new POST
        self.assertEqual(len(c.posts), len(props))


if __name__ == '__main__':
    unittest.main()
