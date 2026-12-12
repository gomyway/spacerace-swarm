"""scripts/adapt.py: fast-forward only, tests gate the re-exec, rollback on failure, discovery from repo files."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'scripts'))
import adapt  # noqa: E402


class R:
    def __init__(self, code=0, out=''):
        self.returncode, self.stdout = code, out


def fake(heads, merge_code=0, test_code=0, log=None):
    seq = list(heads)

    def run(cmd, **kw):
        (log if log is not None else []).append(cmd)
        if cmd[:1] == ['python3']:
            return R(test_code)
        if 'rev-parse' in cmd:
            return R(0, seq.pop(0))
        if 'merge' in cmd:
            return R(merge_code)
        return R(0)
    return run


class AdaptTest(unittest.TestCase):
    def test_unchanged(self):
        self.assertEqual(adapt.refresh(fake(['a' * 40, 'a' * 40]))[0], 'same')

    def test_new_code_with_passing_tests_reexecs(self):
        self.assertEqual(adapt.refresh(fake(['a' * 40, 'b' * 40]))[0], 'reexec')

    def test_failing_tests_roll_back(self):
        log = []
        self.assertEqual(adapt.refresh(fake(['a' * 40, 'b' * 40], test_code=1, log=log))[0], 'rolled_back')
        self.assertTrue(any('reset' in c and 'a' * 40 in c for c in log))

    def test_not_fast_forward_keeps_code(self):
        log = []
        self.assertEqual(adapt.refresh(fake(['a' * 40], merge_code=1, log=log))[0], 'same')
        self.assertFalse(any('reset' in c for c in log))

    def test_never_raises(self):
        def boom(*a, **k):
            raise OSError('no git')
        self.assertEqual(adapt.refresh(boom)[0], 'error')

    def test_qualified_programs_need_all_four_stands(self):
        rows = [{'program': 'beam_site_v1b', 'scenario': s, 'final_health': 1.0} for s in adapt.REQUIRED]
        rows += [{'program': 'half', 'scenario': 'kessler_debris', 'final_health': 1.0}]
        rows += [{'program': 'bad', 'scenario': s, 'final_health': 0.5} for s in adapt.REQUIRED]
        with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False) as f:
            json.dump({'_note': '', 'flight': [], 'autonomy': rows}, f)
        self.assertEqual(adapt.qualified_programs(f.name), ['beam_site_v1b'])
        self.assertEqual(adapt.qualified_programs('/nonexistent'), [])

    def test_fly_kits_read_from_source(self):
        with tempfile.NamedTemporaryFile('w', suffix='.py', delete=False) as f:
            f.write("KITS = {\n    'beam': {'m': 1},\n    'compute': {},\n}\n")
        self.assertEqual(adapt.fly_kits(f.name), ['beam', 'compute'])

    def test_discover_on_this_repo(self):
        d = adapt.discover()
        self.assertIn('scripts/fly.py', d['mission_scripts'])


if __name__ == '__main__':
    unittest.main()
