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
PAIR = {'beam_pair': {'max_usd': 600_000, 'until_tick': 9000, 'site_id': 'edge-42686', 'kit': 'beam1'}}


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
        _, d = run(snap(), [LIFTER, TENDER], score_tick=3600 + 2000)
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
        # one-transmitter kit (bp-44947, ~$101k, ~1.43 MWh/tick): break-even ~$200 with a tender
        self.assertAlmostEqual(ap.beam_floor(25.0, 0.002), 200, delta=6)
        self.assertAlmostEqual(ap.beam_floor(40.0, 0.002), 220, delta=8)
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
        self.assertIn('running', sup.step(210.0, False))          # big move but < MIN_RESTART_S since start: keep it
        t[0] = ap.MIN_RESTART_S + 1
        self.assertIn('restart', sup.step(210.0, False))          # > FLOOR_STEP and spaced: new floor
        self.assertIn('beam=210', started[-1])
        t[0] = ap.MIN_RESTART_S + 2
        sup.step(210.0, True)                                     # permission change restarts with --allow-deploy
        self.assertIn('--allow-deploy', started[-1])
        sup.child.code = 1                                        # dies at once (another guard holds the lock)
        t[0] = ap.MIN_RESTART_S + 3
        self.assertIn('retry', sup.step(210.0, True))
        self.assertIn('backoff', sup.step(210.0, True))
        t[0] = ap.MIN_RESTART_S + 3 + ap.GUARD_BACKOFF_S + 1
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
        G = {'beamed_energy': {'max_usd': 5000, 'site_id': 'edge-42686', 'tag': 'lb9', 'kit': 'bp-44947'},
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
                      leo(snap(cash=1.4e6), state), leo(snap(tick=8000), state),
                      leo(snap(), {'fired': {'beamed_energy': {'tick': 1, 'result': 'running'}}})):
                self.assertIsNone(d['choice'], d['leo_rule'])
            d = leo(snap(), state)
            self.assertEqual(d['choice']['step'], 'beamed_energy')
            no_kit = dict(G, beamed_energy={k: v for k, v in G['beamed_energy'].items() if k != 'kit'})
            self.assertIsNone(leo(snap(), state, g=no_kit)['choice'])          # never the two-transmitter 'beam'
            with mock.patch.object(ap, 'STOP', __file__):                       # data/STOP blocks the paid step
                self.assertIn('proposal', ap.act(d, state, auto_paid=True))
            with mock.patch.object(spacerace, 'HOLD', True):
                self.assertIn('proposal', ap.act(d, state, auto_paid=True))
            self.assertEqual(ran, [])
            self.assertIn('ran', ap.act(d, state, auto_paid=True))
            self.assertEqual(ran[0][2:], ['launch', '--kit', 'beam1', '--lifter', 'zerog-lifter-1', '--tag', 'lb9', '--dest',
                                          'leo_return', '--no-refuel', '--site', 'beam_site_v1b', '--site-id', 'edge-42686'])
            self.assertIn('already fired', ap.act(d, json.loads(json.dumps(state)), auto_paid=True))   # after a restart
            self.assertIsNone(leo(snap(tick=3605), state)['choice'])            # the tender's own cooldown (10 ticks)
            d = leo(snap(tick=3611), state)
            self.assertEqual(d['choice']['step'], 'tender')
            self.assertIn('ran', ap.act(d, state, auto_paid=True))
            self.assertEqual(ran[1][1:], ['scripts/tender_mission.py', '--execute', '--ok', '--build-lifter'])
            self.assertIsNone(leo(snap(tick=3700), state)['choice'])
            self.assertEqual(len(ran), 2)
        policy, _ = run(snap(), [LIFTER])
        h = pw.History()
        h.add(snap())
        self.assertEqual(ap.guard_inputs(policy, h, [LIFTER], {'deploy': True}, False, False, leo_rule=True), (75.0, True))
        self.assertEqual(ap.guard_inputs(policy, h, [LIFTER], {'deploy': True, 'beam_floor': 90}, False, True, leo_rule=True),
                         (90.0, False))


    def test_negative_edge_blocks_unless_beam_pair_approved(self):
        # beam at 400 supply: every edge < 0. Hard gate for all, advisory only for the approved beam pair (Leo's tiebreak)
        _, d = run(snap(beam_supply=400.0), [LIFTER], grants={})
        self.assertEqual(d['action'], 'hold')
        self.assertTrue(all(any('NEV edge' in w for w in b['why']) for b in d['top_blocked'] if b['edge'] < 0))
        _, d = run(snap(beam_supply=400.0), [LIFTER], grants=PAIR)
        self.assertEqual(d['choice']['step'], 'beam_pair', d['top_blocked'])
        self.assertTrue(any('tiebreak' in w for w in d['choice']['advisory']))
        self.assertEqual(d['choice']['spend_usd'], d['choice']['cash_usd'] + ap.TENDER_LAUNCH)
        _, d = run(snap(beam_supply=400.0), [LIFTER], grants={'beam_pair': {'max_usd': 1}})  # approval too small
        self.assertEqual(d['action'], 'hold')

    def test_launch_window_is_50_percent_median(self):
        policy, _ = run(snap(risk=48.0), [LIFTER, TENDER])
        self.assertTrue(policy['nodes']['leo_freeflyer']['launch_window_open'])
        policy, _ = run(snap(risk=55.0), [LIFTER, TENDER])
        self.assertFalse(policy['nodes']['leo_freeflyer']['launch_window_open'])

    def test_human_mission_on_pad_blocks_paid(self):
        human = {'label': 'beam-kit-pr1', 'node_id': 'earth_woomera'}
        self.assertEqual(ap.pad_foreign([LIFTER, human]), ['beam-kit-pr1'])
        self.assertEqual(ap.pad_foreign([LIFTER, {'label': 'beam-kit-ap1', 'node_id': 'earth_woomera'}]), [])
        _, d = run(snap(), [LIFTER, TENDER, human])
        self.assertEqual(d['action'], 'hold')
        self.assertTrue(any('human-fired' in w for b in d['top_blocked'] for w in b['why']))

    def test_unknown_mission_blocks_until_cleared(self):
        _, d = run(snap(), [LIFTER, TENDER], {'mission_unknown': 'timeout: fly.py launch'})
        self.assertEqual(d['action'], 'hold')

    def test_leo_floor_overrides_break_even(self):
        policy, _ = run(snap(), [LIFTER, TENDER])
        h = pw.History()
        h.add(snap())
        self.assertEqual(ap.guard_inputs(policy, h, [LIFTER, TENDER], {'beam_floor': 150}, False, False)[0], 150.0)

    def _fake(self, rows):
        orig = pw.appraisals
        pw.appraisals = lambda *a: [dict(r) for r in rows]
        self.addCleanup(setattr, pw, 'appraisals', orig)

    def test_break_even_and_infrastructure_pass(self):
        pair = 'beamed_energy to leo_return (lifter paid) +tender (needs a tender launch first)'
        even = ap.LIFTER_BOOK + ap.TENDER_LAUNCH
        row = dict(name=pair, feasible=True, cash_usd=190_000, nev_delta_usd=even, deploy_rule_usd_per_tick=None)
        self._fake([row])
        _, d = run(snap(), [LIFTER], grants={})
        self.assertEqual((d['choice'] or {}).get('step'), 'beam_pair', d['top_blocked'])   # edge 0: break-even accepted
        self._fake([dict(row, nev_delta_usd=even - 50_000)])
        _, d = run(snap(), [LIFTER], grants={})
        self.assertEqual(d['action'], 'hold')
        self._fake([dict(row, nev_delta_usd=even - 50_000, infra_value_usd=60_000)])     # long-run payoff covers it
        _, d = run(snap(), [LIFTER], grants={})
        self.assertEqual((d['choice'] or {}).get('step'), 'beam_pair', d['top_blocked'])
        self._fake([dict(row, nev_delta_usd=even - 50_000, infra_value_usd=40_000)])
        _, d = run(snap(), [LIFTER], grants={})
        self.assertEqual(d['action'], 'hold')

    def test_ruin_limits_are_hard_even_for_approved_pair(self):
        _, d = run(snap(beam_supply=400.0, nev=1.9e6), [LIFTER], {'peak': 1.9e6}, grants=PAIR)   # W ~$389k > 20 % of $1.9M
        self.assertEqual(d['action'], 'hold')
        self.assertTrue(any('worst-case loss' in w for b in d['top_blocked'] for w in b['why']))
        s = snap(beam_supply=400.0)
        s['whoami']['physical_off_earth_assets_value'] = 0.35 * 2.5e6 - 100_000   # + ~$203k new book > 35 %
        _, d = run(s, [LIFTER], grants=PAIR)
        self.assertEqual(d['action'], 'hold')
        self.assertTrue(any('off-Earth book' in w for b in d['top_blocked'] for w in b['why']))
        for kw, st in (({'cash': 1.85e6}, {}), ({}, {'peak': 3.0e6}), ({}, {})):   # cash floor, drawdown, endgame
            _, d = run(snap(beam_supply=400.0, **kw), [LIFTER], st, grants=PAIR,
                       **({'score_tick': 3900} if not kw and not st else {}))
            self.assertEqual(d['action'], 'hold', (kw, st))

    def test_done_step_never_reruns(self):
        pair = 'beamed_energy to leo_return (lifter paid) +tender (needs a tender launch first)'
        self._fake([dict(name=pair, feasible=True, cash_usd=190_000, nev_delta_usd=ap.LIFTER_BOOK + ap.TENDER_LAUNCH,
                         deploy_rule_usd_per_tick=None)])
        _, d = run(snap(), [LIFTER], {'missions': {'beam_pair': 'done'}}, grants=PAIR)
        self.assertEqual(d['action'], 'hold')
        self.assertTrue(any('already done' in w for b in d['top_blocked'] for w in b['why']))

    def _act(self, d, state, results, stop_after=None):
        """Run act() with HOLD off, an approval, fake subprocess and temp state/STOP paths."""
        import spacerace
        import subprocess
        import tempfile
        calls = []

        def fake(cmd, **kw):
            calls.append((cmd, kw.get('timeout')))
            if stop_after is not None and len(calls) == stop_after:
                open(ap.STOP, 'w').close()
            r = results.pop(0) if results else 0
            if r == 'timeout':
                raise subprocess.TimeoutExpired(cmd, kw.get('timeout'))
            return subprocess.CompletedProcess(cmd, r, '', 'boom')
        tmp = tempfile.mkdtemp()
        old = (spacerace.HOLD, ap.subprocess.run, ap.OUT, ap.STOP)
        spacerace.HOLD, ap.subprocess.run, ap.OUT, ap.STOP = False, fake, tmp, os.path.join(tmp, 'STOP')
        try:
            return ap.act(copy.deepcopy(d), state, True, PAIR), calls
        finally:
            spacerace.HOLD, ap.subprocess.run, ap.OUT, ap.STOP = old

    def test_beam_pair_mission_runs_in_leo_order_with_preflight_first(self):
        _, d = run(snap(beam_supply=400.0), [LIFTER], grants=PAIR)
        state = {'peak': 2.5e6}
        res, calls = self._act(d, state, [])
        self.assertTrue(res.startswith('ran'), res)
        cmds = [c for c, _ in calls]
        self.assertIn('preflight.py', cmds[0][1])
        self.assertEqual(cmds[0][cmds[0].index('--kit') + 1], 'beam1')
        self.assertEqual([c[2] for c in cmds[1:3]], ['build', 'launch'])
        for c in cmds[1:3]:
            self.assertIn('zerog-lifter-1', c)
            self.assertEqual(c[c.index('--site-id') + 1], 'edge-42686')
            self.assertEqual(c[c.index('--site') + 1], 'beam_site_v1b')
        self.assertIn('preflight.py', cmds[3][1])
        self.assertEqual(cmds[4][1], 'scripts/tender_mission.py')
        self.assertTrue({'--execute', '--ok', '--build-lifter'} <= set(cmds[4]))
        self.assertTrue(all(t == 1800 for _, t in calls))
        self.assertEqual(state['missions'], {'beam_pair': 'done', 'beamed_energy': 'done', 'tender': 'done'})
        self.assertEqual(state['peak'], 2.5e6 - d['choice']['spend_usd'])                      # G1
        self.assertIn(['--kit', 'beam-kit-ap1:leo_return:edge-42686:1.0:beam-ap1'], state['guard_kits'])
        self.assertIn(['--tender-parts-t', '1.6'], state['guard_kits'])
        self.assertIn('proposal', self._act(d, state, [])[0])                                   # done: never again
        self.assertEqual(self._act(d, state, [])[1], [])

    def test_preflight_fail_stops_before_paid_build(self):
        _, d = run(snap(beam_supply=400.0), [LIFTER], grants=PAIR)
        for r in (1, 'timeout'):
            state = {'peak': 2.5e6}
            res, calls = self._act(d, state, [r])
            self.assertEqual(len(calls), 1, res)                                               # only the preflight ran
            self.assertNotIn('mission_unknown', state)
            self.assertNotIn('missions', state)
            self.assertEqual(state['peak'], 2.5e6)                                               # nothing bought
        state = {}
        res, calls = self._act(d, state, [0, 1])                                                 # build fails: unknown
        self.assertEqual(len(calls), 2)
        self.assertIn('fly.py build', state['mission_unknown'])
        state = {}
        res, calls = self._act(d, state, [], stop_after=2)                                       # STOP mid-mission
        self.assertEqual(len(calls), 2)
        self.assertIn('data/STOP', state['mission_unknown'])

    def test_guard_gets_new_kits_once(self):
        started = []

        class Child:
            def __init__(self, cmd, cwd=None):
                self.code = None
                started.append(cmd)

            def poll(self):
                return self.code

            def terminate(self):
                self.code = -15

            def wait(self, timeout=None):
                return self.code
        sup = ap.GuardSupervisor(['--kit', 'k'], popen=Child, clock=lambda: 100.0)
        sup.step(185.0, False)
        kits = ap.guard_kits('beam_pair', 'leo_return', 'edge-42686')
        self.assertTrue(sup.add(kits))
        self.assertIsNone(sup.child)                                                             # stopped once
        self.assertIn('start', sup.step(185.0, False))
        self.assertIn('beam-kit-ap1:leo_return:edge-42686:1.0:beam-ap1', started[-1])
        self.assertIn('--tender-parts-t', started[-1])
        self.assertFalse(sup.add(kits))                                                          # no second restart
        self.assertIn('running', sup.step(185.0, False))
        self.assertEqual(len(started), 2)

    def test_proposals_listed_never_executed(self):
        import types
        mod = types.ModuleType('opportunities')
        mod.opportunities = lambda s, book, rfps: [{'kind': 'zero_g', 'title': 'ice for sale', 'why': 'x', 'action': 'run'}]
        old = sys.modules.get('opportunities')
        sys.modules['opportunities'] = mod
        try:
            _, d = run(snap(beam_supply=400.0), [LIFTER], grants={})
            self.assertEqual(d['proposals'], [{'kind': 'zero_g', 'title': 'ice for sale', 'why': 'x', 'action': 'propose'}])
            self.assertEqual(d['action'], 'hold')
            self.assertEqual(self._act(d, {}, [])[1], [])
            mod.opportunities = lambda *a: 1 / 0
            self.assertEqual(ap.proposals(snap(), {})[0]['kind'], 'error')
        finally:
            if old is None:
                sys.modules.pop('opportunities', None)
            else:
                sys.modules['opportunities'] = old

    def test_pad_foreign_ignores_every_ap_tag(self):
        ours = [{'label': l, 'node_id': 'earth_woomera'} for l in ('beam-kit-ap2', 'lifter-ap12', 'kit-ap3-x')]
        self.assertEqual(ap.pad_foreign([LIFTER] + ours), [])
        self.assertEqual(ap.pad_foreign([{'label': 'beam-kit-lap1', 'node_id': 'earth_woomera'}]), ['beam-kit-lap1'])

    def test_beam_pair_without_beam1_kit_never_runs(self):
        g = {'beam_pair': dict(PAIR['beam_pair'], kit='beam')}
        _, d = run(snap(beam_supply=400.0), [LIFTER], grants=g)
        import spacerace
        old = (spacerace.HOLD, ap.subprocess.run, ap.STOP)
        calls = []
        spacerace.HOLD, ap.subprocess.run, ap.STOP = False, lambda *a, **k: calls.append(a), '/nonexistent/STOP'
        try:
            self.assertIn('beam1', ap.act(copy.deepcopy(d), {}, True, g))
        finally:
            spacerace.HOLD, ap.subprocess.run, ap.STOP = old
        self.assertEqual(calls, [])

    def test_opportunities_go_to_executor_with_gated_ctx(self):
        import types
        from unittest import mock
        seen = []

        def fake_execute(opp, ctx):
            seen.append((opp, ctx))
            return {'status': 'refused', 'reasons': ['x'], 'sent': []}
        policy, d = run(snap(), [LIFTER, TENDER])
        d = dict(d, result='proposal only', proposals=[{'kind': 'rfp', 'title': 't'}, {'kind': 'fleet', 'title': 'f'}])
        posted = []
        client = types.SimpleNamespace(post_actions=lambda b: posted.append(b) or (200, {'ok': True}))
        human = {'label': 'beam-kit-pr1', 'node_id': 'earth_woomera'}
        with mock.patch('executor.execute', fake_execute):
            out = ap.run_opportunities(d, policy, snap(), [LIFTER, human], {}, client, {'opportunities': {}})
            self.assertEqual([o['status'] for o in out], ['refused', 'refused'])   # fleet never reaches the executor
            self.assertEqual(len(seen), 1)
            ctx = seen[0][1]
            self.assertEqual((ctx['tick'], ctx['cash'], ctx['pad_foreign']), (3600, 2.0e6, ['beam-kit-pr1']))
            self.assertTrue(ctx['window_open']('leo_return'))
            self.assertEqual(ctx['grants'], {'opportunities': {}})
            body = {'actions': [{'kind': 'submit_rfp_bid', 'rfp_id': 'r', 'ask_payout': 1}]}
            with mock.patch('spacerace.HOLD', True):
                self.assertEqual(ctx['post_actions'](body)[0], 0)                 # HOLD: never posts
            with mock.patch('spacerace.HOLD', False), mock.patch.object(ap, 'STOP', '/nonexistent/STOP'):
                self.assertEqual(ctx['post_actions']({'actions': [{'kind': 'build_assembly'}]})[0], 0)   # not whitelisted
                self.assertEqual(ctx['post_actions'](body), (200, {'ok': True}))
            self.assertEqual(posted, [body])
            st = {'fired': {'beamed_energy': {'result': 'running'}}}
            self.assertEqual(ap.run_opportunities(d, policy, snap(), [], st, client, {}, leo_rule=True)[0]['status'], 'skipped')
            self.assertEqual(ap.run_opportunities(dict(d, result='ran x'), policy, snap(), [], {}, client, {})[0]['status'],
                             'skipped')

    def test_learned_keeps_priors_while_est(self):
        thin = ap.learned([dict(snap(), tick=t) for t in range(3600, 3610)])
        self.assertEqual(thin['kill_rate'], {})                                   # 'est.': hit_rate keeps P_KILL
        long = ap.learned([dict(snap(), tick=t) for t in range(3000, 3600, 2)])
        self.assertIn('leo_return', long['kill_rate'])
        h = pw.History(learned=long)
        self.assertEqual(h.hit_rate('leo_return'), long['kill_rate']['leo_return']['mean'])


if __name__ == '__main__':
    unittest.main()
