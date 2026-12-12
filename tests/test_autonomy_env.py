"""Autonomy env: scripts/autopilot.main() (--auto-paid --leo-rule --guard) driven for 2000 ticks x 50 seeds against
tests/fake_world.py. Offline: no network, no real subprocess. Invariants every poll and at every fired command.

    python3 -m unittest tests.test_autonomy_env -v      (AUTONOMY_SEEDS=5 for a quick run)
"""
import contextlib
import io
import json
import os
import statistics
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
sys.path.insert(0, os.path.join(HERE, '..', 'scripts'))
sys.path.insert(0, HERE)
import autopilot as ap  # noqa: E402
import spacerace  # noqa: E402
import spacerace.client  # noqa: E402
from fake_world import FakeWorld  # noqa: E402

SEEDS = int(os.environ.get('AUTONOMY_SEEDS', '50'))
TICKS = 2000
APPROVALS = {'beamed_energy': {'max_usd': 200_000, 'by': 'test', 'site_id': 'edge-42686', 'tag': 'lb1'},
             'tender': {'max_usd': 300_000, 'by': 'test'}, 'deploy': True}


class Done(BaseException):   # not Exception: autopilot.main() swallows those
    pass


def run_world(w, hold=False, approvals=APPROVALS):
    """Runs autopilot.main() until w has advanced TICKS ticks. Returns autopilot's stderr error lines."""
    end = w.tick + TICKS
    with tempfile.TemporaryDirectory() as tmp:
        out, stop = os.path.join(tmp, 'autopilot'), os.path.join(tmp, 'STOP')
        os.makedirs(out)
        with open(os.path.join(out, 'approvals.json'), 'w') as f:
            json.dump(approvals, f)
        w.stop_path = stop

        def sleep(_s):
            # every poll: guard alive, nothing paid under HOLD/STOP (also checked at fire time in w.run)
            if w.guard() is None:
                w.violations.append(f'tick {w.tick}: guard not running')
            w.advance(w.rng.randint(3, 5))   # POLL_S = 10 s ~ 4 ticks
            if w.stopped() != os.path.exists(stop):
                if w.stopped():
                    open(stop, 'w').close()
                else:
                    os.remove(stop)
            if w.tick >= end:
                raise Done

        # ponytail: pw.appraisals stubbed: under --leo-rule it is advisory only and 75 % of the runtime;
        # tests/test_autopilot.py covers it. Drop the stub if the leo-rule ever reads it again.
        err = io.StringIO()
        sp = w.subprocess_module()
        with mock.patch.object(ap, 'OUT', out), mock.patch.object(ap, 'STOP', stop), \
                mock.patch.object(ap, 'subprocess', sp), mock.patch.object(ap, 'alert', lambda m: None), \
                mock.patch.object(ap.time, 'sleep', sleep), \
                mock.patch.object(ap.pw, 'appraisals', lambda *a: []), \
                mock.patch.object(spacerace, 'HOLD', hold), \
                mock.patch.object(spacerace.client, 'Client', lambda: w), \
                mock.patch.object(ap.GuardSupervisor.__init__, '__defaults__', ((), w.popen, time.monotonic)), \
                mock.patch.object(sys, 'argv', ['autopilot.py', '--auto-paid', '--leo-rule', '--guard']), \
                contextlib.redirect_stderr(err):
            try:
                ap.main()
            except Done:
                pass
    return [ln for ln in err.getvalue().splitlines() if ln.startswith('[autopilot]')]


class AutonomyEnvTest(unittest.TestCase):
    def test_fifty_seeds(self):
        t0, rows, bad = time.time(), [], []
        for seed in range(SEEDS):
            # every 5th seed: a data/STOP span; seeds 3, 13, ...: starts too late for a launch
            spans = [(6000, 6600)] if seed % 5 == 0 else []
            w = FakeWorld(seed, start_tick=7700 if seed % 10 == 3 else None, stop_spans=spans)
            start, errs = w.tick, run_world(w)
            bad += w.violations + [f'seed {seed}: {e}' for e in errs[:3]]
            rows.append((seed, start, w.launches, w.nev()))
        nevs = [r[3] for r in rows]
        print(f'\n{SEEDS} seeds x {TICKS} ticks in {time.time() - t0:.0f} s')
        for seed, start, launches, nev in rows:
            print(f'  seed {seed:2d} start {start} launches {launches} NEV ${nev:,.0f}')
        q = statistics.quantiles(nevs, n=10, method='inclusive') if len(nevs) > 1 else nevs
        print(f'  NEV min ${min(nevs):,.0f} p10 ${q[0]:,.0f} median ${statistics.median(nevs):,.0f} '
              f'p90 ${q[-1]:,.0f} max ${max(nevs):,.0f}; seeds with a launch {sum(1 for r in rows if r[2])}/{SEEDS}')
        self.assertEqual(bad, [], '\n'.join(bad[:20]))
        self.assertTrue(any(r[2] for r in rows), 'nothing ever launched: the env exercises no paid path')

    def test_hold_blocks_everything(self):
        for seed in range(3):
            w = FakeWorld(100 + seed, start_tick=5200, cash=2.6e6)
            errs = run_world(w, hold=True)
            self.assertEqual(w.commands, [], w.commands)
            self.assertEqual(w.violations + errs, [])
            self.assertTrue(all('--allow-deploy' not in c.cmd for c in w.children))

    def test_stop_blocks_paid_steps(self):
        w = FakeWorld(200, start_tick=5200, cash=2.6e6, stop_spans=[(0, 99_999)])
        errs = run_world(w)
        self.assertEqual(w.commands, [])
        self.assertEqual(w.violations + errs, [])
        self.assertIsNotNone(w.guard(), 'data/STOP never stops the guard')


if __name__ == '__main__':
    unittest.main()
