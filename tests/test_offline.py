"""Offline reproduction of client, stream and daemon with HTTP and WebSocket stubbed.

python3 -m unittest tests.test_offline -v   (standard library only; any socket connect fails the run)
"""
import json
import os
import socket
import tempfile
import threading
import unittest

from spacerace import client, control, daemon, stream


def _no_network(*a, **k):
    raise AssertionError('network access attempted')


socket.socket.connect = _no_network
socket.create_connection = _no_network

FAKE = 'stub-not-a-token'


class Resp:
    def __init__(self, status, body=None, headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}

    def json(self):
        if self._body is None:
            raise ValueError('no json')
        return self._body


class Session:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    def request(self, method, url, params=None, json=None, headers=None, timeout=None):
        self.calls.append((method, url, params, json, headers))
        return self.responses.pop(0)


class FakeClient:
    """Stands in for client.Client at the HTTP layer of the ingestor."""
    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def ws_ticket(self):
        self.calls.append(('POST', '/v1/company/ws-ticket'))
        return {'ticket': 'tk1'}

    def ws_url(self):
        return 'wss://example.invalid/ws/company/stream'

    def get_stream(self, after_seq, limit=1000):
        self.calls.append(('GET', '/v1/company/stream', after_seq, limit))
        return 200, self.pages.pop(0) if self.pages else {'packets': []}


class FakeWS:
    def __init__(self, messages):
        self.messages = messages

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def __iter__(self):
        return iter(self.messages)


def pkt(epoch, seq, kind='tick', **payload):
    return {'stream_epoch': epoch, 'seq': seq, 'tick': seq, 'kind': kind, 'payload': payload}


class ClientTest(unittest.TestCase):
    def test_token_and_url(self):
        self.assertEqual(client.load_token(env={'SPACERACE_API_TOKEN': FAKE}), FAKE)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, '.spacerace_team_token')
            with open(path, 'w') as f:
                f.write(FAKE + '\n')
            self.assertEqual(client.load_token(env={}, path=path), FAKE)
            with self.assertRaises(RuntimeError):
                client.load_token(env={}, path=os.path.join(d, 'missing'))
        self.assertEqual(client.base_url(env={}), 'https://space-race.durableintel.com')
        self.assertEqual(client.base_url(env={'SPACERACE_API_URL': 'http://x.test/'}), 'http://x.test')
        c = client.Client(token=FAKE, url='https://h.test', session=Session([]))
        self.assertNotIn(FAKE, repr(c))
        self.assertEqual(c.ws_url(), 'wss://h.test/ws/company/stream')

    def test_429_waits_retry_after(self):
        waits = []
        s = Session([Resp(429, headers={'Retry-After': '3'}), Resp(200, {'ticket': 't'})])
        c = client.Client(token=FAKE, url='https://h.test', session=s, sleep=waits.append)
        self.assertEqual(c.ws_ticket(), {'ticket': 't'})
        self.assertEqual(waits, [3.0])
        self.assertEqual([x[:2] for x in s.calls], [('POST', 'https://h.test/v1/company/ws-ticket')] * 2)
        self.assertEqual(s.calls[0][4]['Authorization'], 'Bearer ' + FAKE)


class StreamTest(unittest.TestCase):
    def test_ticket_after_seq_hello_lagged_backfill(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'data', 'spacerace.sqlite')
            conn = stream.open_db(path)
            self.assertTrue(os.path.exists(path))
            # cursor already at (7, 2) from an earlier session
            stream.Ingestor(conn, FakeClient([])).apply([pkt(7, 0, 'hello'), pkt(7, 1), pkt(7, 2)])
            self.assertEqual(stream.cursor(conn), (7, 2))
            fc = FakeClient([{'stream_epoch': 8, 'packets': [pkt(8, 2), pkt(8, 3)]}])
            urls = []
            msgs = [json.dumps(pkt(8, 0, 'hello')), json.dumps(pkt(8, 1)),
                    json.dumps({'kind': 'stream_lagged', 'seq': 0, 'stream_epoch': 8, 'payload': {}}),
                    json.dumps(pkt(8, 4, 'action_receipt', idempotency_key='k1', action_index=0, ok=True))]

            def connect(url):
                urls.append(url)
                return FakeWS(msgs)

            stream.Ingestor(conn, fc, connect=connect).run_once()
            self.assertEqual(fc.calls[0], ('POST', '/v1/company/ws-ticket'))
            self.assertIn('after_seq=2', urls[0])
            self.assertIn(('GET', '/v1/company/stream', 1, 1000), fc.calls)
            self.assertEqual(stream.cursor(conn), (8, 4))
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM receipts').fetchone()[0], 1)

    def test_gap_backfill(self):
        conn = stream.open_db(':memory:')
        fc = FakeClient([{'stream_epoch': 1, 'packets': [pkt(1, 2), pkt(1, 3)]}])
        ing = stream.Ingestor(conn, fc)
        ing.handle(json.dumps(pkt(1, 0, 'hello')))
        ing.handle(json.dumps(pkt(1, 1)))
        ing.handle(json.dumps(pkt(1, 4)))
        self.assertEqual(fc.calls, [('GET', '/v1/company/stream', 1, 2)])
        self.assertEqual(stream.cursor(conn), (1, 4))


class DaemonTest(unittest.TestCase):
    def test_approved_directive_dispatched_once(self):
        import spacerace
        hold, spacerace.HOLD = spacerace.HOLD, False  # policy gate refuses paid kinds under HOLD (tests/test_policy.py)
        self.addCleanup(setattr, spacerace, 'HOLD', hold)
        conn = stream.open_db(':memory:')
        conn.execute("INSERT INTO directives (directive_id, kind, params, proposed_by, created_tick, status) VALUES "
                     "('d1', 'spot_trade', ?, 'economy', 5, 'approved'), ('d2', 'spot_trade', '{}', 'x', 5, 'proposed')",
                     (json.dumps({'actions': [{'kind': 'spot_trade', 'node_id': 'earth'}]}),))
        bodies = []

        def post(body):
            bodies.append(body)
            return 200, {'ok': True}

        ticks, stop = [], threading.Event()

        def sleep(s):
            ticks.append(s)
            if len(ticks) >= 3:
                stop.set()

        daemon.run(conn, post, stop, clock=lambda: 0.0, sleep=sleep)
        self.assertEqual(ticks, [1.0, 1.0, 1.0])
        self.assertEqual(len(bodies), 1)
        self.assertEqual(bodies[0]['idempotency_key'], control.idempotency_key('d1', 'directive:spot_trade', 5))
        row = conn.execute("SELECT status, result_ref FROM directives WHERE directive_id = 'd1'").fetchone()
        self.assertEqual(tuple(row), ('executed', bodies[0]['idempotency_key']))
        self.assertEqual(conn.execute("SELECT status FROM directives WHERE directive_id = 'd2'").fetchone()[0],
                         'proposed')
        # re-approving the same directive never POSTs again
        conn.execute("UPDATE directives SET status = 'approved' WHERE directive_id = 'd1'")
        daemon.tick(conn, post)
        self.assertEqual(len(bodies), 1)


if __name__ == '__main__':
    unittest.main()
