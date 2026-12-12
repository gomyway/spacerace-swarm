"""scripts/learn.py: recovers known rates/slopes from synthetic polls, detects steps, falls back on thin data,
never raises on junk. Offline: any socket use fails the test."""
import math
import os
import random
import socket
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
import learn  # noqa: E402


def _no_net(*a, **k):
    raise AssertionError('network used in an offline test')


socket.socket = _no_net
socket.create_connection = _no_net


def snap(t, supply=100.0, price=500.0, sat=0.5, impacts=(), risk=20.0):
    return {'tick': t, 'nodes': {'leo': {'collision_risk_pct': risk, 'orbital_debris_t': 0.0}},
            'impacts': list(impacts),
            'macro': {'compute': {'clearing_price_usd': price, 'tick_world_supply': supply, 'saturation_ratio': sat}}}


class LearnTest(unittest.TestCase):
    def test_gamma_quantile(self):
        self.assertAlmostEqual(learn._gamma_q(1.0, 1.0, 0.9), math.log(10), places=5)   # exponential
        self.assertAlmostEqual(learn._gamma_p(0.4, learn._gamma_q(0.4, 1.0, 0.9)), 0.9, places=5)

    def test_kill_rate_prior_and_recovery(self):
        k = learn.kill_rate([], 'leo')
        self.assertAlmostEqual(k['mean'], 0.002)
        self.assertTrue(k['est.'])
        self.assertGreater(k['p90'], k['mean'])
        # True kill rate 0.02/tick = impacts at 0.1/tick x HIT_SHARE; each poll repeats the last 50 ticks of impacts.
        rng = random.Random(1)
        imp = [{'id': f'i{t}', 'node_id': 'leo', 'tick': t} for t in range(3000) if rng.random() < 0.1]
        hist = [snap(t, impacts=[i for i in imp if t - 50 <= i['tick'] <= t]) for t in range(0, 3001, 10)]
        k = learn.kill_rate(hist, 'leo')
        self.assertFalse(k['est.'])
        self.assertLess(abs(k['mean'] - 0.02) / 0.02, 0.15, k)  # prior worth 50 ticks vs ~860 decayed: within 15 %
        self.assertGreater(k['p90'], k['mean'])
        self.assertEqual(k['events'], len(imp))                 # repeats across polls counted once
        quiet = learn.kill_rate([snap(t) for t in range(0, 3000, 10)], 'leo')
        self.assertLess(quiet['mean'], 0.001)
        # half-life: old impacts matter less than recent ones
        old = learn.kill_rate([snap(0, impacts=[{'id': 'a', 'node_id': 'leo', 'tick': 0}]), snap(1000)], 'leo')
        new = learn.kill_rate([snap(0), snap(1000, impacts=[{'id': 'a', 'node_id': 'leo', 'tick': 1000}])], 'leo')
        self.assertLess(old['mean'], new['mean'])

    def test_supply_trend(self):
        rng = random.Random(2)
        hist = [snap(t, supply=100 + 0.5 * t + rng.gauss(0, 2)) for t in range(0, 400, 5)]
        hist[10]['macro']['compute']['tick_world_supply'] = 9999   # outlier poll: robust slope shrugs
        tr = learn.supply_trend(hist, 'compute')
        self.assertAlmostEqual(tr['slope'], 0.5, delta=0.03)
        self.assertFalse(tr['est.'])
        # step: +37 % jump between consecutive polls
        hist = [snap(t, supply=100 if t < 200 else 137) for t in range(0, 400, 10)]
        tr = learn.supply_trend(hist, 'compute')
        self.assertEqual(tr['steps'], [200])
        self.assertEqual(tr['last_step_tick'], 200)
        # curve: Q=100 at sat 0.5 -> Qcap 200; P=500 -> P_base 500*1.325; flat supply keeps today's price
        tr = learn.supply_trend([snap(t) for t in range(0, 100, 10)], 'compute')
        self.assertAlmostEqual(tr['qcap'], 200)
        self.assertAlmostEqual(tr['base'], 662.5)
        self.assertAlmostEqual(tr['price'][0], 500)
        self.assertAlmostEqual(tr['price'][300], 500)
        tr = learn.supply_trend([snap(t, supply=100 + t, sat=(100 + t) / 200) for t in range(0, 100, 10)], 'compute')
        self.assertAlmostEqual(tr['price'][100], 500 * (1 + 0.65 * 0.95) / (1 + 0.65 * 290 / 200), delta=1e-6)

    def test_wear_fit(self):
        rng = random.Random(3)
        h, risk, health = [], [], 1.0
        for t in range(300):
            r = rng.uniform(0, 60)
            risk.append((t, r))
            h.append((t, health))
            if t == 100:
                health = 0.95                                     # repair: ignored
            else:
                health -= 0.003 + 0.0002 * r
        h = [x for x in h if not 150 < x[0] < 170]               # a gap: ignored
        clean, per, n = learn.wear_fit(h, risk)
        self.assertAlmostEqual(clean, 0.003, delta=1e-6)
        self.assertAlmostEqual(per, 0.0002, delta=1e-8)
        self.assertGreater(n, 200)
        self.assertEqual(learn.wear_fit(h[:5], risk), (0.002, 0.000155, 4))
        self.assertEqual(learn.wear_fit([(t, 1 - 0.01 * t) for t in range(20)], [(0, 10)])[:2], (0.002, 0.000155))

    def test_params_and_junk(self):
        hist = [snap(t, risk=10 + t % 30) for t in range(0, 300)]
        health = [(t, 1 - sum(0.002 + 0.0001 * (10 + u % 30) for u in range(t))) for t in range(300)]
        p = learn.params(hist, health=health, node='leo')
        self.assertIn('leo', p['kill_rate'])
        self.assertIn('compute', p['price_path'])
        self.assertAlmostEqual(p['wear'][1], 0.0001, delta=1e-8)
        self.assertFalse(p['est.'])
        self.assertTrue(learn.params(hist[:3])['est.'])
        junk = [None, 1, 'x', {}, {'tick': None}, {'tick': 'nan'}, {'tick': 5, 'nodes': None, 'impacts': [None, 3, {}],
                'macro': {'compute': None, 'x': {'tick_world_supply': 'bad'}, 'y': {'tick_world_supply': 0, 'saturation_ratio': 0}}}]
        for h in (None, 3, 'abc', [], junk):
            p = learn.params(h, health=[None, (1,), ('a', 'b'), (1, None)], node='leo', risk=None)
            self.assertTrue(p['est.'])
            self.assertEqual(p['wear'][:2], (0.002, 0.000155))
            learn.kill_rate(h, None)
            learn.supply_trend(h, None)
            learn.wear_fit(h, h)

    def test_beam_floor(self):
        # prior kill 0.002, fallback wear at 25 % risk: 111k x (0.005875 x 0.1 + 0.002) / 1.43 ~ $201 (the ~$200 fact)
        p = {'kill_rate': {}, 'wear': (0.002, 0.000155, 0)}
        self.assertAlmostEqual(learn.beam_floor(p, 'leo', risk_pct=25), 111_000 * 0.0025875 / 1.43, places=6)
        self.assertAlmostEqual(learn.beam_floor(p, 'leo', risk_pct=25, tender=False), 111_000 * 0.007875 / 1.43, places=6)
        self.assertGreater(learn.beam_floor(p, 'leo'), learn.beam_floor(p, 'leo', risk_pct=25))   # unknown risk: 100 %
        # learned kill rate, wear and the node's last polled risk flow through params
        hist = [snap(t, risk=30.0) for t in range(0, 300)]
        lp = learn.params(hist)
        self.assertEqual(lp['risk'], {'leo': 30.0})
        k, (c, per, _) = lp['kill_rate']['leo']['mean'], lp['wear']
        self.assertAlmostEqual(learn.beam_floor(lp, 'leo'), 111_000 * ((c + per * 30) * 0.1 + k) / 1.43, places=6)
        self.assertAlmostEqual(learn.beam_floor(lp, 'leo', units=2.86, book=50_000),
                               50_000 * ((c + per * 30) * 0.1 + k) / 2.86, places=6)
        for junk in (None, {}, {'wear': None, 'kill_rate': 3, 'risk': 'x'}):
            self.assertGreater(learn.beam_floor(junk, 'leo'), 0)


if __name__ == '__main__':
    unittest.main()
