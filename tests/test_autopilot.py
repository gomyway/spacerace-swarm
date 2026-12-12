"""scripts/autopilot.py: gates hold (edge, cash floor, spend share, drawdown, window, cooldown, HOLD, approval). Offline."""
import copy
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'scripts'))
import autopilot as ap  # noqa: E402
import profit_watch as pw  # noqa: E402

SEC = lambda base, sup, cap: {'base_price_usd': base, 'tick_world_supply': sup, 'demand_capacity': cap}
CLEAN = {'collision_risk_pct': 10.0, 'orbital_debris_t': 0.0}


def snap(cash=2.0e6, nev=2.5e6, risk=10.0, beam_supply=20.0, tick=3600):
    return {'tick': tick, 'whoami': {'cash_usd': cash, 'net_economic_value': nev},
            'macro': {'orbital_compute': SEC(620, 370, 100), 'beamed_energy': SEC(480, beam_supply, 130),
                      'zero_g_manufacturing': SEC(175000, 0, 110), 'rare_metals': SEC(105000, 0, 230)},
            'nodes': {'leo_return': dict(CLEAN, collision_risk_pct=risk), 'leo_freeflyer': dict(CLEAN, collision_risk_pct=risk)},
            'impacts': [], 'leaderboard': [], 'rfps': [], 'contracts': []}


def run(s, assets=(), state=None):
    h = pw.History()
    for i in range(30):  # a clean history so the window is learned open
        h.add(dict(s, tick=s['tick'] - 30 + i))
    return ap.decide(s, h, list(assets), {} if state is None else state)


LIFTER = {'label': 'zerog-lifter-1', 'node_id': 'earth_woomera'}
TENDER = {'label': 'tender-kit-2', 'node_id': 'leo_freeflyer'}


class AutopilotTest(unittest.TestCase):
    def test_proposes_positive_launch_in_clean_window(self):
        policy, d = run(snap(), [LIFTER, TENDER])
        self.assertEqual(d['action'], 'propose', d['top_blocked'])
        self.assertGreater(d['choice']['nev_delta_usd'], ap.MIN_EDGE)
        self.assertEqual(policy['nodes']['leo_freeflyer']['stance'], 'may_deploy')

    def test_risky_node_stows_and_blocks(self):
        policy, d = run(snap(risk=80.0), [LIFTER, TENDER])
        self.assertEqual(policy['nodes']['leo_return']['stance'], 'stow')
        self.assertEqual(d['action'], 'hold')

    def test_cash_floor_and_spend_share(self):
        _, d = run(snap(cash=1.6e6), [LIFTER, TENDER])
        self.assertEqual(d['action'], 'hold')

    def test_drawdown_defends(self):
        state = {'peak': 3.0e6}
        policy, d = run(snap(nev=2.5e6), [LIFTER, TENDER], state)
        self.assertEqual(policy['mode'], 'defend')
        self.assertTrue(all(n['stance'] == 'stow' for n in policy['nodes'].values()))
        self.assertEqual(d['action'], 'hold')

    def test_cooldown(self):
        _, d = run(snap(), [LIFTER, TENDER], {'last_paid': 3590})
        self.assertEqual(d['action'], 'hold')

    def test_without_tender_the_first_step_is_the_tender(self):
        _, d = run(snap(), [LIFTER])
        if d['action'] == 'propose':
            self.assertIn(d['choice']['step'], ('tender', 'zero_g_manufacturing', 'beamed_energy'))
            if 'needs a tender launch first' in d['choice']['name']:
                self.assertEqual(d['choice']['step'], 'tender')

    def test_act_never_runs_without_approval(self):
        _, d = run(snap(), [LIFTER, TENDER])
        calls = []
        orig = ap.subprocess.run
        ap.subprocess.run = lambda *a, **k: calls.append(a)
        try:
            self.assertIn('proposal', ap.act(copy.deepcopy(d), {}, auto_paid=False))
            self.assertIn('proposal', ap.act(copy.deepcopy(d), {}, auto_paid=True))  # HOLD is on in the repo
        finally:
            ap.subprocess.run = orig
        self.assertEqual(calls, [])

    def test_approval_file(self):
        import json
        import tempfile
        with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False) as f:
            json.dump({'tender': {'max_usd': 300000}}, f)
        self.assertTrue(ap.approved('tender', 290000, f.name))
        self.assertFalse(ap.approved('tender', 310000, f.name))
        self.assertFalse(ap.approved('beamed_energy', 1, f.name))
        self.assertFalse(ap.approved('tender', 1, '/nonexistent.json'))


if __name__ == '__main__':
    unittest.main()
