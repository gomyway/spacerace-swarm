"""VM gate + sim regression tests. Hermetic: no network, no files written.

python3 -m unittest discover -s tests -p test_vm.py -v
"""
import glob
import os
import socket
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from spacerace import vmcheck  # noqa: E402
from spacerace.vm_lint import lint  # noqa: E402


def _read(path):
    with open(path) as f:
        return f.read()


def _no_network(*a, **k):
    raise AssertionError("network access attempted")


socket.socket.connect = _no_network
socket.create_connection = _no_network

OK_BODY = "    return {'throttle': 1.0}\n"
BAD = {  # snippet -> why the real VM (or flight) would reject it
    "undefined name": "def step(telem, mem):\n    print(1)\n" + OK_BODY,
    "variable typo": "def step(telem, mem):\n    a = 1\n    return {'throttle': ab}\n",
    "300-element list": "X = [%s]\ndef step(telem, mem):\n" % ",".join(["0"] * 300) + OK_BODY,
    "while True no break": "def step(telem, mem):\n    while True:\n        pass\n" + OK_BODY,
    "self-recursion": "def f(x):\n    return f(x)\ndef step(telem, mem):\n" + OK_BODY,
    "math.sqrt": "import math\ndef step(telem, mem):\n    x = math.sqrt(2)\n" + OK_BODY,
    "is None": "def step(telem, mem):\n    if mem is None:\n        pass\n" + OK_BODY,
    "lambda": "def step(telem, mem):\n    f = lambda x: x\n" + OK_BODY,
    "//=": "def step(telem, mem):\n    a = 4\n    a //= 2\n" + OK_BODY,
    "external import": "import os\ndef step(telem, mem):\n" + OK_BODY,
    "no return": "def step(telem, mem):\n    pass\n",
    "top-level if": "if 1:\n    pass\ndef step(telem, mem):\n" + OK_BODY,
    "default arg": "def f(x=1):\n    return x\ndef step(telem, mem):\n" + OK_BODY,
    "for/else": "def step(telem, mem):\n    for i in range(2):\n        pass\n    else:\n        pass\n" + OK_BODY,
    "wrong entry signature": "def step(telem):\n" + OK_BODY,
    "missing entry": "def go(telem, mem):\n" + OK_BODY,
    "oversize source": "def step(telem, mem):\n" + OK_BODY + "#" * 25000 + "\n",
}


class VmGate(unittest.TestCase):
    def test_every_program_passes_vmcheck_and_lint(self):
        files = sorted(glob.glob(os.path.join(ROOT, "programs", "*.py")))
        self.assertTrue(files)
        for path in files:
            src, entry = _read(path), vmcheck.entry_for(path)
            with self.subTest(os.path.basename(path)):
                self.assertEqual(vmcheck.check(src, entry), [])
                self.assertEqual(lint(src, entry), [])

    def test_vmcheck_rejects_bad_programs(self):
        for why, src in BAD.items():
            with self.subTest(why):
                self.assertNotEqual(vmcheck.check(src, "step"), [], why)

    def test_minimal_program_accepted_by_both(self):
        src = "import math\nK = 2.0\ndef step(telem, mem):\n    x = [1, 2]\n    return {'pitch_deg': math.pi * K}\n"
        self.assertEqual(vmcheck.check(src, "step"), [])
        self.assertEqual(lint(src), [])

    def test_lint_entry_default_unchanged(self):
        site = _read(os.path.join(ROOT, "programs", "compute_site_v1.py"))
        self.assertNotEqual(lint(site), [])  # contract default entry is step
        self.assertEqual(lint(site, "step_site"), [])


class VmRun(unittest.TestCase):
    def test_run_counts_ops_and_returns(self):
        src = "def step(telem, mem):\n    mem['n'] = mem.get('n', 0) + 1\n    return {'throttle': clamp(telem['x'], 0, 1)}\n"
        mem = {}
        self.assertEqual(vmcheck.run(src, "step", {"x": 2.0}, mem), {"throttle": 1})
        self.assertEqual(mem, {"n": 1})
        self.assertGreater(vmcheck.last_ops, 0)

    def test_op_budget(self):
        src = "def step(telem, mem):\n    s = 0\n    for i in range(5000):\n        s += i\n    return {'s': s}\n"
        self.assertEqual(vmcheck.check(src, "step"), [])
        with self.assertRaisesRegex(vmcheck.VmError, "op budget"):
            vmcheck.run(src, "step", {}, {})
        with self.assertRaisesRegex(vmcheck.VmError, "op budget"):  # site budget is lower (2400)
            vmcheck.run(src.replace("step", "step_site").replace("5000", "1500"), "step_site", {}, {})

    def test_depth_and_runtime_errors(self):
        deep = "".join("def f%d():\n    return f%d()\n" % (i, i + 1) for i in range(20)) + \
            "def f20():\n    return 1\ndef step(telem, mem):\n    return {'x': f0()}\n"
        with self.assertRaisesRegex(vmcheck.VmError, "depth"):
            vmcheck.run(deep, "step", {}, {})
        with self.assertRaisesRegex(vmcheck.VmError, "runtime error"):
            vmcheck.run("def step(telem, mem):\n    return {'x': telem['missing']}\n", "step", {}, {})


class SimRegression(unittest.TestCase):
    def test_ascent_v1_reproduces_paid_stand_run(self):
        # docs/qualification.md: 179.0 x 212.5 km, Max-Q 29.6 kPa, SECO T+524, 25.95 t left, S1 sep fuel 0.0
        from spacerace.sim.ascent import run_ascent
        r = run_ascent(_read(os.path.join(ROOT, "programs", "ascent_v1.py")), seed=None, wind_shear_ms=6.16)
        f = r["final"]
        self.assertTrue(r["success"], r["reason"])
        self.assertAlmostEqual(f["periapsis_m"] / 1e3, 179.0, delta=5.0)
        self.assertAlmostEqual(f["apoapsis_m"] / 1e3, 212.5, delta=5.0)
        self.assertAlmostEqual(f["peak_q_pa"] / 1e3, 29.6, delta=1.5)
        self.assertAlmostEqual(f["t"], 524.0, delta=5.0)
        self.assertAlmostEqual(f["remaining_fuel_t"], 25.95, delta=1.0)
        self.assertLess(f["s1_fuel_at_sep_t"], 0.1)

    def test_sweep_trial_passes_and_negative_control_fails(self):
        import sweep
        progs = sweep.load_programs()
        self.assertEqual(sweep.gate(progs), [])
        cfg = {"progs": progs, "payload_t": 12.0, "azimuth": 90.0, "site_ticks": 72, "fill": None}
        row, _ = sweep.trial(cfg, 1)
        self.assertEqual(row["fail"], [])
        neg, _ = sweep.trial(dict(cfg, progs=dict(progs, ascent=("<null>", sweep.NULL_ASCENT, "step"))), 1)
        self.assertTrue(neg["fail"])


if __name__ == "__main__":
    unittest.main()
