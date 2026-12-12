"""Watch the launch window. Free: reads only the public catalog (no token), never sends a game action.

    python3 scripts/window_watch.py --once          # one line per node: risk, 10-read median, debris, recent impacts
    python3 scripts/window_watch.py                 # keep watching; prints every poll, rings the bell on OPEN/CLOSED
    python3 scripts/window_watch.py --post          # also post each OPEN/CLOSED on issue #5 (needs `gh` logged in)

The rule is preflight.py's (Leo, issue #5): median collision_risk_pct over RISK_READS reads <= MAX_RISK_PCT,
orbital_debris_t <= MAX_DEBRIS_T, and no recent_impacts at the node in the last QUIET_TICKS ticks. A node is OPEN after
OPEN_STREAK passing reads in a row and CLOSED again on the first failing read. OPEN is not a launch OK: the next step is
the 10-read preflight PASS posted on issue #5, then Leo's go.
"""
import argparse
import json
import os
import statistics
import subprocess
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from preflight import MAX_DEBRIS_T, MAX_RISK_PCT, QUIET_TICKS, RISK_READS  # noqa: E402  one rule, one place

BASE = os.environ.get('SPACERACE_BASE', 'https://space-race.durableintel.com')
NODES = ('leo_return', 'leo_freeflyer')
OPEN_STREAK = 3


def catalog():
    with urllib.request.urlopen(BASE + '/v1/catalog', timeout=20) as r:
        return json.load(r)


def judge(c, node, risks):
    """One read of one node. `risks` is that node's rolling list of risk reads (mutated)."""
    n = c['nodes']
    x = (n if isinstance(n, dict) else {v.get('id'): v for v in n}).get(node) or {}
    tick = c.get('tick') or 0
    risk, debris = float(x.get('collision_risk_pct', 100.0)), float(x.get('orbital_debris_t', 99.0))
    risks.append(risk)
    del risks[:-RISK_READS]
    med = statistics.median(risks)
    hits = [i.get('tick') for i in (c.get('recent_impacts') or [])
            if i.get('node_id') == node and (i.get('tick') or 0) > tick - QUIET_TICKS]
    ok = len(risks) >= RISK_READS and med <= MAX_RISK_PCT and debris <= MAX_DEBRIS_T and not hits
    return {'tick': tick, 'risk': round(risk, 1), 'median': round(med, 1), 'reads': len(risks),
            'debris_t': round(debris, 2), 'impacts': hits, 'ok': ok}


def line(node, r, state):
    return (f"tick {r['tick']}  {node:13s} {state:6s} risk {r['risk']:5.1f}%  median {r['median']:5.1f}% "
            f"({r['reads']}/{RISK_READS} reads, max {MAX_RISK_PCT:.0f})  debris {r['debris_t']:6.2f} t "
            f"(max {MAX_DEBRIS_T:.0f})  impacts {r['impacts'] or 'none'}")


def message(node, r, opened):
    if opened:
        return (f"window watch: **Launch window OPEN at `{node}`** (tick {r['tick']}): median risk {r['median']}% over "
                f"{RISK_READS} reads (max {MAX_RISK_PCT:.0f}), debris {r['debris_t']} t, no impacts in {QUIET_TICKS} "
                f"ticks, {OPEN_STREAK} passing reads in a row. Next: the 10-read preflight PASS here, then Leo's go.")
    return (f"window watch: **Launch window CLOSED at `{node}`** (tick {r['tick']}): risk {r['risk']}% (median "
            f"{r['median']}%), debris {r['debris_t']} t, impacts {r['impacts'] or 'none'}. Do not launch.")


def post(body, repo, issue):
    try:
        subprocess.run(['gh', 'issue', 'comment', issue, '-R', repo, '--body', body], timeout=60, check=True,
                       capture_output=True)
    except Exception as e:  # a failed post never stops the watch
        print('post failed:', e, flush=True)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--once', action='store_true', help='read RISK_READS times (one per tick, ~25 s), print, exit')
    p.add_argument('--every', type=float, default=12.0, help='seconds between catalog reads (a tick is 2.5 s)')
    p.add_argument('--post', action='store_true', help='post each OPEN/CLOSED on issue #5 with gh')
    p.add_argument('--repo', default='gomyway/spacerace-swarm')
    p.add_argument('--issue', default='5')
    p.add_argument('--events', default='', help='append each OPEN/CLOSED as a JSON line to this file')
    a = p.parse_args(argv)
    risks = {n: [] for n in NODES}
    streak = {n: 0 for n in NODES}
    opened = {n: False for n in NODES}
    polls = 0
    while True:
        try:
            c = catalog()
        except Exception as e:
            print('catalog read failed:', e, flush=True)
            time.sleep(a.every)
            continue
        polls += 1
        for node in NODES:
            r = judge(c, node, risks[node])
            streak[node] = streak[node] + 1 if r['ok'] else 0
            was = opened[node]
            opened[node] = streak[node] >= OPEN_STREAK if not was else r['ok']
            if not a.once or polls >= RISK_READS:
                print(line(node, r, 'OPEN' if opened[node] else 'closed'), flush=True)
            if opened[node] != was:
                print('\a' + message(node, r, opened[node]), flush=True)
                if a.events:
                    with open(a.events, 'a') as f:
                        f.write(json.dumps(dict(r, node=node, event='OPEN' if opened[node] else 'CLOSED')) + '\n')
                if a.post:
                    post(message(node, r, opened[node]), a.repo, a.issue)
        if a.once and polls >= RISK_READS:
            return 0
        time.sleep(2.5 if a.once else a.every)   # --once: one read per tick


if __name__ == '__main__':
    sys.exit(main())
