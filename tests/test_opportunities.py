"""scripts/opportunities.py: each kind fires and stays silent, malformed inputs never raise, no network. Offline."""
import os
import socket
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'scripts'))
from opportunities import opportunities, MINING_COST, ZEROG_CASH  # noqa: E402

TICK = 4900


def rfp(rid, **kw):
    base = {'id': rid, 'kind': 'commodity_delivery', 'commodity': 'pgms', 'quantity': 5.0, 'payout': 900000.0,
            'bid_deadline_tick': TICK + 100, 'target_node': 'earth', 'my_bid': None,
            'min_kw': None, 'min_bandwidth': None, 'sustain_ticks': None}
    base.update(kw)
    return base


def kinds(out):
    return [o['kind'] for o in out]


def run(snap=None, book=None, rfps=None, **kw):
    return opportunities({'tick': TICK} if snap is None else snap, book, rfps, **kw)


class NoNetwork(unittest.TestCase):
    def setUp(self):
        self._conn = socket.socket.connect
        socket.socket.connect = lambda *a, **k: (_ for _ in ()).throw(AssertionError('network used'))

    def tearDown(self):
        socket.socket.connect = self._conn


class Silent(NoNetwork):
    def test_empty(self):
        self.assertEqual(run(), [])
        self.assertEqual(run(book={'orders': []}, rfps={'rfps': []}), [])

    def test_match_over(self):
        book = {'orders': [{'commodity': 'water_ice', 'side': 'sell'}]}
        self.assertEqual(run(book=book, ticks_left=0), [])
        self.assertEqual(run({'tick': 10080}, book), [])
        self.assertEqual(kinds(run(book=book, ticks_left=50)), ['zero_g'])


class ZeroG(NoNetwork):
    def test_fires_on_sell_only(self):
        self.assertEqual(run(book={'orders': [{'commodity': 'refined_rare', 'side': 'buy'},
                                              {'commodity': 'metals', 'side': 'sell'}]}), [])
        out = run(book={'orders': [{'commodity': 'refined_rare', 'side': 'sell'}, {'commodity': 'water_ice', 'side': 'sell'}]})
        self.assertEqual(kinds(out), ['zero_g'])
        o = out[0]
        self.assertEqual(o['action'], 'propose')
        self.assertIn('refined_rare, water_ice', o['title'])
        self.assertIn('capsule leg unbuilt', o['why'])
        self.assertIn('two reentry stands', o['why'])
        self.assertIn(f'{ZEROG_CASH:,.0f}', o['why'])

    def test_bare_list_book(self):
        self.assertEqual(kinds(run(book=[{'commodity': 'water_ice', 'side': 'sell'}])), ['zero_g'])


class Mining(NoNetwork):
    def test_rfp(self):
        for c in ('pgms', 'thorium_isotopes', 'rare_metals'):
            out = run(rfps={'rfps': [rfp('m', commodity=c)]})
            self.assertEqual(kinds(out), ['mining'], c)
            self.assertIn('NO-GO', out[0]['why'])
            self.assertIn('no way home', out[0]['why'])
            self.assertIn('lunar lander', out[0]['why'])
            self.assertIn('1.28M', out[0]['why'])
        self.assertEqual(MINING_COST, 1_280_000)

    def test_rfp_silent(self):
        for r in (rfp('closed', bid_deadline_tick=TICK), rfp('past', bid_deadline_tick=TICK - 1),
                  rfp('mine', my_bid={'ask_payout': 1}), rfp('bio', commodity='zero_g_biopharma'),
                  rfp('nodl', bid_deadline_tick=None), rfp('bad', bid_deadline_tick='soon'),
                  rfp('nan', bid_deadline_tick=float('nan'))):
            self.assertEqual(run(rfps=[r]), [], r['id'])

    def test_rare_earths_orders(self):
        self.assertEqual(run(book={'orders': [{'commodity': 'rare_earths', 'side': 'buy'}]}), [])
        out = run(book={'orders': [{'commodity': 'rare_earths', 'side': 'sell'}]})
        self.assertEqual(kinds(out), ['mining'])
        self.assertIn('NO-GO', out[0]['why'])

    def test_deposit(self):
        cat = {'nodes': {'shackleton_rim': {'deposits': {'water_ice': 0.06, 'rare_earths': 0.004}}}}
        out = run({'tick': TICK, 'catalog': cat})
        self.assertEqual(kinds(out), ['mining'])
        self.assertIn('shackleton_rim rare_earths 0.004', out[0]['title'])
        lst = {'nodes': [{'id': 'x', 'revealed_deposits': {'pgms': 0.01}}]}
        self.assertEqual(kinds(run({'tick': TICK, 'catalog': lst})), ['mining'])
        for silent in ({'nodes': {'a': {'deposits': {'water_ice': 0.5, 'pgms': 0}}}}, {'nodes': {}}, {}, 'junk'):
            self.assertEqual(run({'tick': TICK, 'catalog': silent}), [], silent)


class Rfps(NoNetwork):
    def test_power_and_comms_at_leo(self):
        rs = [rfp('p', kind='sustained_power', commodity=None, target_node='leo_return', min_kw=40, sustain_ticks=200),
              rfp('c', kind='comms_coverage', commodity=None, target_node='sso_polar', min_bandwidth=500, sustain_ticks=100)]
        out = run(rfps={'rfps': rs})
        self.assertEqual(kinds(out), ['rfp', 'rfp'])
        self.assertIn('min_kw 40', out[0]['why'])
        self.assertIn('sustain_ticks 200', out[0]['why'])
        self.assertIn('$900,000', out[0]['why'])
        self.assertIn('min_bandwidth 500', out[1]['why'])

    def test_silent(self):
        for r in (rfp('moon', kind='sustained_power', target_node='moon'),
                  rfp('late', kind='sustained_power', target_node='leo_return', bid_deadline_tick=TICK),
                  rfp('survey', kind='body_survey', target_node='leo_return')):
            self.assertEqual(run(rfps=[r]), [], r['id'])


class Rideshare(NoNetwork):
    def test_fires(self):
        ls = [{'id': 'L1', 'service_kind': 'launch_rideshare', 'description': 'seeking 2 t to leo_freeflyer'},
              {'id': 'L2', 'service_kind': 'haulage', 'seeking': True, 'description': 'need launch quote'}]
        out = run({'tick': TICK, 'listings': {'listings': ls}})
        self.assertEqual(kinds(out), ['rideshare', 'rideshare'])
        self.assertIn('L1', out[0]['title'])

    def test_silent(self):
        ls = [{'id': 'offer', 'service_kind': 'launch_rideshare', 'description': '2 t to LEO, $50k/t'},
              {'id': 'ours', 'service_kind': 'launch_rideshare', 'description': 'seeking', 'provider_id': 'co-36906'},
              {'id': 'fuel', 'service_kind': 'depot_fuel', 'description': 'seeking lox'}]
        self.assertEqual(run({'tick': TICK, 'listings': ls}), [])


class Malformed(NoNetwork):
    def test_never_raises(self):
        junk = (None, 0, 'x', [], {}, [None, 1, 'a'], {'orders': 'x'}, {'rfps': {'a': 1}}, {'orders': [None, {'side': None}]},
                [{'bid_deadline_tick': float('nan')}], {'tick': 'x'}, {'tick': None, 'catalog': [], 'listings': 5},
                {'tick': TICK, 'nodes': {'a': {'grades': {'pgms': 'x'}}}}, {'tick': TICK, 'listings': [{'seeking': True}]})
        for s in junk:
            for b in junk:
                for r in junk:
                    for tl in (None, 'x', -1, 100):
                        out = opportunities(s, b, r, tl)
                        self.assertIsInstance(out, list)
                        for o in out:
                            self.assertEqual(set(o), {'kind', 'title', 'why', 'action'})
                            self.assertEqual(o['action'], 'propose')

    def test_partial_junk_keeps_good_rows(self):
        book = {'orders': [None, 'x', {'side': 'sell'}, {'commodity': 'water_ice', 'side': 'SELL'}]}
        rfps = [None, {'kind': 'sustained_power'}, rfp('ok', bid_deadline_tick=str(TICK + 5))]
        self.assertEqual(sorted(kinds(run({'tick': str(TICK)}, book, rfps))), ['mining', 'zero_g'])


if __name__ == '__main__':
    unittest.main()
