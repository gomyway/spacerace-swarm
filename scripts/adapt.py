"""Keeps the autopilot current with the repo: new code, newly qualified programs, new kits and new scripts.

Every ADAPT_EVERY polls the autopilot calls refresh(). That function:
1. Runs `git fetch` and `git merge --ff-only origin/main` (fast-forward only: reviewed team code, never a rewrite).
2. If files changed, runs the autopilot's own tests. If they pass, it returns 'reexec' and the caller
   os.execv()s into the new code. If they fail, it rolls the checkout back to the old commit and alerts.
3. Calls discover(), which reads what the repo now offers: site programs that pass all REQUIRED stands in
   docs/qualification.json, kits fly.py can build, and mission scripts present. The autopilot merges these into its
   mission table, so a program qualified or a script added by a teammate becomes usable without editing the autopilot.
   Paid use still needs a standing approval for that kind.
"""
import json
import os
import re
import subprocess

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
REQUIRED = ('kessler_debris', 'orbital_conjunction', 'cme_storm', 'high_heat')
TESTS = ['tests/test_autopilot.py', 'tests/test_executor.py', 'tests/test_learn.py', 'tests/test_opportunities.py']
MISSION_SCRIPTS = ('scripts/fly.py', 'scripts/tender_mission.py', 'scripts/zerog_factory.py', 'scripts/zerog_capsule.py',
                   'scripts/preflight.py')


def _git(*args, run=subprocess.run):
    r = run(['git', '-C', ROOT] + list(args), capture_output=True, text=True, timeout=120)
    return r.returncode, (r.stdout or '').strip()


def refresh(run=subprocess.run):
    """('same'|'reexec'|'rolled_back'|'error', detail). Never raises."""
    try:
        code, before = _git('rev-parse', 'HEAD', run=run)
        if code:
            return 'error', 'not a git checkout'
        if _git('fetch', '-q', 'origin', run=run)[0]:
            return 'error', 'fetch failed'
        if _git('merge', '--ff-only', '-q', 'origin/main', run=run)[0]:
            return 'same', 'not a fast-forward of origin/main: kept current code'
        after = _git('rev-parse', 'HEAD', run=run)[1]
        if after == before:
            return 'same', before[:8]
        for t in TESTS:
            if os.path.exists(os.path.join(ROOT, t)):
                r = run(['python3', t], cwd=ROOT, capture_output=True, text=True, timeout=900,
                        env=dict(os.environ, PYTHONPATH=ROOT))
                if r.returncode != 0:
                    _git('reset', '-q', '--hard', before, run=run)
                    return 'rolled_back', f'{t} failed on {after[:8]}; back on {before[:8]}'
        return 'reexec', f'{before[:8]} -> {after[:8]}'
    except Exception as e:  # never kill the loop
        return 'error', repr(e)[:200]


def qualified_programs(path=None):
    """Site programs with a passing row for every REQUIRED stand (survived, no vm_fault, health >= 0.8)."""
    try:
        with open(path or os.path.join(ROOT, 'docs', 'qualification.json')) as f:
            rows = json.load(f)
    except (OSError, ValueError):
        return []
    rows = rows.get('autonomy', rows.get('runs', [])) if isinstance(rows, dict) else rows  # {_note, flight, autonomy}
    ok = {}
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        prog, sc = r.get('program') or r.get('site') or r.get('source'), r.get('scenario')
        h = r.get('final_health', r.get('health'))
        good = (r.get('survived', True) and not r.get('vm_fault') and isinstance(h, (int, float)) and h >= 0.8
                and not r.get('known_bug'))
        if prog and sc and good:
            ok.setdefault(str(prog), set()).add(sc)
    return sorted(p for p, s in ok.items() if set(REQUIRED) <= s)


def fly_kits(path=None):
    """Kit names fly.py can build (KITS dict keys), read from source; no import side effects."""
    try:
        src = open(path or os.path.join(ROOT, 'scripts', 'fly.py')).read()
    except OSError:
        return []
    m = re.search(r'^KITS\s*=\s*\{(.*?)^\}', src, re.S | re.M)
    return sorted(set(re.findall(r"^\s*'([a-z_0-9]+)'\s*:", m.group(1), re.M))) if m else []


def discover():
    return {'qualified_programs': qualified_programs(), 'fly_kits': fly_kits(),
            'mission_scripts': [s for s in MISSION_SCRIPTS if os.path.exists(os.path.join(ROOT, s))]}


if __name__ == '__main__':
    print(json.dumps(discover(), indent=1))
