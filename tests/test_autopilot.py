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


FLY_FF = {'flight_nodes': ['leo_freeflyer']}  # as if the freeflyer ascent twin had passed


def run(s, assets=(), state=None, grants=FLY_FF, **kw):
    h = pw.History()
    for i in range(30):  # a clean history so the window is learned open
        h.add(dict(s, tick=s['tick'] - 30 + i))
    h.add(s)
    return ap.decide(s, h, list(assets), {} if state is None else state, grants=grants, **kw)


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
        self.assertTrue(ap.approved('tender', 290000, path=f.name))
        self.assertFalse(ap.approved('tender', 310000, path=f.name))
        self.assertFalse(ap.approved('beamed_energy', 1, path=f.name))
        self.assertFalse(ap.approved('tender', 1, path='/nonexistent.json'))


    def test_expired_approval(self):
        import json
        import tempfile
        with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False) as f:
            json.dump({'tender': {'max_usd': 300000, 'until_tick': 4000}}, f)
        self.assertTrue(ap.approved('tender', 1, 3999, path=f.name))
        self.assertFalse(ap.approved('tender', 1, 4001, path=f.name))

    def test_unverified_flight_path_blocks(self):
        _, d = run(snap(), [LIFTER, TENDER], grants={})
        self.assertNotEqual((d.get('choice') or {}).get('name', ''), 'beamed_energy to leo_freeflyer (lifter paid) +tender')
        self.assertTrue(any('no verified flight path to leo_freeflyer' in w for b in d['top_blocked'] for w in b['why']))

    def test_stop_file_and_endgame_stow_everything(self):
        for kw, mode in (({'stopped': True}, 'stopped'), ({'score_tick': 3600 + 400}, 'endgame')):
            policy, d = run(snap(), [LIFTER, TENDER], **kw)
            self.assertEqual(policy['mode'], mode)
            self.assertEqual(d['action'], 'hold')
            self.assertTrue(all(n['stance'] == 'stow' for n in policy['nodes'].values()))

    def test_too_late_to_pay_back(self):
        _, d = run(snap(tick=8300), [LIFTER, TENDER])  # past the 16:45 PT launch cutoff
        self.assertEqual(d['action'], 'hold')

    def test_median_and_debris_jump_close_the_window(self):
        s = snap()
        h = pw.History()
        for i in range(30):  # 6 of the last 10 reads above 45 %: the median is outside the window
            h.add(dict(s, tick=3570 + i, nodes={k: dict(CLEAN, collision_risk_pct=90.0 if i % 10 < 6 else 10.0) for k in s['nodes']}))
        policy, _ = ap.decide(s, h, [LIFTER, TENDER], {}, grants=FLY_FF)
        self.assertEqual(policy['nodes']['leo_freeflyer']['stance'], 'stow')
        h2 = pw.History()
        for i in range(30):
            d = 0.0 if i < 25 else 3.5  # a 3.5 t debris jump inside the quiet period
            h2.add(dict(s, tick=3570 + i, nodes={k: dict(CLEAN, orbital_debris_t=d) for k in s['nodes']}))
        h2.add(s)
        policy, _ = ap.decide(s, h2, [LIFTER, TENDER], {}, grants=FLY_FF)
        self.assertEqual(policy['nodes']['leo_freeflyer']['stance'], 'stow')

    def test_lifter_book_and_tender_launch_are_charged(self):
        _, d = run(snap(), [LIFTER])
        for b in d['top_blocked']:
            extra = (ap.LIFTER_BOOK if '(lifter paid)' in b['name'] else 0) + \
                    (ap.TENDER_LAUNCH if 'needs a tender launch first' in b['name'] else 0)
            self.assertEqual(b['edge'], b['nev'] - extra)

    def test_inputs_watch(self):
        book = {'orders': [{'commodity': 'refined_rare', 'side': 'buy'}, {'commodity': 'metals', 'side': 'sell'}]}
        self.assertEqual(ap.inputs_for_sale(book), [])
        book['orders'].append({'commodity': 'water_ice', 'side': 'sell'})
        self.assertEqual(ap.inputs_for_sale(book), ['water_ice'])

    def test_state_survives_restart(self):
        import tempfile
        old = ap.OUT
        ap.OUT = tempfile.mkdtemp()
        try:
            ap.save_state({'peak': 2.6e6, 'last_paid': 3590})
            self.assertEqual(ap.load_state(), {'peak': 2.6e6, 'last_paid': 3590})
        finally:
            ap.OUT = old


    def test_beam_floor_matches_break_even(self):
        self.assertAlmostEqual(ap.beam_floor(25.0, 0.002), 185, delta=6)
        self.assertAlmostEqual(ap.beam_floor(40.0, 0.002), 200, delta=8)
        self.assertGreater(ap.beam_floor(25.0, 0.002, tender=False), 500)
        self.assertGreater(ap.beam_floor(None, 0.002), ap.beam_floor(100.0, 0.002) - 1)  # unknown risk = worst case

    def test_guard_supervisor_restarts_and_backs_off(self):
        t = [0.0]

        class Child:
            def __init__(self, cmd, cwd=None):
                self.cmd, self.code = cmd, None
                started.append(cmd)

            def poll(self):
                return self.code

            def terminate(self):
                self.code = -15

            def wait(self, timeout=None):
                return self.code
        started = []
        sup = ap.GuardSupervisor(['--kit', 'k'], popen=Child, clock=lambda: t[0])
        self.assertIn('start', sup.step(185.0, False))
        self.assertIn('beam=185', started[-1])
        self.assertNotIn('--allow-deploy', started[-1])
        t[0] = 30.0
        self.assertIn('running', sup.step(190.0, False))          # small move: keep the guard
        self.assertIn('restart', sup.step(210.0, False))          # > FLOOR_STEP: new floor
        self.assertIn('beam=210', started[-1])
        t[0] = 60.0
        sup.step(210.0, True)                                     # permission change restarts with --allow-deploy
        self.assertIn('--allow-deploy', started[-1])
        sup.child.code = 1                                        # dies at once (another guard holds the lock)
        t[0] = 61.0
        self.assertIn('retry', sup.step(210.0, True))
        self.assertIn('backoff', sup.step(210.0, True))
        t[0] = 61.0 + ap.GUARD_BACKOFF_S + 1
        self.assertIn('start', sup.step(210.0, True))

    def test_guard_deploy_only_when_everything_allows(self):
        policy, _ = run(snap(), [LIFTER, TENDER])
        h = pw.History()
        h.add(snap())
        for g, hold, stopped, want in (({'deploy': True}, False, False, True), ({'deploy': True}, True, False, False),
                                       ({'deploy': True}, False, True, False), ({}, False, False, False)):
            self.assertEqual(ap.guard_inputs(policy, h, [LIFTER, TENDER], g, hold, stopped)[1], want)

    def test_leo_rule_flies_the_pair_once_in_order_and_only_under_approval(self):
        import json
        import types
        from unittest import mock
        import spacerace
        G = {'beamed_energy': {'max_usd': 5000, 'site_id': 'edge-42686', 'tag': 'lb9'},
             'tender': {'max_usd': 300000, 'cooldown_ticks': 10}, 'deploy': True}
        state, ran = {}, []

        def fake_run(cmd, **k):
            ran.append(cmd)
            return types.SimpleNamespace(returncode=0, stderr='', stdout='')

        def leo(s, st, g=G, **kw):
            return run(s, [LIFTER], st, grants=g, leo_rule=True, **kw)[1]

        with mock.patch.object(ap, 'grants', lambda path=None: G), mock.patch.object(ap, 'save_state', lambda s: None), \
                mock.patch.object(ap.subprocess, 'run', fake_run), mock.patch.object(spacerace, 'HOLD', False), \
                mock.patch.object(ap, 'STOP', '/nonexistent/STOP'):
            for d in (leo(snap(), state, g={}), leo(snap(), state, stopped=True), leo(snap(risk=60.0), state),
                      leo(snap(cash=1.4e6), state), leo(snap(tick=8300), state),
                      leo(snap(), {'fired': {'beamed_energy': {'tick': 1, 'result': 'running'}}})):
                self.assertIsNone(d['choice'], d['leo_rule'])
            d = leo(snap(), state)
            self.assertEqual(d['choice']['step'], 'beamed_energy')
            with mock.patch.object(ap, 'STOP', __file__):                       # data/STOP blocks the paid step
                self.assertIn('proposal', ap.act(d, state, auto_paid=True))
            with mock.patch.object(spacerace, 'HOLD', True):
                self.assertIn('proposal', ap.act(d, state, auto_paid=True))
            self.assertEqual(ran, [])
            self.assertIn('ran', ap.act(d, state, auto_paid=True))
            self.assertEqual(ran[0][2:], ['launch', '--kit', 'beam', '--lifter', 'zerog-lifter-1', '--tag', 'lb9', '--dest',
                                          'leo_return', '--no-refuel', '--site', 'beam_site_v1b', '--site-id', 'edge-42686'])
            self.assertIn('already fired', ap.act(d, json.loads(json.dumps(state)), auto_paid=True))   # after a restart
            self.assertIsNone(leo(snap(tick=3605), state)['choice'])            # the tender's own cooldown (10 ticks)
            d = leo(snap(tick=3611), state)
            self.assertEqual(d['choice']['step'], 'tender')
            self.assertIn('ran', ap.act(d, state, auto_paid=True))
            self.assertEqual(ran[1][1:], ['scripts/tender_mission.py', '--execute', '--ok', '--build-lifter'])
            self.assertIsNone(leo(snap(tick=3700), state)['choice'])
            self.assertEqual(len(ran), 2)
            # "build": true in the approval builds once; a launch its preflight refused is retried without a rebuild
            G['beamed_energy'].update(build=True, kit='beam1', spend_usd=101000, cooldown_ticks=1, max_usd=110000)
            state, fail = {}, [True]
            del ran[:]

            def flaky(cmd, **k):
                ran.append(cmd[2])
                bad = cmd[2] == 'launch' and bool(fail) and fail.pop()
                return types.SimpleNamespace(returncode=1 if bad else 0, stderr='preflight FAILED' if bad else '', stdout='')

            with mock.patch.object(ap.subprocess, 'run', flaky):
                d = leo(snap(), state)
                self.assertEqual((d['choice']['spend_usd'], d['choice']['mission'][0][2:5]), (101000.0, ['build', '--kit', 'beam1']))
                self.assertIn('stopped', ap.act(d, state, auto_paid=True))
                self.assertIn('ran', ap.act(leo(snap(tick=3610), state), state, auto_paid=True))
            self.assertEqual(ran, ['build', 'launch', 'launch'])
        policy, _ = run(snap(), [LIFTER])
        h = pw.History()
        h.add(snap())
        self.assertEqual(ap.guard_inputs(policy, h, [LIFTER], {'deploy': True}, False, False, leo_rule=True), (75.0, True))
        self.assertEqual(ap.guard_inputs(policy, h, [LIFTER], {'deploy': True, 'beam_floor': 90}, False, True, leo_rule=True),
                         (90.0, False))


if __name__ == '__main__':
    unittest.main()
