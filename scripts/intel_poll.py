"""$0 competitor-intel poller and report (GET only, free public endpoints; never metered ones).

    python3 scripts/intel_poll.py poll [--every 10] [--once]   # loop into data/intel.sqlite
    python3 scripts/intel_poll.py report [--window 200]

The team token (env SPACERACE_API_TOKEN or ~/.spacerace_team_token) is sent if present so our own
leaderboard row is unredacted; it is never printed. Standard library only.
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from spacerace import intel  # noqa: E402

BASE = os.environ.get('SPACERACE_API_URL', 'https://space-race.durableintel.com').rstrip('/')
ALLOWED = set(intel.ENDPOINTS.values())


def _token():
    tok = os.environ.get('SPACERACE_API_TOKEN', '').strip()
    if not tok:
        p = Path.home() / '.spacerace_team_token'
        tok = p.read_text().strip() if p.exists() else ''
    return tok


def make_get(token):
    def get(path, params=None):
        if path not in ALLOWED:  # hard guard: nothing metered can slip in
            raise ValueError(f'intel poller refuses {path}')
        url = BASE + path + ('?' + urllib.parse.urlencode(params) if params else '')
        headers = {'Accept': 'application/json'}
        if token:
            headers['Authorization'] = 'Bearer ' + token
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=20) as r:
                return r.status, json.loads(r.read() or b'null')
        except urllib.error.HTTPError as e:
            return e.code, None
    return get


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['poll', 'report'])
    ap.add_argument('--db', default=str(ROOT / 'data' / 'intel.sqlite'))
    ap.add_argument('--every', type=float, default=10.0, help='seconds between sweeps (tick is 2.5 s)')
    ap.add_argument('--once', action='store_true')
    ap.add_argument('--window', type=int, default=200, help='report window in ticks')
    ap.add_argument('--us', default=intel.OUR_ID)
    a = ap.parse_args(argv)
    Path(a.db).parent.mkdir(parents=True, exist_ok=True)
    conn = intel.connect(a.db)
    if a.cmd == 'report':
        print(intel.report(conn, our_id=a.us, window=a.window))
        return 0
    get = make_get(_token())
    while True:
        try:
            print(time.strftime('%H:%M:%S'), intel.poll_once(conn, get), flush=True)
        except Exception as e:  # keep polling through transient failures
            print(time.strftime('%H:%M:%S'), 'sweep failed:', type(e).__name__, e, flush=True)
        if a.once:
            return 0
        time.sleep(max(2.5, a.every))


if __name__ == '__main__':
    sys.exit(main())
