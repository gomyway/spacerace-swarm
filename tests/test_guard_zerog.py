"""scripts/guard_v2.py, zero-g factory: sector classification, no R9 for it, and the Z1 idle stow."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'scripts'))
import guard_v2 as g  # noqa: E402

NODE = 'leo_freeflyer'


def fac(health=0.95, **kw):
    return {'assembly_id': 'asm-z', 'label': 'zerog-factory-1', 'node_id': NODE, 'in_transit': False,
            'link_tier': 'high_gain_pass', 'health': health, **kw}


def obs(tick, rows, risk=34.5, beam=360.0, compute=250.0):
    return {'tick': tick, 'epoch': 1, 'pulse_tick': tick, 'assemblies': rows, 'receipts': [],
            'nodes': {NODE: {'risk': risk, 'debris': 0.0}}, 'impacts': [], 'prices': {'beam': beam, 'compute': compute}}


def stows(guard, seq):
    out = []
    for o in seq:
        out += [(d['tick'], d['rule']) for d in guard.step(o)[1] if d['action'] == 'stow']
    return out


class ZeroG(unittest.TestCase):
    def test_classification(self):
        for lab in ('zerog-factory-1', 'ZEROG-FACTORY-2', 'zerog_site_v1'):
            self.assertEqual(g.sector_of(lab), 'zero_g_manufacturing')
        self.assertEqual(g.SITE_FOR[g.sector_of('zerog-factory-1')], 'zerog_site_v1')
        self.assertNotIn('zero_g_manufacturing', g.CFG['price_min'])
        self.assertEqual((g.sector_of('beam-1'), g.sector_of('compute-lt2'), g.sector_of('zerog-lifter-1')),
                         ('beam', 'compute', None))

    def test_running_factory_and_low_prices_never_stow(self):
        seq = [obs(100 + t, [fac(duty_cycle=1.0)], beam=1.0, compute=1.0) for t in range(30)]
        self.assertEqual(stows(g.Guard(), seq), [])

    def test_idle_two_ticks_stows(self):
        for idle in ({'duty_cycle': 0.0}, {'duty_cycle': 0}, {'flare_active': True}, {'in_conjunction': True},
                     {'duty_cycle': 0.0, 'batch_in_progress': None}):
            with self.subTest(idle=idle):
                seq = [obs(100, [fac(duty_cycle=1.0)]), obs(101, [fac(**idle)]), obs(102, [fac(**idle)])]
                self.assertEqual(stows(g.Guard(), seq), [(102, 'Z1')])

    def test_one_idle_tick_or_unknown_duty_or_batch_running_does_not_stow(self):
        blip = [obs(100, [fac(duty_cycle=0.0)]), obs(101, [fac(duty_cycle=0.5)]), obs(102, [fac(duty_cycle=0.0)])]
        self.assertEqual(stows(g.Guard(), blip), [])
        self.assertEqual(stows(g.Guard(), [obs(100 + t, [fac()]) for t in range(5)]), [])   # no duty field: not idle
        busy = [obs(100 + t, [fac(duty_cycle=0.0, batch_in_progress=True)]) for t in range(5)]
        self.assertEqual(stows(g.Guard(), busy), [])

    def test_stow_batch_and_node_risk(self):
        guard = g.Guard()
        b = []
        for o in [obs(100, [fac(duty_cycle=0.0)]), obs(101, [fac(duty_cycle=0.0)])]:
            b += guard.step(o)[0]
        self.assertEqual([[a['kind'] for a in acts] for _, acts in b], [['repack_assembly']])
        self.assertEqual(stows(g.Guard(), [obs(100 + t, [fac(duty_cycle=1.0)], risk=60.0) for t in range(3)]),
                         [(100, 'R4')])

    def test_repacked_factory_kit_gets_the_zerog_site(self):
        guard = g.Guard()
        guard.step(obs(100, [fac(duty_cycle=0.0)]))
        guard.step(obs(101, [fac(duty_cycle=0.0)]))
        guard.step(dict(obs(102, [fac(duty_cycle=0.0)]), receipts=[
            {'tick': 102, 'ok': True, 'summary': 'repacked zerog-factory-1', 'created_id': 'kit-77'}]))
        self.assertEqual(guard.kits['kit-77']['site'], 'zerog_site_v1')


if __name__ == '__main__':
    unittest.main()
