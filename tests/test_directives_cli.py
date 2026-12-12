"""scripts/directives.py: the approval step. python3 -m unittest tests.test_directives_cli -v"""
import importlib.util
import json
import os
import unittest

from spacerace import db

_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'scripts', 'directives.py')
_spec = importlib.util.spec_from_file_location('directives_cli', _path)
directives_cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(directives_cli)


def _add(conn, did, status='proposed'):
    conn.execute('INSERT INTO directives (directive_id, kind, params, proposed_by, created_tick, expires_tick, status) '
                 'VALUES (?, ?, ?, ?, ?, ?, ?)',
                 (did, 'submit_rfp_bid', json.dumps({'rationale': 'sole bidder'}), 'rfp_watch', 10, 20, status))


class DirectivesCliTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect()
        _add(self.conn, 'dir-a')
        _add(self.conn, 'dir-b')

    def test_list_filters_by_status(self):
        self.assertEqual([r['directive_id'] for r in directives_cli.list_directives(self.conn)], ['dir-a', 'dir-b'])
        self.assertEqual(directives_cli.list_directives(self.conn, 'approved'), [])

    def test_approve_moves_once_and_records_who(self):
        self.assertTrue(directives_cli.decide(self.conn, 'dir-a', 'approved', 'pramod'))
        row = directives_cli.get(self.conn, 'dir-a')
        self.assertEqual((row['status'], row['approved_by']), ('approved', 'pramod'))
        self.assertFalse(directives_cli.decide(self.conn, 'dir-a', 'rejected', 'leo'))
        self.assertEqual(directives_cli.get(self.conn, 'dir-a')['status'], 'approved')

    def test_reject_and_unknown(self):
        self.assertTrue(directives_cli.decide(self.conn, 'dir-b', 'rejected', 'pramod'))
        self.assertFalse(directives_cli.decide(self.conn, 'dir-zzz', 'approved', 'pramod'))

    def test_requires_attribution_and_valid_status(self):
        with self.assertRaises(ValueError):
            directives_cli.decide(self.conn, 'dir-a', 'approved', '')
        with self.assertRaises(ValueError):
            directives_cli.decide(self.conn, 'dir-a', 'executed', 'pramod')


if __name__ == '__main__':
    unittest.main()
