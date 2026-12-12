"""spacerace/policy.py through Client.request: free GETs only, HOLD blocks paid kinds, data/STOP keeps only stows. Offline."""
import os
import tempfile
import unittest

import spacerace
from spacerace import client, policy


class Session:
    def __init__(self):
        self.calls = []

    def request(self, method, url, **kw):
        self.calls.append((method, url))

        class R:
            status_code = 200
            headers = {}
            content = b'{}'

            def json(self):
                return {}
        return R()


def mk(**kw):
    s = Session()
    return client.Client(token='t', url='http://x', session=s, **kw), s


class PolicyTest(unittest.TestCase):
    def setUp(self):
        self.hold, self.stop = spacerace.HOLD, policy.STOP_FILE
        policy.STOP_FILE = os.path.join(tempfile.mkdtemp(), 'STOP')

    def tearDown(self):
        spacerace.HOLD, policy.STOP_FILE = self.hold, self.stop

    def test_free_get_passes_metered_refused(self):
        c, s = mk()
        c.request('GET', '/v1/catalog')
        for path in ('/v1/company/telemetry', '/v1/company/state'):
            with self.assertRaises(policy.PolicyError):
                c.request('GET', path)
        self.assertEqual(len(s.calls), 1)
        mk(allow_metered=True)[0].request('GET', '/v1/company/telemetry')  # explicit opt-in still works

    def test_stands_need_allow_paid(self):
        c, s = mk()
        with self.assertRaises(policy.PolicyError):
            c.request('POST', '/v1/company/test-stand/autonomy', json={})
        self.assertEqual(s.calls, [])
        mk(allow_paid=True)[0].request('POST', '/v1/company/test-stand/autonomy', json={})

    def test_hold_blocks_paid_kinds_only(self):
        spacerace.HOLD = True
        c, s = mk()
        c.request('POST', '/v1/company/actions', json={'actions': [{'kind': 'repack_assembly'}, {'kind': 'deploy_kit'}]})
        for kind in ('build_assembly', 'launch_transit', 'refuel_assembly', 'spot_trade', 'draw_credit', 'transfer_cargo', 'whatever'):
            with self.assertRaises(policy.PolicyError):
                c.request('POST', '/v1/company/actions', json={'actions': [{'kind': 'repack_assembly'}, {'kind': kind}]})
        self.assertEqual(len(s.calls), 1)
        spacerace.HOLD = False
        c.request('POST', '/v1/company/actions', json={'actions': [{'kind': 'build_assembly'}]})

    def test_stop_file_keeps_only_protective(self):
        spacerace.HOLD = False
        open(policy.STOP_FILE, 'w').close()
        c, s = mk()
        c.request('POST', '/v1/company/actions', json={'actions': [{'kind': 'repack_assembly'}, {'kind': 'cancel_queued_command'}]})
        with self.assertRaises(policy.PolicyError):
            c.request('POST', '/v1/company/actions', json={'actions': [{'kind': 'deploy_kit'}]})
        with self.assertRaises(policy.PolicyError):
            mk(allow_paid=True)[0].request('POST', '/v1/company/test-stand/flight', json={})

    def test_dispatch_rejects_before_claiming(self):
        import sqlite3
        from spacerace import control
        spacerace.HOLD = True
        conn = sqlite3.connect(':memory:')
        conn.row_factory = sqlite3.Row
        conn.executescript(open(os.path.join(os.path.dirname(__file__), '..', 'spacerace', 'schema.sql')).read())
        c, s = mk()
        with self.assertRaises(ValueError):
            control.dispatch(conn, c.post_actions, 'd1', 'directive:x', 1, [{'kind': 'launch_transit'}])
        self.assertEqual(s.calls, [])


if __name__ == '__main__':
    unittest.main()
