"""The judge-facing status server is read-only and reads only free endpoints (no network: fixture + stub)."""
import io
import json
import os
import tempfile
import unittest

from spacerace import status_server as ss

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
FIXTURE = os.path.join(ROOT, 'fixtures', 'stream-sample.jsonl')
FREE = {'/v1/company/stream', '/v1/company/whoami', '/v1/catalog', '/v1/market/macro', '/v1/leaderboard'}


class _Sock:
    """An in-memory request: the handler runs without any socket."""

    def __init__(self, raw):
        self.rfile, self.out = io.BytesIO(raw), io.BytesIO()

    def makefile(self, mode, *a):
        return self.rfile

    def send(self, data):
        self.out.write(data)
        return len(data)

    sendall = send


def call(col, method, path):
    sock = _Sock(f'{method} {path} HTTP/1.1\r\nHost: t\r\nContent-Length: 0\r\n\r\n'.encode())
    ss.make_handler(col)(sock, ('127.0.0.1', 0), None)
    head, _, body = sock.out.getvalue().partition(b'\r\n\r\n')
    return int(head.split()[1]), body.decode()


class StatusServerTest(unittest.TestCase):
    def test_fixture_status_and_405_on_writes(self):
        col = ss.load_fixture(ss.Collector(source='fixture'), FIXTURE)
        code, body = call(col, 'GET', '/status')
        s = json.loads(body)
        self.assertEqual((code, s['tick'], s['cash_usd'], s['spend_hold']), (200, 1326, 3457690.35, True))
        self.assertEqual([(a['label'], a['node'], a['health'], a['state']) for a in s['assemblies']],
                         [('lifter-2', 'leo_return', 0.42, 'fault'), ('compute-sat-1', 'leo_return', 0.51, 'operating')])
        self.assertEqual((len(s['receipts']), len(s['events'])), (31, 50))
        self.assertTrue(s['preflight']['pass'])                # beam_site_v1b: 4/4 stands on record (ef0a4f7), fixture window clean
        self.assertEqual(set(s['market']), {'orbital_compute', 'beamed_energy'})
        self.assertIn('collision_risk_pct', s['nodes']['leo_return'])
        logs = call(col, 'GET', '/logs')[1].splitlines()
        self.assertEqual((len(logs), json.loads(logs[-1])['kind']), (104, 'event'))
        self.assertIn('compute-sat-1', call(col, 'GET', '/')[1])
        for method in ('POST', 'PUT', 'DELETE', 'PATCH'):
            self.assertEqual(call(col, method, '/status')[0], 405)

    def test_live_poller_reads_only_free_endpoints(self):
        asked = []

        def get(path, params=None):
            asked.append(path)
            return 200, {'packets': [], 'latest_seq': 0, 'leaderboard': [], 'nodes': [], 'tick': 1}

        poller = ss.Poller(ss.Collector(source='test'), get=get)
        for now in (0.0, 100.0, 200.0):
            poller.once(now)
        self.assertEqual(set(asked), FREE)

    def test_guard_log_is_tailed_once_and_only_complete_lines(self):
        rows = [{'kind': 'guard', 'tick': 3200, 'asset': 'asm-1', 'action': 'stow', 'rule': 'R3', 'inputs': {'debris_t': 4.6}},
                {'kind': 'guard', 'tick': 3201, 'asset': 'asm-1', 'action': 'ALERT', 'rule': 'E3', 'inputs': {'health': 0.41}},
                {'kind': 'guard', 'tick': 3202, 'asset': None, 'action': 'send_stow', 'rule': 'E2', 'inputs': {}}]
        col = ss.Collector(source='test')
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'log.jsonl')
            third = json.dumps(rows[2])
            with open(path, 'w') as f:
                f.write(json.dumps(rows[0]) + '\n' + json.dumps(rows[1]) + '\n' + third[:20])
            self.assertEqual(col.tail_guard(path), 2)
            self.assertEqual(json.loads(call(col, 'GET', '/status')[1])['guard']['decisions'], rows[:2])
            with open(path, 'a') as f:
                f.write(third[20:] + '\n')
            self.assertEqual((col.tail_guard(path), col.tail_guard(path)), (1, 0))
        guard = json.loads(call(col, 'GET', '/status')[1])['guard']
        self.assertEqual((guard['decisions'], guard['last_tick']), (rows, 3202))
        self.assertEqual([json.loads(x) for x in call(col, 'GET', '/logs')[1].splitlines()], rows)
        self.assertIn('ALERT', call(col, 'GET', '/')[1])

    def test_launch_window_is_median_risk_debris_and_quiet_ticks(self):
        w = ss.RiskWindow()
        for k, risk in enumerate([30, 44, 60, 38, 41, 70, 35, 43, 39, 40]):      # median 41: two spikes do not close it
            w.add(100 + k, float(risk), 1.0)
        self.assertTrue(w.passed())
        w.add(110, 40.0, 1.0, impact_ticks=[108])                                # an impact 2 ticks ago closes it
        self.assertEqual((w.passed(), w.quiet_ticks()), (False, 2))
        w.add(128, 40.0, 4.2, impact_ticks=[108])                                # quiet again, but debris over 4 t
        self.assertFalse(w.passed())
        w.add(129, 40.0, 3.0, impact_ticks=[108])
        self.assertTrue(w.passed())

    def test_launch_trigger_needs_every_condition_at_once(self):
        col = ss.Collector(source='test')
        col.tick = 4300
        col.market = {'beamed_energy': {'price_usd': 165.0, 'base_price_usd': 480.0, 'saturation_ratio': 2.9,
                                        'world_supply': 396.0, 'unit': 'MWh'}}
        for t in range(4291, 4301):
            col.windows['leo_return'].add(t, 30.0, 1.0)
            col.windows['leo_freeflyer'].add(t, 20.0, 0.5)          # clean, but no transfer twin on record
        orig = ss._static_checks
        ss._static_checks = lambda site: [('stands', True, '')]
        try:
            t = col.launch_trigger()
            self.assertEqual((t['met'], t['nodes_open']), (True, ['leo_return']))
            col.windows['leo_return'].add(4301, 30.0, 9.0)             # a debris jump closes it
            self.assertFalse(col.launch_trigger()['met'])
            col.windows['leo_return'].add(4302, 30.0, 1.0)
            col.market['beamed_energy']['price_usd'] = 120.0             # so does a price under the floor
            self.assertFalse(col.launch_trigger()['met'])
            self.assertIn('Launch trigger', ss.render_html(col.status()))
        finally:
            ss._static_checks = orig


if __name__ == '__main__':
    unittest.main()
