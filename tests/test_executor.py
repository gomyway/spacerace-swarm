"""scripts/executor.py: every kind's allowed path, every hard limit, idempotency, unknown-blocks. Offline: any real
network or subprocess call fails the test."""
import os
import socket
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'scripts'))
import executor as ex  # noqa: E402


def _no_net(*a, **k):
    raise AssertionError('real network / subprocess call in an offline test')


socket.socket.connect = _no_net
socket.create_connection = _no_net
subprocess.run = subprocess.Popen = _no_net
ex.STOP = '/nonexistent/STOP'

GRANTS = {'opportunities': {
    'rfp': {'max_usd': 50_000, 'until_tick': 9000},
    'rideshare': {'max_usd': 0, 'until_tick': 9000},
    'zero_g': {'max_usd': 700_000, 'until_tick': 9000},
    'fleet': {'max_usd': 1_000_000, 'max_units': 3, 'until_tick': 9000, 'site_id': 'edge-42686'},
    'tender': {'max_usd': 300_000, 'until_tick': 9000}}}


class Fake:
    def __init__(self, post=(200, {'ok': True}), code=0, fail_on=None):
        self.posts, self.cmds, self.post_r, self.code, self.fail_on = [], [], post, code, fail_on

    def post_actions(self, body):
        self.posts.append(body)
        if isinstance(self.post_r, Exception):
            raise self.post_r
        return self.post_r

    def run(self, cmd):
        self.cmds.append(cmd)
        if self.fail_on and self.fail_on in cmd:
            return 1, 'boom'
        return self.code, ''


def ctx(fake, **kw):
    c = dict(tick=5000, cash=3.0e6, nev=3.0e6, book_at_risk=0.0, hold=False, stopped=False, grants=GRANTS, state={},
             window_open=lambda n: True, pad_foreign=[], tenders_at=['leo_return'],
             post_actions=fake.post_actions, run=fake.run)
    c.update(kw)
    return c


RFP = {'kind': 'rfp', 'asset_ready': True, 'cost_usd': 100_000,
       'rfp': {'id': 'rfp-7', 'payout': 200_000, 'bid_deadline_tick': 5100}}
LIFTER = {'label': 'lifter-ap2', 'node_id': 'earth_woomera', 'capacity_t': 4.0, 'destination_node': 'leo_return'}
RIDE = {'kind': 'rideshare', 'lifter': LIFTER}
ACCEPT = {'kind': 'rideshare', 'lifter': LIFTER,
          'proposal': {'contract_id': 'p2p-9', 'payment': 80_000, 'escrowed': True, 'terms': {'quantity': 3.0}}}
ZG = {'kind': 'zero_g', 'capsule_ready': True, 'inputs': [
    {'node_id': 'earth_woomera', 'commodity': 'refined_rare', 'price': 40_000, 'quantity': 5},
    {'node_id': 'leo_return', 'commodity': 'water_ice', 'price': 5_000, 'quantity': 3}]}
FLEET = {'kind': 'fleet', 'node': 'leo_return', 'kit': 'beam1', 'site': 'beam_site_v1b', 'site_id': 'edge-42686',
         'tag_prefix': 'ap', 'build_receipt': True}   # blueprint already built: build + launch in one pass


class ExecutorTest(unittest.TestCase):
    def go(self, opp, fake=None, **kw):
        fake = fake or Fake()
        c = ctx(fake, **kw)
        return ex.execute(opp, c), fake, c

    # ---- allowed paths -------------------------------------------------------------------------------------------
    def test_rfp_bid(self):
        r, f, c = self.go(RFP)
        self.assertEqual(r['status'], 'done', r)
        self.assertEqual([b['actions'] for b in f.posts], [[{'kind': 'submit_rfp_bid', 'rfp_id': 'rfp-7', 'ask_payout': 180_000.0}]])
        self.assertEqual(c['state']['spent']['rfp'], 18_000.0)   # 10 % bond
        self.assertEqual(f.cmds, [])

    def test_rfp_unprofitable_or_unservable(self):
        r, f, _ = self.go(dict(RFP, cost_usd=190_000))
        self.assertEqual(r['status'], 'refused')
        r, f, _ = self.go(dict(RFP, asset_ready=False))
        self.assertIn('no service asset and no approved fundable mission', r['reasons'])
        r, f, _ = self.go(dict(RFP, asset_ready=False, mission='tender'))   # a funded mission grant covers it
        self.assertEqual(r['status'], 'done', r)

    def test_rideshare_listing_and_accept(self):
        r, f, _ = self.go(RIDE)
        self.assertEqual(r['status'], 'done', r)
        a = f.posts[0]['actions'][0]
        self.assertEqual((a['kind'], a['service_kind'], a['unit_price'], a['capacity']),
                         ('publish_service_listing', 'launch_rideshare', 26_000, 4.0))
        r, f, _ = self.go(ACCEPT)
        self.assertEqual(f.posts[0]['actions'], [{'kind': 'accept_p2p_contract', 'contract_id': 'p2p-9'}])

    def test_rideshare_cheap_or_unescrowed_refused(self):
        cheap = dict(ACCEPT, proposal=dict(ACCEPT['proposal'], payment=60_000))
        self.assertEqual(self.go(cheap)[0]['status'], 'refused')
        bare = dict(ACCEPT, proposal=dict(ACCEPT['proposal'], escrowed=False))
        self.assertEqual(self.go(bare)[0]['status'], 'refused')

    def test_zero_g_runs_steps_then_waits_for_arrival(self):
        r, f, c = self.go(ZG)
        self.assertEqual(r['status'], 'waiting', r)
        self.assertEqual([x[1:3] for x in f.cmds],
                         [['scripts/preflight.py', '--kit'], ['scripts/zerog_factory.py', 'build'], ['scripts/zerog_factory.py', 'launch']])
        self.assertTrue(all('--execute' in x for x in f.cmds[1:]))
        buys = f.posts[0]['actions']
        self.assertEqual([(b['kind'], b['side'], b['commodity'], b['quantity']) for b in buys],
                         [('post_market_order', 'buy', 'refined_rare', 0.75), ('post_market_order', 'buy', 'water_ice', 2.4)])
        f2 = Fake()
        r2 = ex.execute(dict(ZG, arrived=True), dict(c, post_actions=f2.post_actions, run=f2.run))
        self.assertEqual(r2['status'], 'done', r2)
        self.assertEqual(f2.posts, [])
        self.assertEqual([x[2] for x in f2.cmds], ['deploy'])

    def test_zero_g_refusals(self):
        r, f, _ = self.go(dict(ZG, capsule_ready=False))
        self.assertTrue(any('capsule leg missing' in w for w in r['reasons']))
        self.assertEqual((f.posts, f.cmds), ([], []))
        r, f, _ = self.go(dict(ZG, inputs=ZG['inputs'][:1]))
        self.assertTrue(any('not for sale' in w for w in r['reasons']))

    def test_fleet_next_tag_and_max_units(self):
        r, f, c = self.go(FLEET, labels=['beam-kit-ap1'])
        self.assertEqual(r['status'], 'done', r)
        self.assertEqual([x[1:3] for x in f.cmds], [['scripts/preflight.py', '--kit'], ['scripts/fly.py', 'build'], ['scripts/fly.py', 'launch']])
        self.assertIn('ap2', f.cmds[1])
        self.assertEqual(f.cmds[2][-4:], ['--site', 'beam_site_v1b', '--site-id', 'edge-42686'])
        self.assertEqual(c['state']['spent']['fleet'], ex.LIFTER_FUEL + ex.BEAM1_KIT)
        c['grants'] = {'opportunities': {'fleet': dict(GRANTS['opportunities']['fleet'], max_usd=700_000)}}
        r = ex.execute(FLEET, dict(c, labels=['beam-kit-ap1']))   # ap3: cumulative $770k > $700k
        self.assertTrue(any('does not cover' in w for w in r['reasons']), r)
        c['grants'] = {'opportunities': {'fleet': dict(GRANTS['opportunities']['fleet'], max_usd=5e6, max_units=2)}}
        r = ex.execute(FLEET, dict(c, labels=['beam-kit-ap1']))
        self.assertTrue(any('max_units' in w for w in r['reasons']), r)

    def test_fleet_needs_tender(self):
        r, f, _ = self.go(FLEET, tenders_at=[])
        self.assertTrue(any('no tender' in w for w in r['reasons']))
        g = {'opportunities': {'fleet': dict(GRANTS['opportunities']['fleet'], max_usd=2e6, tender=True)}}
        r, f, _ = self.go(FLEET, tenders_at=[], grants=g, nev=4e6)
        self.assertEqual(r['status'], 'done', r)
        self.assertEqual(f.cmds[-1][1], 'scripts/tender_mission.py')

    def test_mining_always_refused(self):
        r, f, _ = self.go({'kind': 'mining', 'title': 'x'})
        self.assertEqual(r['status'], 'refused')
        self.assertEqual((f.posts, f.cmds), ([], []))

    # ---- hard limits: each one alone refuses, nothing sent --------------------------------------------------------
    def test_each_limit_refuses(self):
        cases = {
            'hold': (RFP, dict(hold=True)),
            'stop': (RFP, dict(stopped=lambda: True)),
            'no grant': (RFP, dict(grants={})),
            'expired': (RFP, dict(tick=9001, grants={'opportunities': {'rfp': {'max_usd': 50_000, 'until_tick': 5000}}})),
            'grant too small': (RFP, dict(grants={'opportunities': {'rfp': {'max_usd': 1_000, 'until_tick': 9000}}})),
            'cash floor': (FLEET, dict(cash=1.8e6)),
            'loss > 20% NEV': (FLEET, dict(nev=1.8e6)),
            'book > 35% NEV': (FLEET, dict(book_at_risk=700_000)),
            'window closed': (FLEET, dict(window_open=lambda n: False)),
            'human on pad': (FLEET, dict(pad_foreign=['lifter-pr3'])),
            'zero_g window': (ZG, dict(window_open=lambda n: False)),
            'nev unknown': (RFP, dict(nev=None)),
        }
        for name, (opp, kw) in cases.items():
            with self.subTest(name):
                r, f, _ = self.go(opp, **kw)
                self.assertEqual(r['status'], 'refused', (name, r))
                self.assertEqual((f.posts, f.cmds), ([], []), name)

    def test_stop_file_refuses(self):
        old = ex.STOP
        ex.STOP = __file__   # any existing path
        try:
            self.assertEqual(self.go(RFP)[0]['status'], 'refused')
        finally:
            ex.STOP = old

    def test_forbidden_commands_and_fields(self):
        self.assertFalse(ex._cmd_ok(['python3', 'scripts/fly.py', 'status']))
        self.assertFalse(ex._cmd_ok(['python3', 'scripts/stand_run.py']))
        self.assertFalse(ex._cmd_ok(['python3', 'scripts/fly.py', 'build', '--x', '/v1/company/telemetry']))
        self.assertTrue(ex._cmd_ok(['python3', 'scripts/fly.py', 'build', '--kit', 'beam']))
        orig = ex._plan_rideshare
        ex.PLANS['rideshare'] = lambda o, c: dict(orig(o, c), steps=[('post', 'x', [{'kind': 'transfer_cargo', 'node_id': 'e'}])])
        try:
            r, f, _ = self.go(RIDE)
        finally:
            ex.PLANS['rideshare'] = orig
        self.assertTrue(any('not allowed' in w for w in r['reasons']))
        self.assertEqual(f.posts, [])

    # ---- idempotency and unknown ----------------------------------------------------------------------------------
    def test_second_call_does_nothing_and_keys_fixed(self):
        r, f, c = self.go(RFP)
        key = f.posts[0]['idempotency_key']
        r2 = ex.execute(RFP, c)
        self.assertEqual(r2['status'], 'refused')
        self.assertIn('rfp:rfp-7 already done', r2['reasons'])
        self.assertEqual(len(f.posts), 1)
        _, f3, _ = self.go(RFP)
        self.assertEqual(f3.posts[0]['idempotency_key'], key)   # same (kind, id) -> same key on a fresh state

    def test_failure_marks_unknown_and_blocks_kind(self):
        for fake in (Fake(post=(500, {})), Fake(post=TimeoutError('read timed out'))):
            with self.subTest(fake.post_r):
                r, f, c = self.go(RFP, fake)
                self.assertEqual(r['status'], 'unknown')
                self.assertEqual(c['state']['executed']['rfp:rfp-7']['status'], 'unknown')
                other = dict(RFP, rfp=dict(RFP['rfp'], id='rfp-8'))
                r2 = ex.execute(other, c)
                self.assertTrue(any('rfp blocked' in w for w in r2['reasons']), r2)
                self.assertEqual(len(f.posts), 1)
                del c['state']['blocked']['rfp']   # a human clears it
                self.assertEqual(ex.execute(other, c)['status'], 'unknown')   # cleared: runs again (fake still fails)

    def test_paid_step_failure_unknown_preflight_fail_refused(self):
        r, f, c = self.go(FLEET, Fake(fail_on='launch'))
        self.assertEqual(r['status'], 'unknown')
        self.assertIn('fleet', c['state']['blocked'])
        r, f, c = self.go(FLEET, Fake(fail_on='scripts/preflight.py'))
        self.assertEqual(r['status'], 'refused')
        self.assertEqual(c['state']['executed'], {})
        self.assertEqual(c['state']['spent']['fleet'], 0)
        self.assertEqual(len(f.cmds), 1)

    def test_stop_mid_mission_waits_then_resumes(self):
        calls = {'n': 0}

        def stopped():
            calls['n'] += 1
            return calls['n'] == 3   # check() reads once; STOP lands before the second step
        r, f, c = self.go(FLEET, stopped=stopped)
        self.assertEqual(r['status'], 'waiting', r)
        self.assertEqual(len(f.cmds), 1)
        f2 = Fake()
        r2 = ex.execute(FLEET, dict(c, stopped=False, run=f2.run))
        self.assertEqual(r2['status'], 'done', r2)
        self.assertEqual([x[2] for x in f2.cmds], ['build', 'launch'])
        self.assertIn('ap1', f2.cmds[0])
        self.assertEqual(c['state']['spent']['fleet'], ex.LIFTER_FUEL + ex.BEAM1_KIT)   # counted once


    # ---- structured fields from opportunities.py -------------------------------------------------------------------
    def test_structured_rfp_rideshare_zero_g(self):
        rfp = {'kind': 'rfp', 'asset_ready': True, 'cost_usd': 100_000, 'rfp_id': 'rfp-7', 'payout_cap_usd': 200_000,
               'deadline_tick': 5100, 'service': 'power', 'node': 'leo_return'}
        r, f, _ = self.go(rfp)
        self.assertEqual(f.posts[0]['actions'], [{'kind': 'submit_rfp_bid', 'rfp_id': 'rfp-7', 'ask_payout': 180_000.0}], r)
        acc = {'kind': 'rideshare', 'proposal_id': 'p2p-9', 'tonnes': 3.0, 'usd_per_t': 27_000, 'escrowed': True, 'lifter': LIFTER}
        r, f, _ = self.go(acc)
        self.assertEqual(f.posts[0]['actions'], [{'kind': 'accept_p2p_contract', 'contract_id': 'p2p-9'}], r)
        lst = {'kind': 'rideshare', 'listing_id': 'lst-3', 'tonnes': 2.0, 'usd_per_t': 30_000, 'lifter': 'lifter-ap2',
               'node': 'earth_woomera'}
        r, f, _ = self.go(lst)
        a = f.posts[0]['actions'][0]
        self.assertEqual((a['node_id'], a['unit_price'], a['capacity']), ('earth_woomera', 30_000, 2.0), r)
        zg = {'kind': 'zero_g', 'capsule_ready': True, 'inputs': [
            {'commodity': 'refined_rare', 'tonnes': 1, 'usd_per_t': 40_000, 'order_id': 'o1'},
            {'commodity': 'water_ice', 'tonnes': 3, 'usd_per_t': 5_000, 'order_id': 'o2'}]}
        r, f, _ = self.go(zg)
        self.assertEqual([(b['node_id'], b['commodity'], b['quantity'], b['limit_price']) for b in f.posts[0]['actions']],
                         [('earth', 'refined_rare', 0.75, 40_000), ('earth', 'water_ice', 2.4, 5_000)], r)

    def test_fed_straight_from_opportunities(self):
        import opportunities as op
        snap = {'tick': 5000, 'lifter': LIFTER,
                'listings': [{'id': 'L1', 'seeking': True, 'description': 'need launch rideshare', 'capacity': 2.0,
                              'unit_price': 30_000, 'provider_id': 'other'}],
                'contracts': [{'contract_id': 'c9', 'status': 'proposed', 'escrowed': True, 'payment': 90_000,
                               'proposer_id': 'other', 'terms': {'quantity': 3.0, 'service_kind': 'launch_rideshare'}}]}
        ride = [o for o in op.opportunities(snap, None, None, 1000) if o['kind'] == 'rideshare']
        self.assertEqual(len(ride), 2, ride)
        for o in ride:
            r, f, _ = self.go(o)
            self.assertEqual(r['status'], 'done', (o, r))
        self.assertEqual(f.posts[0]['actions'], [{'kind': 'accept_p2p_contract', 'contract_id': 'c9'}])

    def test_missing_fields_refuse_with_reason(self):
        cases = [({'kind': 'rfp', 'cost_usd': 1, 'asset_ready': True}, 'rfp_id'),
                 ({'kind': 'rfp', 'rfp_id': 'x', 'payout_cap_usd': 9e4, 'cost_usd': 1, 'asset_ready': True}, 'deadline_tick'),
                 ({'kind': 'rideshare', 'proposal_id': 'p'}, 'tonnes'),
                 ({'kind': 'rideshare', 'proposal_id': 'p', 'tonnes': 1, 'usd_per_t': 3e4, 'escrowed': True}, 'capacity'),
                 ({'kind': 'rideshare', 'listing_id': 'l'}, 'idle lifter'),
                 ({'kind': 'zero_g', 'capsule_ready': True, 'inputs': [{'commodity': 'water_ice'}, 'junk']}, 'not for sale'),
                 (dict(FLEET, kit='beam'), 'not buildable'),
                 (dict(FLEET, site_id='edge-1'), 'differs')]
        for opp, word in cases:
            with self.subTest(word):
                r, f, _ = self.go(opp)
                self.assertEqual(r['status'], 'refused', r)
                self.assertTrue(any(word in w for w in r['reasons']), r)
                self.assertEqual((f.posts, f.cmds), ([], []))
        g = {'opportunities': {'fleet': {k: v for k, v in GRANTS['opportunities']['fleet'].items() if k != 'site_id'}}}
        r, f, _ = self.go(dict(FLEET, site_id=None), grants=g)
        self.assertTrue(any('edge-' in w for w in r['reasons']), r)
        r, f, _ = self.go(FLEET, grants=g)   # site_id from the opportunity when the grant has none
        self.assertEqual(r['status'], 'done', r)

    def test_fleet_first_unit_builds_alone_then_waits_for_receipt(self):
        first = {k: v for k, v in FLEET.items() if k != 'build_receipt'}
        r, f, c = self.go(first)
        self.assertEqual(r['status'], 'waiting', r)
        self.assertEqual([x[1:3] for x in f.cmds], [['scripts/preflight.py', '--kit'], ['scripts/fly.py', 'build']])
        self.assertEqual(f.cmds[1], ['python3', 'scripts/fly.py', 'build', '--kit', 'beam1', '--tag', 'ap1', '--dest', 'leo_return'])
        f2 = Fake()
        r = ex.execute(dict(first, kit='beam1'), dict(c, run=f2.run))   # another fleet opp resumes ap1, no new build
        self.assertEqual((r['status'], f2.cmds), ('waiting', []), r)
        r = ex.execute(first, dict(c, run=f2.run, labels=['beam1-kit-ap1']))   # receipt: kit seen in the asset stream
        self.assertEqual(r['status'], 'done', r)
        self.assertEqual([x[2] for x in f2.cmds], ['launch'])
        self.assertEqual(c['state']['built_kits'], ['beam1'])
        f3 = Fake()
        r = ex.execute(first, dict(c, run=f3.run, labels=['beam1-kit-ap1']))   # ap2: built blueprint, one pass
        self.assertEqual((r['status'], [x[2] for x in f3.cmds]), ('done', ['--kit', 'build', 'launch']), r)
        self.assertIn('ap2', f3.cmds[1])


if __name__ == '__main__':
    unittest.main(verbosity=1)
