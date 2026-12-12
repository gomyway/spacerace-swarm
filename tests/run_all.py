"""python3 -m tests.run_all [--timeout S] [name-filter] — run every tests/test_*.py, print a table, exit 1 on any failure."""
import glob, os, subprocess, sys, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main():
    args, timeout = sys.argv[1:], 120.0
    if "--timeout" in args:
        i = args.index("--timeout"); timeout = float(args[i + 1]); del args[i:i + 2]
    mods = sorted(os.path.basename(p)[:-3] for p in glob.glob(os.path.join(ROOT, "tests", "test_*.py")))
    mods = [m for m in mods if not args or any(a in m for a in args)]
    rows = []
    for m in mods:
        t0 = time.time()
        try:
            p = subprocess.run([sys.executable, "-m", f"tests.{m}"], cwd=ROOT, capture_output=True,
                               text=True, timeout=timeout, stdin=subprocess.DEVNULL)
            status = "PASS" if p.returncode == 0 else f"FAIL({p.returncode})"
            tail = (p.stderr or p.stdout).strip().splitlines()[-1:] if p.returncode else []
        except subprocess.TimeoutExpired:
            status, tail = "TIMEOUT", [f">{timeout:.0f}s"]
        rows.append((m, status, time.time() - t0, tail[0][:100] if tail else ""))
    w = max([len(r[0]) for r in rows] + [6])
    print(f"{'module':<{w}}  {'result':<9} {'secs':>6}  detail")
    for m, st, dt, tail in rows:
        print(f"{m:<{w}}  {st:<9} {dt:6.1f}  {tail}")
    bad = sum(r[1] != "PASS" for r in rows)
    print(f"\n{len(rows) - bad}/{len(rows)} passed")
    sys.exit(1 if bad or not rows else 0)


if __name__ == "__main__":
    main()
