"""RFP watcher tests: HTTP stubbed, in-memory DB.

python3 -m unittest tests.test_rfp_watch -v   (standard library only; any socket connect fails the run)
"""
import json
import re
import socket
import unittest

from spacerace import daemon, db, economy, rfp_watch, strategist


def _no_network(*a, **k):
    raise AssertionError('network access attempted')


socket.socket.connect = _no_network
socket.create_connection = _no_network

CAPS = {
    'commodities': {'zero_g_biopharma': {'tonnes_per_100_ticks': 4.0, 'first_delivery_tick': 2600}},
    'relay_nodes': ['leo_return'],
    'power_nodes': {},
    'cash_usd': 3400000,
}


def rfp(rid, **kw):
    base = {
        'auction_mode': 'reverse_auction', 'awarded_bidders': {}, 'bid_count': 0, 'bid_deadline_tick': 1400,
        'bids': {}, 'commodity': 'zero_g_biopharma', 'deadline_tick': 10000, 'id': rid,
        'kind': 'commodity_delivery', 'max_winners': 1, 'min_bandwidth': None, 'min_kw': None,
        'min_nodes_surveyed': None, 'my_bid': None, 'payout': 920000.0, 'quantity': 10.0, 'release_tick': 1200,
        'sustain_ticks': None, 'target_node': 'earth', 'template_id': rid, 'title': rid, 'winners': [],
    }
    base.update(kw)
    return base


def response(rfps, tick=1300):
    return {'rfps': rfps, 'consortiums': [], 'public_utilities': [], 'tick': tick}


def directives(conn):
    return [dict(r) for r in conn.execute('SELECT * FROM directives ORDER BY rowid')]


def actions_of(row):
    return json.loads(row['params'])['actions']


class OpenRfpsTest(unittest.TestCase):
    def test_closed_bid_and_awarded_are_ignored(self):
        rfps = [
            rfp('open'),
            rfp('at_deadline', bid_deadline_tick=1300),
            rfp('past_deadline', bid_deadline_tick=1250),
            rfp('already_bid', my_bid={'ask_payout': 900000.0}),
            rfp('awarded', winners=['co-1']),
            rfp('awarded_map', awarded_bidders={'co-1': 500000.0}),
            rfp('two_winners_one_left', max_winners=2, winners=['co-1']),
        ]
        got = rfp_watch.open_rfps(response(rfps), 1300)
        self.assertEqual([r['id'] for r in got], ['open', 'two_winners_one_left'])
        self.assertEqual(rfp_watch.open_rfps(rfps, 1300), got)  # a bare list works too
        self.assertEqual(rfp_watch.open_rfps(response(rfps), 1399)[0]['ticks_left'], 1)
        self.assertEqual(rfp_watch.open_rfps(response(rfps), 1400), [])
        self.assertEqual(rfp_watch.open_rfps({}, 1300), [])

    def test_annotations(self):
        r = rfp('x', payout=1250000.0, bid_count=2, bids={'co-1': {'ask_payout': 800000.0}, 'co-2': 700000.0})
        got = rfp_watch.open_rfps([r], 1300)[0]
        self.assertEqual(got['ticks_left'], 100)
        self.assertEqual(got['bond_usd'], 125000.0)
        self.assertEqual(got['competition'], {'bid_count': 2, 'lowest_ask': 700000.0})
        self.assertNotIn('ticks_left', r)  # the input is not mutated
        redacted = rfp_watch.open_rfps([rfp('y', bid_count=3)], 1300)[0]
        self.assertEqual(redacted['competition'], {'bid_count': 3, 'lowest_ask': None})


class FeasibilityTest(unittest.TestCase):
    def test_commodity(self):
        # 10 t at 4 t / 100 ticks from tick 2600 is done at 2850
        v = rfp_watch.feasibility(rfp('a'), CAPS)
        self.assertEqual((v['feasible'], v['slack_ticks']), (True, 7150))
        self.assertIsInstance(v['reason'], str)
        late = rfp_watch.feasibility(rfp('a', deadline_tick=2800), CAPS)
        self.assertEqual((late['feasible'], late['slack_ticks']), (False, -50))
        self.assertIn('late', late['reason'])
        other = rfp_watch.feasibility(rfp('a', commodity='pgms'), CAPS)
        self.assertFalse(other['feasible'])
        self.assertIn('pgms', other['reason'])
        # production cannot start before the current tick
        self.assertEqual(rfp_watch.feasibility(rfp('a'), CAPS, tick=3000)['slack_ticks'], 6750)

    def test_bond_against_cash(self):
        poor = dict(CAPS, cash_usd=50000)
        v = rfp_watch.feasibility(rfp('a'), poor)
        self.assertFalse(v['feasible'])
        self.assertIn('bond', v['reason'])
        self.assertTrue(rfp_watch.feasibility(rfp('a'), dict(CAPS, cash_usd=92000))['feasible'])
        unknown = {k: v for k, v in CAPS.items() if k != 'cash_usd'}
        self.assertFalse(rfp_watch.feasibility(rfp('a'), unknown)['feasible'])

    def test_other_kinds(self):
        comms = rfp('c', kind='comms_coverage', commodity=None, quantity=None, target_node='leo_return',
                    min_bandwidth=50.0, sustain_ticks=400, deadline_tick=2000)
        v = rfp_watch.feasibility(comms, CAPS, tick=1300)
        self.assertEqual((v['feasible'], v['slack_ticks']), (True, 300))
        self.assertFalse(rfp_watch.feasibility(dict(comms, target_node='lunar_orbit'), CAPS, tick=1300)['feasible'])
        self.assertFalse(rfp_watch.feasibility(dict(comms, sustain_ticks=800), CAPS, tick=1300)['feasible'])
        weak = dict(CAPS, relay_nodes={'leo_return': {'bandwidth': 10.0}})
        self.assertFalse(rfp_watch.feasibility(comms, weak, tick=1300)['feasible'])

        power = rfp('p', kind='sustained_power', commodity=None, quantity=None, target_node='leo_return',
                    min_kw=200.0, sustain_ticks=300, deadline_tick=2000)
        self.assertFalse(rfp_watch.feasibility(power, CAPS, tick=1300)['feasible'])
        ok = dict(CAPS, power_nodes={'leo_return': {'kw': 238.0, 'online_tick': 1500}})
        self.assertEqual(rfp_watch.feasibility(power, ok, tick=1300)['slack_ticks'], 200)
        self.assertFalse(rfp_watch.feasibility(power, dict(CAPS, power_nodes={'leo_return': 100.0}))['feasible'])

        survey = rfp('s', kind='body_survey', commodity=None, quantity=None, min_nodes_surveyed=3)
        self.assertFalse(rfp_watch.feasibility(survey, CAPS)['feasible'])
        self.assertTrue(rfp_watch.feasibility(survey, dict(CAPS, nodes_surveyed=3))['feasible'])
        self.assertFalse(rfp_watch.feasibility(rfp('u', kind='mystery'), CAPS)['feasible'])


class ProposeTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect()

    def test_one_directive_per_feasible_rfp(self):
        rfps = [rfp('bio'), rfp('pgm', commodity='pgms', payout=1250000.0),
                rfp('closed', bid_deadline_tick=1200), rfp('mine', my_bid={'ask_payout': 1.0})]
        ids = rfp_watch.propose(self.conn, response(rfps), 1300, CAPS)
        rows = directives(self.conn)
        self.assertEqual([r['directive_id'] for r in rows], ids)
        self.assertEqual(len(rows), 1)
        self.assertEqual(actions_of(rows[0]),
                         [{'kind': 'submit_rfp_bid', 'rfp_id': 'bio', 'ask_payout': 920000.0}])
        params = json.loads(rows[0]['params'])
        self.assertEqual(params['bond_usd'], 92000.0)
        self.assertEqual(params['ticks_left'], 100)
        self.assertEqual((rows[0]['created_tick'], rows[0]['expires_tick']), (1300, 1399))
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM action_batches').fetchone()[0], 0)

    def test_infeasible_logged_not_proposed(self):
        rfps = [rfp('pgm', commodity='pgms', payout=1250000.0), rfp('closed', commodity='pgms', bid_deadline_tick=1)]
        self.assertEqual(rfp_watch.propose(self.conn, response(rfps), 1300, CAPS), [])
        self.assertEqual(directives(self.conn), [])
        logs = [dict(r) for r in self.conn.execute('SELECT * FROM decisions_log')]
        self.assertEqual(len(logs), 1)  # the closed one is not worth a line
        self.assertEqual((logs[0]['agent'], logs[0]['tick']), ('rfp_watch', 1300))
        self.assertIn('pgm', logs[0]['summary'])
        self.assertIn('no capability for commodity pgms', logs[0]['summary'])
        payload = json.loads(logs[0]['payload'])
        self.assertEqual((payload['rfp_id'], payload['ceiling_usd']), ('pgm', 1250000.0))
        self.assertFalse(payload['feasibility']['feasible'])
        # the same reason is logged once, a new reason gets a new line
        rfp_watch.propose(self.conn, response(rfps), 1310, CAPS)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM decisions_log').fetchone()[0], 1)
        caps = dict(CAPS, commodities={'pgms': {'tonnes_per_100_ticks': 0.01, 'first_delivery_tick': 5000}})
        rfp_watch.propose(self.conn, response(rfps), 1320, caps)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM decisions_log').fetchone()[0], 2)
        # once it becomes feasible it is proposed
        caps = dict(CAPS, commodities={'pgms': {'tonnes_per_100_ticks': 1.0, 'first_delivery_tick': 5000}})
        self.assertEqual(len(rfp_watch.propose(self.conn, response(rfps), 1330, caps)), 1)

    def test_dedupe_across_passes(self):
        first = rfp_watch.propose(self.conn, response([rfp('bio')]), 1300, CAPS)
        second = rfp_watch.propose(self.conn, response([rfp('bio'), rfp('bio2')]), 1301, CAPS, aggressiveness=0.5)
        self.assertEqual(len(first), 1)
        self.assertEqual(len(second), 1)
        self.assertEqual([actions_of(r)[0]['rfp_id'] for r in directives(self.conn)], ['bio', 'bio2'])
        # still deduped after the directive leaves 'proposed'
        self.conn.execute("UPDATE directives SET status = 'rejected'")
        self.assertEqual(rfp_watch.propose(self.conn, response([rfp('bio')]), 1302, CAPS), [])
        self.assertEqual(len(directives(self.conn)), 2)

    def test_dedupe_against_strategist_directive(self):
        strategist.propose(self.conn, lambda p: json.dumps(
            [{'kind': 'submit_rfp_bid', 'params': {'rfp_id': 'bio', 'ask_payout': 500000.0}}]))
        self.assertEqual(rfp_watch.propose(self.conn, response([rfp('bio')]), 1300, CAPS), [])
        self.assertEqual(len(directives(self.conn)), 1)

    def test_ask_clamped_to_band(self):
        for i, g in enumerate((-5.0, 0.0, 0.3, 1.0, 7.0)):
            for count in (0, 4):
                conn = db.connect()
                r = rfp(f'r{i}', payout=1000000.0, bid_count=count)
                rfp_watch.propose(conn, response([r]), 1300, CAPS, aggressiveness=g)
                ask = actions_of(directives(conn)[0])[0]['ask_payout']
                self.assertGreaterEqual(ask, 350000.0)
                self.assertLessEqual(ask, 1000000.0)
                if count == 0:
                    self.assertEqual(ask, 1000000.0)  # a sole bidder wins at the ceiling
                else:
                    self.assertEqual(ask, economy.rfp_bid(1000000.0, g))
        contested = rfp_watch.open_rfps([rfp('c', payout=1000000.0, bid_count=2)], 1300)[0]
        self.assertEqual(rfp_watch.ask_for(contested, 1.0), 350000.0)
        self.assertEqual(rfp_watch.ask_for(contested, 0.0), 1000000.0)

    def test_row_shape_matches_strategist(self):
        strategist.propose(self.conn, lambda p: json.dumps(
            [{'kind': 'submit_rfp_bid', 'params': {'rfp_id': 'other', 'ask_payout': 500000.0}}]))
        self.conn.execute('INSERT INTO company_snapshots (tick, cash_usd, payload) VALUES (1300, 1.0, ?)', ('{}',))
        rfp_watch.propose(self.conn, response([rfp('bio')]), 1300, CAPS)
        theirs, ours = directives(self.conn)
        self.assertEqual(theirs['proposed_by'], 'strategist')
        self.assertEqual(ours['proposed_by'], 'rfp_watch')
        self.assertEqual(list(ours), list(theirs))
        for col in ours:
            self.assertEqual(type(ours[col]), type(theirs[col]) if col not in ('created_tick', 'expires_tick')
                             else int, col)
        self.assertRegex(theirs['directive_id'], r'^dir-[0-9a-f]{16}$')
        self.assertRegex(ours['directive_id'], r'^dir-[0-9a-f]{16}$')
        self.assertEqual(ours['directive_id'], rfp_watch.directive_id('bio'))
        self.assertEqual((ours['kind'], ours['status'], ours['approved_by'], ours['result_ref']),
                         (theirs['kind'], 'proposed', None, None))
        self.assertIn(ours['kind'], strategist.KINDS)
        self.assertIsInstance(json.loads(ours['params']), dict)

    def test_daemon_posts_exactly_the_bid_after_approval(self):
        import spacerace
        hold, spacerace.HOLD = spacerace.HOLD, False  # policy gate refuses paid kinds under HOLD (tests/test_policy.py)
        self.addCleanup(setattr, spacerace, 'HOLD', hold)
        rfp_watch.propose(self.conn, response([rfp('bio')]), 1300, CAPS)
        posted = []

        def post(body):
            posted.append(body)
            return 200, {'ok': True}
        self.assertEqual(daemon.tick(self.conn, post), [])  # 'proposed' is never executed
        self.assertEqual(posted, [])
        self.conn.execute("UPDATE directives SET status = 'approved', approved_by = 'human'")
        daemon.tick(self.conn, post)
        self.assertEqual(len(posted), 1)
        self.assertEqual(posted[0]['actions'], [{'kind': 'submit_rfp_bid', 'rfp_id': 'bio', 'ask_payout': 920000.0}])
        self.assertEqual(directives(self.conn)[0]['status'], 'executed')


class WatchOnceTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect()
        self.calls = []

    def http_get(self, body, status=200):
        def get(path):
            self.calls.append(path)
            return status, body
        return get

    def test_summary_and_dedupe(self):
        body = response([rfp('bio'), rfp('pgm', commodity='pgms'), rfp('closed', bid_deadline_tick=1300)])
        s1 = rfp_watch.watch_once(self.conn, self.http_get(body), CAPS)
        self.assertEqual(self.calls, ['/v1/rfps'])
        self.assertEqual((s1['ok'], s1['tick'], s1['open']), (True, 1300, 2))
        self.assertEqual(len(s1['proposed']), 1)
        self.assertEqual([i['rfp_id'] for i in s1['infeasible']], ['pgm'])
        self.assertRegex(json.dumps(s1), re.compile('no capability'))
        s2 = rfp_watch.watch_once(self.conn, self.http_get(response(body['rfps'], tick=1301)), CAPS)
        self.assertEqual((s2['proposed'], s2['already_proposed']), ([], ['bio']))
        self.assertEqual(len(directives(self.conn)), 1)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM decisions_log').fetchone()[0], 1)
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM action_batches').fetchone()[0], 0)

    def test_http_error_writes_nothing(self):
        for status, body in ((500, None), (429, {'error': 'slow down'}), (200, None)):
            s = rfp_watch.watch_once(self.conn, self.http_get(body, status), CAPS)
            self.assertFalse(s['ok'])
        self.assertEqual(directives(self.conn), [])
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM decisions_log').fetchone()[0], 0)

    def test_cash_falls_back_to_snapshot(self):
        caps = {k: v for k, v in CAPS.items() if k != 'cash_usd'}
        s = rfp_watch.watch_once(self.conn, self.http_get(response([rfp('bio')])), caps)
        self.assertEqual(len(s['infeasible']), 1)
        self.conn.execute('INSERT INTO company_snapshots (tick, cash_usd, payload) VALUES (1300, 500000.0, ?)', ('{}',))
        s = rfp_watch.watch_once(self.conn, self.http_get(response([rfp('bio')])), caps)
        self.assertEqual(len(s['proposed']), 1)


if __name__ == '__main__':
    unittest.main()
