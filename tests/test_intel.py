"""Offline test of spacerace/intel.py and scripts/intel_poll.py (HTTP stubbed; any socket connect fails).

python3 -m unittest tests.test_intel -v
"""
import io
import os
import socket
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'scripts'))
from spacerace import intel  # noqa: E402
import intel_poll  # noqa: E402


def _no_network(*a, **k):
    raise AssertionError('network access attempted')


socket.socket.connect = _no_network
socket.create_connection = _no_network


def world(tick, our_nev, top_nev, compute_price, comms):
    return {
        '/v1/leaderboard': {'tick': tick, 'leaderboard': [
            {'rank': 1, 'score': {'company_id': 'co-1', 'name': 'TopCo', 'net_economic_value': top_nev,
                                  'physical_off_earth_assets_value': top_nev / 2}},
            {'rank': 2, 'score': {'company_id': 'co-36906', 'name': 'ancientscience', 'net_economic_value': our_nev,
                                  'physical_off_earth_assets_value': 0}},
        ]},
        '/v1/market/macro': {'sectors': {
            'orbital_compute': {'base_price_usd': 620.0, 'clearing_price_usd': compute_price,
                                'saturation_ratio': 3.0, 'tick_world_supply': 270, 'demand_capacity': 90},
            'beamed_energy': {'base_price_usd': 480.0, 'clearing_price_usd': 405.0, 'saturation_ratio': 0.25},
        }},
        '/v1/p2p/listings': {'listings': [{'listing_id': 'L1', 'kind': 'haulage'}]},
        '/v1/rfps': {'rfps': [], 'consortiums': [], 'public_utilities': []},
        '/v1/comms': {'messages': comms},
    }


class IntelTest(unittest.TestCase):
    def setUp(self):
        self.conn = intel.connect(':memory:')
        self.calls = []

    def stub(self, w):
        def get(path, params=None):
            self.calls.append((path, params))
            return 200, w[path]
        return get

    def test_poll_dedup_and_report(self):
        msg = {'tick': 100, 'from': 'co-1', 'topic': 'hi', 'body': 'compute for sale'}
        r = intel.poll_once(self.conn, self.stub(world(100, 3.4e6, 9e6, 210.0, [msg])))
        self.assertEqual(set(r.values()), {'stored'})
        # same tick again: nothing new stored
        r = intel.poll_once(self.conn, self.stub(world(100, 3.5e6, 9e6, 210.0, [msg])))
        self.assertEqual(set(r.values()), {'dup'})
        self.assertEqual(self.conn.execute('SELECT nev FROM intel_leaderboard WHERE company_id="co-36906"').fetchall(),
                         [(3.4e6,)])
        # next tick: repeated comms message deduped, new one added; comms asked with since_tick
        msg2 = {'tick': 104, 'from': 'co-2', 'topic': 'x', 'body': 'rideshare'}
        intel.poll_once(self.conn, self.stub(world(104, 3.6e6, 9.5e6, 200.0, [msg, msg2])))
        self.assertEqual(self.calls[-1], ('/v1/comms', {'since_tick': 84}))
        n = self.conn.execute("SELECT COUNT(*) FROM intel_items WHERE endpoint='comms'").fetchone()[0]
        self.assertEqual(n, 2)
        rep = intel.report(self.conn)
        self.assertIn('rank   2', rep)
        self.assertIn('TopCo', rep)
        self.assertIn('+500,000/tick', rep)
        self.assertIn('orbital_compute: $200.0 sat 3.000', rep)
        self.assertIn('d$-10.0', rep)
        self.assertIn('rideshare', rep)

    def test_errors_do_not_store(self):
        def get(path, params=None):
            if path == '/v1/rfps':
                raise OSError('boom')
            return (503, None) if path == '/v1/comms' else (200, world(5, 1, 2, 300.0, [])[path])
        r = intel.poll_once(self.conn, get)
        self.assertEqual(r['rfps'], 'error OSError')
        self.assertEqual(r['comms'], 'http 503')
        self.assertEqual(r['leaderboard'], 'stored')
        self.assertEqual(intel.report(intel.connect(':memory:')), 'no leaderboard data yet')

    def test_only_free_endpoints(self):
        for p in intel.ENDPOINTS.values():
            self.assertNotIn('/company/', p)
        with self.assertRaises(ValueError):
            intel_poll.make_get('')('/v1/company/state')
        with self.assertRaises(ValueError):
            intel_poll.make_get('')('/v1/company/telemetry')

    def test_cli_report(self):
        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, 'i.sqlite')
            c = intel.connect(db)
            intel.poll_once(c, self.stub(world(7, 1e6, 2e6, 250.0, [])))
            c.close()
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(intel_poll.main(['report', '--db', db]), 0)
            self.assertIn('beamed_energy', buf.getvalue())


if __name__ == '__main__':
    unittest.main()
