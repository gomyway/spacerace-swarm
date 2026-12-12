"""scripts/sim_trial.py: one offline trial end to end, 3 seeds, sockets blocked."""
import os
import socket
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'scripts'))
import sim_trial  # noqa: E402


def no_net(*a, **k):
    raise AssertionError('network used')


class SimTrialTest(unittest.TestCase):
    def test_three_seeds_offline(self):
        with mock.patch.object(socket, 'socket', no_net), mock.patch.object(socket, 'create_connection', no_net):
            for seed in (0, 1, 2):
                r = sim_trial.trial(seed=seed, risk=25.0, price=248.0)
                self.assertEqual(r['decision']['choice']['step'], 'beamed_energy', r['decision']['leo_rule'])
                self.assertTrue(r['ascent']['seco'], r['ascent'])
                self.assertTrue(r['site']['success'], r['site']['reason'])
                self.assertGreater(r['pnl']['mwh'], 0)
                self.assertIn(r['verdict'], ('GO', 'NO-GO'))
            self.assertIsNone(sim_trial.trial(seed=0, risk=70.0)['decision']['choice'])   # window shut

    def test_cli_runs(self):
        with mock.patch.object(sys, 'argv', ['sim_trial.py', '--seed', '3', '--price', '150']):
            sim_trial.main()


if __name__ == '__main__':
    unittest.main()
