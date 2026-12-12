"""fly.py binds the site program by the edge-* id the upload returned, never by name (posts stubbed, no network)."""
import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'scripts'))
import fly  # noqa: E402


class FakeApi:
    dry = False

    def __init__(self, dry=False, refuse=()):
        self.sent, self.refuse = [], refuse

    def act(self, actions, label):
        self.sent.append(actions)
        return [{'ok': x['kind'] not in self.refuse, 'summary': x['kind'],
                 'created_id': 'asm-777' if x['kind'] == 'deploy_kit' else None} for x in actions]


class FlySiteIdTest(unittest.TestCase):
    def run_main(self, argv, refuse=()):
        api = self.api = FakeApi(refuse=refuse)
        gate = types.SimpleNamespace(run=lambda *a, **k: True, RISK_READS=10)
        with mock.patch.object(fly, 'Api', lambda dry=False: api), mock.patch('spacerace.HOLD', False), \
                mock.patch.dict(sys.modules, {'preflight': gate}), mock.patch.object(fly, 'assemblies', lambda a: []):
            fly.main(argv)
        return [x for batch in api.sent for x in batch]

    def test_live_launch_and_deploy_refuse_a_name_and_send_nothing(self):
        for phase in ('launch', 'deploy'):
            for extra in ([], ['--site-id', 'beam_site_v1b']):
                with self.assertRaises(SystemExit) as e:
                    self.run_main([phase, '--kit', 'beam', '--tag', 't1', '--lifter', 'zerog-lifter-1'] + extra)
                self.assertIn('edge-', str(e.exception))

    def test_binds_carry_the_edge_id_and_deploy_rebinds_by_asm_id(self):
        sent = self.run_main(['launch', '--kit', 'beam', '--tag', 't1', '--lifter', 'zerog-lifter-1',
                              '--site-id', 'edge-123'])
        self.assertEqual([x['program_id'] for x in sent if x['kind'] == 'bind_site_autonomy'], ['edge-123'])
        self.assertEqual([(x['destination_node'], x['launch_azimuth_deg']) for x in sent
                          if x['kind'] == 'launch_transit'], [('leo_return', 46.36)])
        sent = self.run_main(['launch', '--kit', 'beam', '--tag', 't1', '--lifter', 'zerog-lifter-1',
                              '--site-id', 'edge-123', '--dest', 'leo_freeflyer'])
        self.assertEqual([(x['destination_node'], x['launch_azimuth_deg']) for x in sent
                          if x['kind'] == 'launch_transit'], [('leo_freeflyer', 90.0)])
        sent = self.run_main(['deploy', '--kit', 'beam', '--tag', 't1', '--site-id', 'edge-123'])
        binds = [(x['assembly_id'], x['program_id']) for x in sent if x['kind'] == 'bind_site_autonomy']
        self.assertEqual(binds, [('beam-t1', 'edge-123'), ('asm-777', 'edge-123')])

    def test_a_refused_site_bind_stops_the_launch_and_stow_scraps_only_when_the_repack_is_refused(self):
        argv = ['--kit', 'beam', '--tag', 't1', '--lifter', 'zerog-lifter-1', '--site-id', 'edge-123']
        with self.assertRaises(SystemExit):
            self.run_main(['launch'] + argv, refuse=('bind_site_autonomy',))
        self.assertNotIn('launch_transit', [x['kind'] for batch in self.api.sent for x in batch])
        self.assertEqual([x['kind'] for x in self.run_main(['stow'] + argv)], ['repack_assembly'])
        self.assertEqual([x['kind'] for x in self.run_main(['stow'] + argv, refuse=('repack_assembly',))],
                         ['repack_assembly', 'scrap_assembly'])


if __name__ == '__main__':
    unittest.main()
