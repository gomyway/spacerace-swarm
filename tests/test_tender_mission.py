"""scripts/tender_mission.py, offline replay with a stubbed POST: order, gating, keys, and the refusals."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'scripts'))
import tender_mission as tm  # noqa: E402


class FakeLink:
    """Records every POST and replays one receipt per action; `fail` maps a step's first action kind to a summary."""

    def __init__(self, fail=None, scrubs=0):
        self.posts, self.stream, self.fail, self.scrubs = [], [], fail or {}, scrubs

    def seq(self):
        return len(self.stream)

    def post(self, body):
        self.posts.append(body)
        for x in body['actions']:
            ok, summary = True, f"done {x['kind']}"
            if x['kind'] in self.fail:
                ok, summary = False, self.fail[x['kind']]
            elif x['kind'] == 'launch_transit' and self.scrubs:
                self.scrubs -= 1
                ok, summary = False, 'LAUNCH SCRUBBED: WEATHER hold at earth_woomera (wind shear)'
            self.stream.append({'seq': len(self.stream) + 1, 'kind': 'action_receipt', 'data': {'ok': ok, 'summary': summary}})
            if x['kind'] == 'launch_transit' and ok:
                self.stream.append({'seq': len(self.stream) + 1, 'tick': 9, 'kind': 'telemetry_pulse', 'data': {'assemblies': [
                    {'assembly_id': 'asm-9', 'label': 'lifter-2', 'node_id': 'leo_return', 'in_transit': False}]}})
        return 200, {'ok': True, 'queued': len(body['actions']), 'deduplicated': False}

    def packets(self, after_seq):
        return [p for p in self.stream if p['seq'] > after_seq]


def parsed(*extra):
    return mock.Mock(lifter='lifter-2', kit='kit-38659', dest='leo_return', site='compute_site_v2', mission='tender-2',
                     build_lifter='--build-lifter' in extra)


def run(link, a=None, gate=lambda: True):
    return tm.fly(a or parsed(), link, gate, sleep=lambda s: None, say=lambda *x: None)


class TenderMissionTest(unittest.TestCase):
    def test_replay_fuelbind_launch_scrap_and_the_tender_stays_stowed(self):
        link = FakeLink()
        state = run(link)
        kinds = [[x['kind'] for x in b['actions']] for b in link.posts]
        self.assertEqual(kinds, [['refuel_assembly', 'bind_flight_software', 'bind_site_autonomy'],
                                 ['launch_transit'], ['scrap_assembly']])
        launch = link.posts[1]['actions'][0]
        self.assertEqual((launch['assembly_id'], launch['kits'], launch['cargo'], launch['weather_override'],
                          launch['launch_azimuth_deg'], launch['destination_node']),
                         ('lifter-2', ['kit-38659'], {'structural_parts': 1.6, 'avionics': 0.6}, False, 46.36, 'leo_return'))
        self.assertEqual(state['done'], ['fuelbind', 'launch', 'scrap'])
        keys = [b['idempotency_key'] for b in link.posts]
        self.assertEqual(len(set(keys)), 3)
        again = FakeLink()
        run(again)
        self.assertEqual([b['idempotency_key'] for b in again.posts], keys)        # deterministic: a rerun dedups

    def test_resume_waits_for_arrival_before_scrapping(self):
        link = FakeLink()
        with self.assertRaises(tm.Stop) as e:
            tm.fly(parsed(), link, lambda: True, state={'done': ['fuelbind', 'launch'], 'tries': {}},
                   sleep=lambda s: None, say=lambda *x: None)
        self.assertIn('arrive', str(e.exception))
        self.assertEqual(link.posts, [])

    def test_stops_on_a_failed_receipt_and_on_a_failed_gate(self):
        link = FakeLink(fail={'launch_transit': 'launch refused: kit kit-38659 not at earth_woomera'})
        with self.assertRaises(tm.Stop) as e:
            run(link)
        self.assertIn('launch: failed receipt', str(e.exception))
        self.assertEqual(len(link.posts), 2)                                       # fuelbind, launch; never scrap
        gated = FakeLink()
        with self.assertRaises(tm.Stop):
            run(gated, gate=lambda: False)
        self.assertEqual(gated.posts, [])

    def test_weather_scrub_retries_with_a_new_key_and_never_overrides(self):
        link = FakeLink(scrubs=2)
        run(link)
        launches = [b for b in link.posts if b['actions'][0]['kind'] == 'launch_transit']
        self.assertEqual(len(launches), 3)
        self.assertEqual(len({b['idempotency_key'] for b in launches}), 3)
        self.assertTrue(all(b['actions'][0]['weather_override'] is False for b in launches))

    def test_build_is_only_with_the_flag_and_nothing_else_is_ever_sent(self):
        link = FakeLink()
        run(link, parsed('--build-lifter'))
        sent = [x['kind'] for b in link.posts for x in b['actions']]
        self.assertEqual(sent[:5], ['build_assembly', 'spot_trade', 'spot_trade', 'spot_trade', 'spot_trade'])
        self.assertNotIn('deploy_kit', sent)
        self.assertNotIn('build_assembly', [x['kind'] for b in FakeLink().posts for x in b['actions']])

    def test_execute_refuses_while_hold_and_without_ok(self):
        link = FakeLink()
        import spacerace
        self.assertTrue(spacerace.HOLD)
        for argv in (['--execute'], ['--execute', '--ok']):
            with self.assertRaises(SystemExit):
                tm.main(argv, link=link)
        self.assertEqual(link.posts, [])


if __name__ == '__main__':
    unittest.main()
