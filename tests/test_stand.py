"""scripts/stand.py gates 3 and 4 (no duplicate paid runs, daily cap) and the one-runner lock. No network."""
import contextlib
import datetime
import io
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location('stand', ROOT / 'scripts' / 'stand.py')
stand = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stand)


class StandGates(unittest.TestCase):
    def setUp(self):
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.tmp = tempfile.TemporaryDirectory()
        stand.LEDGER = Path(self.tmp.name) / 'stand_runs.jsonl'

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rows):
        stand.LEDGER.write_text(''.join(json.dumps(r) + '\n' for r in rows))

    def test_key_ignores_field_order_and_sees_script_changes(self):
        a = stand.request_key('flight', {'phase': 'ascent', 'blueprint_id': 'b', 'script': 'x'})
        self.assertEqual(a, stand.request_key('flight', {'blueprint_id': 'b', 'script': 'x', 'phase': 'ascent'}))
        self.assertNotEqual(a, stand.request_key('flight', {'phase': 'ascent', 'blueprint_id': 'b', 'script': 'y'}))

    def test_duplicate_and_cap_refuse(self):
        today = datetime.date.today().isoformat()
        self.write([{'ts': today + 'T10:00:00', 'key': 'k0', 'charged': True}])
        with self.assertRaises(SystemExit):
            stand.dedup_and_cap('k0')
        stand.dedup_and_cap('k1')  # a new request under the cap passes
        self.write([{'ts': today + 'T10:00:0%d' % i, 'key': 'k%d' % i, 'charged': True} for i in range(stand.DAILY_CAP)])
        with self.assertRaises(SystemExit):
            stand.dedup_and_cap('new')

    def test_one_runner_lock(self):
        from spacerace.lock import single_instance
        cwd = os.getcwd()
        try:
            os.chdir(self.tmp.name)
            single_instance('t')
            with self.assertRaises(SystemExit):
                single_instance('t')
        finally:
            os.chdir(cwd)


if __name__ == '__main__':
    unittest.main()
