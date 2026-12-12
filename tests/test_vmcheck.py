import os
import subprocess
import sys
import tempfile
import time

from sr.vmcheck import check, run, VmError
import sr.vmcheck as vm

GOOD = '''import math
def helper(x):
    return clamp(x, -1.0, 1.0)

def step(telem, mem):
    n = mem.get("n", 0)
    mem["n"] = n + 1
    r = telem["r_m"]
    v = hypot(telem["v_radial_ms"], telem["v_tangential_ms"])
    a = 1.0 / (2.0 / r - v * v / telem["body_mu_m3_s2"])
    p = degrees(atan2(1.0, 2.0)) + math.pi * 0 + fabs(-1)
    if telem["phase"] == "ascent" and not isnan(a):
        th = 1.0
    elif telem.get("x", None) != None:
        th = 0.5
    else:
        th = 0.0
    total = 0
    for i in range(10):
        if i % 2 == 0:
            continue
        total += i
    xs = [1, 2, 3]
    if 2 in xs:
        total -= 1
    return {"throttle": helper(th), "pitch_deg": p, "a": a, "total": total}
'''

TELEM = {"r_m": 6.771e6, "v_radial_ms": 0.0, "v_tangential_ms": 7600.0,
         "body_mu_m3_s2": 3.986e14, "phase": "ascent"}


def errs(body, entry="step"):
    return check("def step(telem, mem):\n" + body, entry)


def main():
    assert check(GOOD, "step") == [], check(GOOD, "step")

    bad = {
        "    if mem is None:\n        pass\n": "is",
        "    f = lambda x: x\n": "lambda",
        "    try:\n        pass\n    except Exception:\n        pass\n": "try",
        "    with x:\n        pass\n": "with",
        "    global g\n": "global",
        "    del mem['a']\n": "del",
        "    assert 1\n": "assert",
        "    yield 1\n": "yield",
        "    x = 1\n    x //= 2\n": "FloorDiv=",
        "    x = 1\n    x %= 2\n": "Mod=",
        "    x = 1\n    x **= 2\n": "Pow=",
        "    import os\n": "import math",
        "    from math import sin\n": "from-import",
        "    print(1)\n": "print",
        "    return math.sqrt(2)\n": "math.sqrt",
        "    return open('x')\n": "open",
        "    return [i for i in range(3)]\n": "comprehension",
        "    return 1 & 2\n": "BitAnd",
        "    return (1, 2)\n": "tuple",
        "    return mem.__class__\n": "__class__",
        "    return step(telem, mem)\n": "recursive",
        "    return [" + ",".join(["0"] * 257) + "]\n": "257 elements",
        "    while True:\n        pass\n": "infinite",
    }
    for body, needle in bad.items():
        e = errs(body)
        assert any(needle in x for x in e), (body, e)

    assert any("class" in x for x in check("class A:\n    pass\n" + GOOD, "step"))
    assert any("missing" in x for x in check(GOOD, "step_site"))
    assert any("exactly" in x for x in check("def step(telem):\n    return {}\n", "step"))
    assert any("bytes" in x for x in check(GOOD + "#" * 25000, "step"))
    assert any("syntax" in x for x in check("def step(:\n", "step"))

    # run: correct result, mem persists, fast w/ cache
    mem = {}
    out = run(GOOD, "step", TELEM, mem)
    assert out["throttle"] == 1.0 and out["total"] == 24, out
    assert mem["n"] == 1 and 0 < vm.last_ops < 4000, vm.last_ops
    t0 = time.perf_counter()
    for _ in range(200):
        run(GOOD, "step", TELEM, mem)
    dt = (time.perf_counter() - t0) / 200
    assert mem["n"] == 201
    assert dt < 0.005, dt

    def raises(src, entry="step", needle="", telem=TELEM):
        try:
            run(src, entry, telem, {})
        except VmError as e:
            assert needle in str(e), (needle, str(e))
            return
        raise AssertionError("expected VmError: " + needle)

    loop = "def {}(telem, mem):\n    i = 0\n    while i < {}:\n        i += 1\n    return {{}}\n"
    run(loop.format("step", 500), "step", {}, {})
    raises(loop.format("step", 5000), needle="op budget")
    run(loop.format("step_site", 300), "step_site", {}, {})
    raises(loop.format("step_site", 2000), "step_site", needle="2400")
    raises("def step(telem, mem):\n    return 1 / 0\n", needle="ZeroDivisionError")
    raises("def step(telem, mem):\n    return print(1)\n", needle="compile_error")
    mutual = ("def a(n):\n    return b(n)\ndef b(n):\n    if n <= 0:\n        return 0\n"
              "    return a(n - 1)\ndef step(telem, mem):\n    return a(telem['n'])\n")
    assert run(mutual, "step", {"n": 3}, {}) == 0
    raises(mutual, needle="recursion depth", telem={"n": 20})
    raises("def step(telem, mem):\n    mem['x'] = [0] * 256\n    mem['y'] = mem['x'] * 200\n"
           "    return {}\n", needle="mem exceeds")

    # CLI
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as f:
        f.write("def step(telem, mem):\n    return lambda: 1\n")
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    p = subprocess.run([sys.executable, "-m", "sr.vmcheck", f.name, "step"],
                       cwd=root, capture_output=True, text=True)
    os.unlink(f.name)
    assert p.returncode == 1 and "lambda" in p.stdout, p
    print("test_vmcheck OK")


if __name__ == "__main__":
    main()
