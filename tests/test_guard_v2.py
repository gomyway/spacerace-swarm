"""scripts/guard_v2.py, offline: every stow trigger, unknown health, retries, rollback, the deploy gate, the allowlists."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'scripts'))
import guard_v2 as g  # noqa: E402

NODE = 'leo_return'


def asm(i='asm-1', label='beam-1', health=0.95, node=NODE, **kw):
    a = {'assembly_id': i, 'label': label, 'node_id': node, 'in_transit': False, 'link_tier': 'high_gain_pass', **kw}
    if health is not None:
        a['health'] = health
    return a


LIFTER = asm('asm-L1', label='lifter-t1', health=1.0)   # the lifter that carried the kits up (D7)


def obs(tick, assemblies=None, risk=30.0, debris=1.0, impacts=(), beam=360.0, compute=250.0, receipts=(), epoch=7,
        pulse=True):
    return {'tick': tick, 'epoch': epoch, 'pulse_tick': tick if pulse else None,
            'assemblies': ([asm(), LIFTER] if assemblies is None else assemblies) if pulse else None,
            'receipts': list(receipts), 'nodes': {NODE: {'risk': risk, 'debris': debris}}, 'impacts': list(impacts),
            'prices': {'beam': beam, 'compute': compute}}


def play(guard, seq):
    """Step through the obs list; return (all batches, all decisions)."""
    batches, decisions = [], []
    for o in seq:
        b, d = guard.step(o)
        batches += b
        decisions += d
    return batches, decisions


def stows(decisions):
    return [(d['tick'], d['rule']) for d in decisions if d['action'] == 'stow']


def kinds(batches):
    return [[a['kind'] for a in actions] for _, actions in batches]


QUIET = [obs(t) for t in range(100, 112)]


class StowRules(unittest.TestCase):
    def one(self, seq, guard=None):
        guard = guard or g.Guard()
        batches, decisions = play(guard, QUIET + seq)
        return batches, decisions, stows(decisions)

    def test_normal_flicker_never_stows(self):
        risks = [23, 45, 31, 44, 27, 38, 45, 24, 40, 33]
        seq = [obs(112 + k, risk=risks[k % 10], debris=[0.0, 0.4, 0.8, 1.2, 1.6, 2.0, 2.4, 2.8, 3.0, 2.6][k % 10])
               for k in range(60)]
        batches, _, fired = self.one(seq)
        self.assertEqual((fired, batches), ([], []))

    def test_each_rule_fires_alone(self):
        fall = [0.95 - 0.012 * k for k in range(1, 4)]          # -0.036 over 5 ticks = -0.0072 per tick
        cases = {
            'R1': [obs(112, debris=1.6)],
            'R2': [obs(112, impacts=[{'id': 'imp-9', 'node_id': NODE, 'kind': 'shatter'}])],
            'R3': [obs(112 + k, debris=1.0 + 0.4 * (k + 1)) for k in range(8)],   # creeps to 4.2 t, no jump
            'R4': [obs(112 + k, risk=60.0) for k in range(6)],
            'R5': [obs(112, [asm(health=0.795)])],
            'R7': [obs(112 + k, [asm(health=h)]) for k, h in enumerate(fall)],
            'R8': [obs(112 + k, [asm(health=None, health_bucket='nominal')]) for k in range(3)],
            'R9': [obs(112 + k, beam=240.0) for k in range(10)],
        }
        for rule, seq in cases.items():
            with self.subTest(rule=rule):
                batches, _, fired = self.one(seq)
                self.assertEqual(fired, [(seq[-1]['tick'], rule)])
                self.assertEqual(kinds(batches), [['repack_assembly']])      # sent the same tick, nothing else

    def test_r2_ignores_impacts_elsewhere_and_ones_already_there(self):
        old = [{'id': 'imp-1', 'node_id': NODE}]
        guard = g.Guard()
        _, decisions = play(guard, [obs(t, impacts=old) for t in range(100, 105)]
                            + [obs(105, impacts=old + [{'id': 'imp-2', 'node_id': 'sso_polar'}])])
        self.assertEqual(stows(decisions), [])

    def test_r6_with_a_tender_repairs_first_and_stows_lower(self):
        tender = asm('asm-t', 'tender-1', 1.0)
        guard = g.Guard(tender_parts_t=1.0)
        seq = [obs(100 + k, [asm(health=0.78), tender]) for k in range(4)]
        seq += [obs(104 + k, [asm(health=0.776 - 0.004 * k), tender]) for k in range(8)]
        batches, decisions = play(guard, seq)
        beam = [(d['tick'], d['rule']) for d in decisions if d['action'] == 'stow' and d['asset'] == 'asm-1']
        self.assertEqual(beam, [(111, 'R6')])                                 # 0.748 < 0.75; 0.78 alone would be R5
        self.assertIn(['repair_assembly'], kinds(batches))
        self.assertEqual(stows(play(g.Guard(), [obs(100, [asm(health=0.78)])])[1]), [(100, 'R5')])

    def test_r8_stale_pulse_and_bad_bucket(self):
        _, _, fired = self.one([obs(112 + k, pulse=False) for k in range(5)])
        self.assertEqual(fired, [(116, 'R8')])
        _, _, fired = self.one([obs(112, [asm(health=None, health_bucket='degraded')])])
        self.assertEqual(fired, [(112, 'R8')])

    def test_missing_health_is_unknown_not_zero(self):
        beacon = [asm(health=None, health_bucket='nominal')]
        batches, decisions, fired = self.one([obs(112, beacon), obs(113, beacon), obs(114)])
        self.assertEqual((fired, batches), ([], []))
        self.assertEqual([d for d in decisions if d['action'] in ('scrap', 'ALERT')], [])

    def test_lifters_earth_and_transit_are_left_alone(self):
        fleet = [asm('asm-l', 'lifter-9', 0.3), asm('asm-e', 'beam-pad', 0.3, node='earth_woomera'),
                 asm('asm-x', 'beam-fly', 0.3, in_transit=True)]
        batches, _ = play(g.Guard(), [obs(t, fleet, risk=90.0, debris=30.0) for t in range(100, 112)])
        self.assertEqual(batches, [])


class Execution(unittest.TestCase):
    def test_stow_is_retried_with_a_fresh_key_until_the_receipt_is_ok(self):
        guard = g.Guard()
        hurt = [asm(health=0.70)]
        fail = {'tick': 104, 'ok': False, 'summary': 'repack refused for asm-1: busy'}
        done = {'tick': 106, 'ok': True, 'summary': 'Repacked beam-1 (asm-1) into kit', 'created_id': 'kit-777'}
        batches, decisions = play(guard, [obs(100, hurt), obs(101, hurt), obs(102, hurt), obs(103, hurt),
                                          obs(104, hurt, receipts=[fail]), obs(105, hurt),
                                          obs(106, hurt, receipts=[done]), obs(107, []), obs(108, [])])
        keys = [k for k, actions in batches if actions[0]['kind'] == 'repack_assembly']
        self.assertEqual(len(keys), 3)                         # ticks 100, 102 (no receipt), 104 (refused); OK at 106
        self.assertEqual(len(set(keys)), 3)
        self.assertEqual(guard.kits['kit-777']['health'], 0.70)
        self.assertIsNone(guard.kits['kit-777']['site'])       # no --kit record for beam-1: no program name is guessed

    def test_rollback_sends_the_stow_again(self):
        for rolled in (obs(95, [asm(health=0.70)]), obs(103, [asm(health=0.70)], epoch=8)):
            guard = g.Guard()
            done = {'tick': 101, 'ok': True, 'summary': 'Repacked asm-1', 'created_id': 'kit-1'}
            first, _ = play(guard, [obs(100, [asm(health=0.70)]), obs(101, [], receipts=[done]), obs(102, [])])
            again, decisions = play(guard, [rolled])
            self.assertEqual(kinds(first), [['repack_assembly']])
            self.assertEqual(kinds(again), [['repack_assembly']])
            self.assertNotEqual(first[0][0], again[0][0])
            self.assertIn('R10', [d['rule'] for d in decisions])

    def test_wreck_is_scrapped_on_its_second_low_read_and_only_a_wreck(self):
        guard = g.Guard()
        fleet = [asm('asm-w', 'compute-sat-1', 0.04), asm('asm-l', 'lifter-2', 0.05),
                 asm('asm-e', 'beam-pad', 0.01, node='earth_woomera'), asm()]
        once, _ = play(guard, [obs(100, fleet)])               # scrap cannot be undone: one read at 0 is not enough
        self.assertNotIn('scrap_assembly', [a['kind'] for _, acts in once for a in acts])
        batches, decisions = play(guard, [obs(101, fleet)])
        batches = [b for b in batches if b[1][0]['kind'] == 'scrap_assembly']
        scrapped = sorted(a['assembly_id'] for _, acts in batches for a in acts)
        self.assertEqual(scrapped, ['asm-l', 'asm-w'])
        self.assertEqual(guard.wrecks, {'asm-w', 'asm-l'})
        sent = []
        io = g.Io(lambda m, p, params=None, json=None: (sent.append(json), (200, {}))[1])
        for key, acts in batches:
            io.send(key, acts, wrecks=guard.wrecks)
        self.assertEqual(len(sent), 2)
        with self.assertRaises(PermissionError):
            io.send('k', [{'kind': 'scrap_assembly', 'assembly_id': 'asm-1'}], wrecks=guard.wrecks)

    def test_a_stowed_asset_that_shows_up_exposed_again_is_stowed_again(self):
        # the stow was "confirmed" only because one pulse lacked the asset; it is back, and debris is rising
        guard = g.Guard()
        first, _ = play(guard, [obs(100, [asm(health=0.70)]), obs(101, [])])
        again, _ = play(guard, [obs(t, debris=6.0) for t in range(102, 106)])
        self.assertEqual(kinds(first), [['repack_assembly']])
        self.assertIn(['repack_assembly'], kinds(again))

    def test_a_read_without_an_epoch_does_not_hide_the_next_rollback(self):
        guard = g.Guard()
        done = {'tick': 101, 'ok': True, 'summary': 'Repacked asm-1', 'created_id': 'kit-1'}
        play(guard, [obs(100, [asm(health=0.70)]), obs(101, [], receipts=[done]), obs(102, [], epoch=None)])
        again, decisions = play(guard, [obs(103, [asm(health=0.70)], epoch=8)])   # epoch 7 -> (none) -> 8
        self.assertEqual(kinds(again), [['repack_assembly']])
        self.assertIn('rollback', [d['action'] for d in decisions])


KIT = {'kit_id': 'kit-38028', 'node': NODE, 'site': 'edge-123', 'health': 0.85, 'label': 'compute-lt2'}
CALM = dict(risk=30.0, debris=1.0)


class Deploy(unittest.TestCase):
    def run_quiet(self, guard, ticks=31, fleet=None):
        return play(guard, [obs(100 + k, fleet if fleet is not None else [asm(), LIFTER], **CALM) for k in range(ticks)])

    def blocked(self, decisions):
        return [r.split(' ')[0] for d in decisions if d['action'] == 'deploy_blocked' for r in d['inputs']['reasons']]

    def test_deploy_is_off_without_the_flag_and_under_hold(self):
        batches, decisions = self.run_quiet(g.Guard(kits=[KIT], hold=False))
        self.assertEqual(batches, [])
        self.assertIn('--allow-deploy', self.blocked(decisions))
        batches, decisions = self.run_quiet(g.Guard(kits=[KIT], allow_deploy=True, hold=True))
        self.assertEqual(batches, [])
        self.assertIn('team', self.blocked(decisions))

    def test_deploy_waits_for_quiet_dwell_and_kit_health(self):
        early, decisions = self.run_quiet(g.Guard(kits=[KIT], allow_deploy=True, hold=False), ticks=30)
        self.assertEqual(early, [])
        self.assertTrue({'D1', 'D3'} <= set(self.blocked(decisions)))
        weak, decisions = self.run_quiet(g.Guard(kits=[dict(KIT, health=0.79)], allow_deploy=True, hold=False))
        self.assertEqual(weak, [])
        self.assertIn('D4', self.blocked(decisions))
        dark, decisions = self.run_quiet(g.Guard(kits=[KIT], allow_deploy=True, hold=False), fleet=[])
        self.assertEqual(dark, [])
        self.assertIn('D5', self.blocked(decisions))
        noisy, _ = play(g.Guard(kits=[KIT], allow_deploy=True, hold=False),
                        [obs(100 + k, risk=42.0, debris=1.0) for k in range(40)])   # median 42 > 40 (D2), under R4
        self.assertEqual(noisy, [])

    def test_deploy_goes_alone_then_the_bind_follows_by_asm_id_and_edge_id(self):
        guard = g.Guard(kits=[KIT], allow_deploy=True, hold=False)
        batches, _ = self.run_quiet(guard)
        self.assertEqual(batches[0][1], [{'kind': 'deploy_kit', 'kit_id': 'kit-38028', 'label': 'compute-lt2'}])
        more, _ = play(guard, [obs(131), obs(132)])
        self.assertEqual(more, [])                             # no asm-* id yet: nothing by label, no second deploy
        landed = {'tick': 133, 'ok': True, 'created_id': 'asm-9',
                  'summary': "deployed kit kit-38028 as 'compute-lt2' (asm-9) at leo_return"}
        bind, _ = play(guard, [obs(133, receipts=[landed])])
        self.assertEqual(bind[0][1], [{'kind': 'bind_site_autonomy', 'assembly_id': 'asm-9', 'program_id': 'edge-123'}])
        # the server binds by edge-* id, never by name: a name is refused live, and in a dry run nothing is bound
        with self.assertRaises(SystemExit):
            g.main(['--operator', 'x', '--allow-deploy', '--kit', 'kit-1:leo_return:compute_site_v2:0.9'])
        named = g.Guard(kits=[dict(KIT, site='compute_site_v2')], allow_deploy=True, hold=False)
        batches, decisions = self.run_quiet(named)
        new = asm('asm-9', 'compute-lt2', 0.9)
        batches += play(named, [obs(131, [asm(), new]), obs(132, [asm(), new])])[0]
        self.assertEqual(kinds(batches), [['deploy_kit']])
        self.assertIn('bind_skipped', [d['action'] for d in decisions])

    def test_deploy_receipt_and_an_impact_in_the_same_tick_still_stow(self):
        guard = g.Guard(kits=[KIT], allow_deploy=True, hold=False)
        other = [asm('asm-7', 'beam-7')]
        self.run_quiet(guard, fleet=other)
        landed = {'tick': 131, 'ok': True, 'summary': "deployed kit kit-38028 as 'compute-lt2' (asm-9) at leo_return"}
        hit = [{'id': 'imp-9', 'node_id': NODE, 'tick': 131}]
        batches, _ = play(guard, [obs(131, other, receipts=[landed], impacts=hit)])
        self.assertEqual(batches[0][1], [{'kind': 'repack_assembly', 'assembly_id': 'asm-7'}])

    def test_queued_deploy_is_cancelled_when_a_trigger_fires(self):
        guard = g.Guard(kits=[KIT], allow_deploy=True, hold=False)
        self.run_quiet(guard)
        queued = {'tick': 131, 'ok': True, 'summary': 'deploy of compute-lt2 queued', 'command_id': 'cmd-0041',
                  'target_node': NODE, 'queued_for_pass_tick': 134, 'execute_tick': 135}
        calm, _ = play(guard, [obs(131, receipts=[queued]), obs(132)])
        self.assertEqual(calm, [])
        batches, decisions = play(guard, [obs(133, debris=1.7)])                # R1 before the uplink pass
        cancel = [acts for _, acts in batches if acts[0]['kind'] == 'cancel_queued_command']
        self.assertEqual(cancel, [[{'kind': 'cancel_queued_command', 'command_id': 'cmd-0041'}]])
        self.assertEqual([d['rule'] for d in decisions if d['action'] == 'cancel'], ['R1'])
        later = [a['kind'] for _, acts in play(guard, [obs(134), obs(135), obs(136)])[0] for a in acts]
        self.assertNotIn('deploy_kit', later)                                   # the kit stays stowed (dwell restarts)

    def test_tender_cycle_deploy_repair_repack(self):
        tender_kit = {'kit_id': 'kit-38659', 'node': NODE, 'site': 'edge-41631', 'health': 1.0, 'label': 'tender-kit-2'}
        guard = g.Guard(kits=[tender_kit], allow_deploy=True, hold=False, tender_parts_t=1.6)
        batches, _ = play(guard, [obs(100), obs(101, [asm(health=0.85), LIFTER])])
        self.assertEqual(kinds(batches), [['deploy_kit']])     # the tender goes up alone
        up = asm('asm-t', 'tender-kit-2', 1.0)
        batches, decisions = play(guard, [obs(102, [asm(health=0.85), up, LIFTER]), obs(103, [asm(health=0.95), up, LIFTER])])
        sent = [a for _, acts in batches for a in acts]
        self.assertIn({'kind': 'repair_assembly', 'assembly_id': 'asm-1'}, sent)          # once it is in the pulse
        self.assertIn({'kind': 'bind_site_autonomy', 'assembly_id': 'asm-t', 'program_id': 'edge-41631'}, sent)
        self.assertEqual([(d['tick'], d['rule'], d['asset']) for d in decisions if d['action'] == 'stow'],
                         [(103, 'E4', 'asm-t')])
        self.assertEqual(kinds(batches)[-1], ['repack_assembly'])
        off, _ = play(g.Guard(kits=[tender_kit], hold=False, tender_parts_t=1.6), [obs(100), obs(101, [asm(health=0.85), LIFTER])])
        self.assertEqual(off, [])                              # no --allow-deploy: the tender stays stowed


class Allowlists(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.request = lambda m, p, params=None, json=None: (self.calls.append((m, p, json)), (200, {'ok': True}))[1]

    def test_metered_paths_are_refused(self):
        io = g.Io(self.request)
        for path in ('/v1/company/telemetry', '/v1/company/state', '/v1/company/actions', '/v1/company/test-stand/autonomy'):
            with self.assertRaises(PermissionError):
                io.get(path)
        self.assertEqual(self.calls, [])

    def test_other_action_kinds_are_refused(self):
        io = g.Io(self.request)
        for kind in ('launch_transit', 'build_assembly', 'spot_trade', 'refuel_assembly', 'submit_rfp_bid', 'draw_credit',
                     'deploy_kit', 'bind_site_autonomy', 'scrap_assembly'):
            with self.assertRaises(PermissionError):
                io.send('k', [{'kind': 'repack_assembly', 'assembly_id': 'asm-1'}, {'kind': kind, 'assembly_id': 'asm-1'}])
        self.assertEqual(self.calls, [])
        g.Io(self.request, allow_deploy=True).send('k', [{'kind': 'deploy_kit', 'kit_id': 'kit-1'}])
        g.Io(self.request, dry=True).send('k', [{'kind': 'repack_assembly', 'assembly_id': 'asm-1'}])
        self.assertEqual([(m, p) for m, p, _ in self.calls], [('POST', '/v1/company/actions')])

    def test_lost_stream_packets_send_the_recent_stows_again(self):
        pulse = lambda seq, tick, rows: {'seq': seq, 'tick': tick, 'kind': 'telemetry_pulse', 'data': {'assemblies': rows}}
        ok = {'seq': 11, 'tick': 201, 'kind': 'action_receipt',
              'data': {'ok': True, 'summary': 'Repacked beam-1 (asm-1) into kit', 'created_id': 'kit-5'}}
        cat = {'tick': 200, 'recent_impacts': [], 'nodes': [{'id': NODE, 'collision_risk_pct': 30.0, 'orbital_debris_t': 1.0}]}
        polls = [[{'current_tick': 200, 'latest_seq': 9, 'packets': [pulse(9, 200, [asm(health=0.6)])]}],
                 # two pages in one poll: the second is read because has_more is set
                 [{'current_tick': 201, 'latest_seq': 12, 'has_more': True, 'packets': [ok]},
                  {'current_tick': 201, 'latest_seq': 12, 'packets': [pulse(12, 201, [])]}],
                 # the cursor (12) is behind the buffer (from 40): packets were lost; no pulse says where asm-1 is
                 [{'current_tick': 230, 'latest_seq': 41, 'min_available_seq': 40,
                   'packets': [{'seq': 41, 'tick': 230, 'kind': 'event', 'data': {}}]}]]
        asked = []

        def request(method, path, params=None, json=None):
            self.calls.append((method, path, json))
            if path == '/v1/company/stream':
                asked.append(params['after_seq'])
                return 200, polls[0].pop(0)
            return 200, cat if method == 'GET' else {'ok': True}

        io, guard, lines = g.Io(request), g.Guard(), []
        feed = g.Feed(io)
        for _ in range(3):
            g.run_once(guard, feed, io, lines.append)
            polls.pop(0)
        self.assertEqual(asked, [0, 9, 11, 12])
        self.assertEqual([d['action'] for d in lines if d['rule'] == 'R10'], ['lost_packets'])
        posts = [j['actions'] for m, p, j in self.calls if m == 'POST']
        self.assertEqual(posts, [[{'kind': 'repack_assembly', 'assembly_id': 'asm-1'}]] * 2)

    def test_one_loop_reads_free_paths_and_posts_only_the_stow(self):
        bodies = {'/v1/company/stream': {'current_tick': 200, 'latest_seq': 9, 'packets': [
                      {'seq': 9, 'tick': 200, 'kind': 'telemetry_pulse', 'data': {'assemblies': [asm(health=0.6)]}}]},
                  '/v1/catalog': {'tick': 200, 'recent_impacts': [], 'nodes': [
                      {'id': NODE, 'collision_risk_pct': 30.0, 'orbital_debris_t': 1.0}],
                      'macro_economy': {'sectors': {'beamed_energy': {'clearing_price_usd': 360.0}}}}}

        def request(method, path, params=None, json=None):
            self.calls.append((method, path, json))
            return 200, bodies.get(path, {'ok': True})

        io, lines = g.Io(request), []
        g.run_once(g.Guard(), g.Feed(io), io, lines.append)
        self.assertEqual({p for m, p, _ in self.calls if m == 'GET'}, {'/v1/company/stream', '/v1/catalog'})
        posts = [j for m, p, j in self.calls if m == 'POST']
        self.assertEqual([p for m, p, _ in self.calls if m == 'POST'], ['/v1/company/actions'])
        self.assertEqual(posts[0]['actions'], [{'kind': 'repack_assembly', 'assembly_id': 'asm-1'}])
        self.assertEqual([(d['action'], d['rule']) for d in lines], [('stow', 'R5'), ('send_stow', 'E2')])


if __name__ == '__main__':
    unittest.main()
