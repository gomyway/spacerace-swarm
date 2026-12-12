"""Offline tests for spacerace/fleet.py and scripts/fleet.py. Run: python3 -m unittest discover -s tests -p test_fleet.py"""
import io
import json
import os
import socket
import sys
import unittest
from contextlib import redirect_stdout

from spacerace import db, fleet, ingest


def _no_network(*a, **k):
    raise AssertionError('network access attempted')


socket.socket.connect = _no_network
socket.create_connection = _no_network


class Server:
    """Fake match server: answers POSTs and whoami, and writes the stream packets the real one would emit."""
    def __init__(self, conn, cash=3_400_000.0, weather=('clear',), fail_step=None, crash_on=None, rud=False,
                 keyed=False, outcome='success'):
        self.conn, self.cash, self.weather = conn, cash, list(weather)
        self.fail_step, self.crash_on, self.rud, self.keyed, self.outcome = fail_step, crash_on, rud, keyed, outcome
        self.seq, self.posts, self.gets, self.n = 100, [], [], 0

    def emit(self, kind, data):
        self.seq += 1
        ingest.apply_packets(self.conn, [{'stream_epoch': 1, 'seq': self.seq, 'tick': self.seq, 'kind': kind,
                                          'payload': {'data': data}}])

    def get(self, path):
        assert path == '/v1/company/whoami', path
        self.gets.append(path)
        w = self.weather.pop(0) if len(self.weather) > 1 else self.weather[0]
        return 200, {'cash_usd': self.cash, 'stream_latest_seq': self.seq,
                     'home_spaceport': {'weather': {'clearance': w, 'next_clear_eta_ticks': 1}}}

    def post(self, body):
        self.posts.append(body)
        key, acts = body['idempotency_key'], body['actions']
        if self.crash_on and self.crash_on in json.dumps(acts) and self.posts.count(body) == 1:
            raise ConnectionError('socket died mid-POST')
        self.emit('telemetry_pulse', {'cash': self.cash, 'assemblies': []})
        for i, a in enumerate(acts):
            self.n += 1
            ok = a['kind'] != self.fail_step
            cid = {'build_assembly': ('kit-%d' if a.get('packed') else 'asm-%d') % self.n,
                   'deploy_kit': 'asm-%d' % self.n, 'launch_transit': 'tr-%d' % self.n}.get(a['kind'])
            d = {'ok': ok, 'summary': f"{a['kind']} {a.get('label', '')}", 'created_id': cid}
            if self.keyed:
                d.update(idempotency_key=key, action_index=i)
            self.emit('action_receipt', d)
            if a['kind'] == 'launch_transit' and ok:
                if self.rud:
                    self.emit('event', {'category': 'rud', 'message': 'RUD at T+60 s'})
                self.emit('flight_playback', {'assembly_id': a['assembly_id'], 'phase': 'ascent', 'outcome': self.outcome})
        return 200, {'ok': True, 'queued': len(acts), 'deduplicated': False}


def make(conn, srv, **cfg):
    return fleet.Fleet(conn, post=srv.post, get=srv.get, cfg=cfg, execute=True, sleep=lambda s: None, out=lambda *a: None)


def kinds(srv):
    return [[a['kind'] for a in b['actions']] for b in srv.posts]


class FleetTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect()

    def test_two_satellites_full_pipeline(self):
        srv = Server(self.conn, weather=('scrub', 'caution', 'clear'))
        make(self.conn, srv, count=2).run()
        one = [['build_assembly'], ['spot_trade'] * 3 + ['refuel_assembly'], ['build_assembly'],
               ['bind_flight_software', 'bind_site_autonomy'], ['launch_transit'], ['deploy_kit'],
               ['bind_site_autonomy', 'set_policy']]
        uploads = ['upload_flight_software', 'upload_site_autonomy']
        self.assertEqual(kinds(srv), one[:3] + [uploads] + one[3:] + one)  # programs uploaded once
        keys = [b['idempotency_key'] for b in srv.posts]
        self.assertEqual(len(keys), len(set(keys)))
        by = {b['actions'][0]['kind'] + str(i): b['actions'] for i, b in enumerate(srv.posts)}
        lifter, kit = by['build_assembly0'][0], by['build_assembly2'][0]
        self.assertEqual((lifter['blueprint_id'], lifter['node_id'], lifter['label']),
                         ('bp_starter_lifter_mk1', 'earth_woomera', 'fleet-lifter-1'))
        self.assertEqual((kit['blueprint_id'], kit['packed'], kit['label']), ('bp-37404', True, 'fleet-kit-1'))
        self.assertEqual(by['spot_trade1'][3], {'kind': 'refuel_assembly', 'assembly_id': 'asm-1', 'lox_tonnes': 414.0,
                                                'lch4_tonnes': 90.2, 'lh2_tonnes': 15.7})
        up = by['upload_flight_software3']
        self.assertTrue(up[0]['name'].startswith('ascent_v1-') and up[0]['phase'] == 'ascent')
        binds = by['bind_flight_software4']
        self.assertEqual([b['assembly_id'] for b in binds], ['asm-1', 'asm-1'])
        self.assertEqual(binds[1]['program_id'], up[1]['name'])
        launch = by['launch_transit5'][0]
        self.assertEqual(launch, {'kind': 'launch_transit', 'assembly_id': 'asm-1', 'destination_node': 'leo_return',
                                  'launch_azimuth_deg': 46.36, 'kits': ['kit-6'], 'weather_override': False})
        self.assertEqual(by['deploy_kit6'][0], {'kind': 'deploy_kit', 'kit_id': 'kit-6', 'label': 'fleet-sat-1'})
        sat = by['bind_site_autonomy7']
        self.assertEqual(sat[1], {'kind': 'set_policy', 'assembly_id': 'asm-12', 'enabled': True})
        self.assertEqual(sat[0]['assembly_id'], 'asm-12')
        rows = self.conn.execute('SELECT sat, step, lifter_id, kit_id, sat_id FROM fleet_progress ORDER BY sat').fetchall()
        self.assertEqual([tuple(r) for r in rows][1], (1, 'done', 'asm-1', 'kit-6', 'asm-12'))
        n = len(srv.posts)
        make(self.conn, srv, count=2).run()  # finished fleet: a re-run posts nothing
        self.assertEqual(len(srv.posts), n)

    def test_crash_mid_post_resumes_with_same_key(self):
        srv = Server(self.conn, crash_on='launch_transit')
        with self.assertRaises(ConnectionError):
            make(self.conn, srv).run()
        before = [b['idempotency_key'] for b in srv.posts]
        make(self.conn, srv).run()
        keys = [b['idempotency_key'] for b in srv.posts]
        self.assertEqual(keys[:len(before)], before)
        self.assertEqual(keys[len(before)], before[-1])  # the launch is re-sent with the SAME key only
        self.assertEqual(len(set(keys)), len(keys) - 1)
        self.assertEqual(self.conn.execute("SELECT step FROM fleet_progress WHERE sat=1").fetchone()[0], 'done')

    def test_failed_receipt_aborts_and_blocks_rerun(self):
        srv = Server(self.conn, fail_step='refuel_assembly')
        with self.assertRaises(fleet.FleetAbort):
            make(self.conn, srv, count=3).run()
        self.assertEqual(kinds(srv)[-1][-1], 'refuel_assembly')
        err = self.conn.execute('SELECT error FROM fleet_progress WHERE sat=1').fetchone()[0]
        self.assertIn('failed receipt', err)
        n = len(srv.posts)
        with self.assertRaises(fleet.FleetAbort):
            make(self.conn, srv, count=3).run()
        self.assertEqual(len(srv.posts), n)

    def test_cash_floor_aborts_before_spending(self):
        srv = Server(self.conn, cash=600_000.0)
        with self.assertRaises(fleet.FleetAbort) as cm:
            make(self.conn, srv).run()
        self.assertIn('reserve', str(cm.exception))
        self.assertEqual(srv.posts, [])

    def test_rud_and_failed_ascent_abort(self):
        for kw in ({'rud': True}, {'outcome': 'rud'}):
            conn = db.connect()
            srv = Server(conn, **kw)
            with self.assertRaises(fleet.FleetAbort):
                make(conn, srv, count=2).run()
            self.assertEqual(kinds(srv)[-1], ['launch_transit'])

    def test_keyed_receipts_matched_by_key(self):
        srv = Server(self.conn, keyed=True)
        make(self.conn, srv).run()
        self.assertEqual(self.conn.execute('SELECT sat_id FROM fleet_progress WHERE sat=1').fetchone()[0], 'asm-12')
        pk = [(1, 'action_receipt', {'ok': True, 'idempotency_key': 'other', 'created_id': 'x'})]
        self.assertIsNone(fleet.match_receipts(pk, 'mine', 1))

    def test_dry_run_posts_nothing(self):
        out = []
        f = fleet.Fleet(db.connect(), cfg={'count': 2}, out=out.append)
        f.run()
        text = '\n'.join(out)
        self.assertIn('fleet-kit-2', text)
        self.assertIn('"launch_azimuth_deg": 46.36', text)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM action_batches').fetchone()[0], 0)

    def test_plan_from_econ_json(self):
        import tempfile
        with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False) as f:
            json.dump({'launches': [{'blueprint': 'bp-37404'}, {'blueprint': None}, {'blueprint': 'bp-37404'}]}, f)
        try:
            p = fleet.plan_from_econ(f.name)
        finally:
            os.unlink(f.name)
        self.assertEqual((p['count'], p['blueprint_id']), (2, 'bp-37404'))

    def test_script_dry_run_and_confirmation(self):
        sys.path.insert(0, os.path.join(fleet.ROOT, 'scripts'))
        import fleet as script  # scripts/fleet.py
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(script.main(['--count', '1']), 0)
            self.assertEqual(script.main(['--execute'], inp=lambda prompt: 'yes'), 1)
        self.assertIn('dry-run only', buf.getvalue())
        self.assertIn('not confirmed', buf.getvalue())


if __name__ == '__main__':
    unittest.main()
