"""The only sanctioned way to run a PAID qualification stand (docs/DESIGN.md section 5).

Flight stand = $2,000 per run, autonomy stand = $750 per run, charged to the company cash (NEV).
Every run goes through four gates, in this order, and stops at the first that fails:

  1. Unit tests first: check.py for every merged track, then `python3 -m unittest discover -s tests`.
  2. Free local checks: the flight VM lint for any flight script, and for an ascent of the Starter
     Lifter the local RK4 twin (periapsis >= 145 km, ecc < 0.22, SECO, max Q <= 54 kPa).
  3. No duplicate runs: the request (with the script's contents) is hashed; if that exact request
     is already in docs/stand_runs.jsonl, the stored result is printed and nothing is paid.
  4. Daily cap: at most DAILY_CAP charged runs per day in the ledger. Raising it is a reviewed commit.

Then it takes the one-runner lock (./data/stand.lock), POSTs once, and appends the result to the ledger.
Commit docs/stand_runs.jsonl right after a run so the other Mac sees it (the command is printed).

    python3 scripts/stand.py flight --body '{"blueprint_id":"bp_starter_lifter_mk1","phase":"ascent",
        "launch_azimuth_deg":46.36}' --script programs/ascent_v1.py --reason "ascent_v1 seed 7" [--pay]
    python3 scripts/stand.py autonomy --body '{"scenario":"lunar_night","seed":42}' --code programs/fdir.py
    python3 scripts/stand.py ledger

Without --pay it is a dry run: all four gates, no POST. Token from env SPACERACE_API_TOKEN or
~/.spacerace_team_token (never printed). Standard library only; runs on macOS and Linux.
"""
import argparse
import datetime
import hashlib
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
LEDGER = ROOT / 'docs' / 'stand_runs.jsonl'
BASE = os.environ.get('SPACERACE_API_URL', 'https://space-race.durableintel.com')
DAILY_CAP = 3
COST = {'flight': 2000, 'autonomy': 750}
PATH = {'flight': '/v1/company/test-stand/flight', 'autonomy': '/v1/company/test-stand/autonomy'}
SCRIPT_FIELD = {'flight': ('script', 'booster_script'), 'autonomy': ('code',)}
TRACK_FILE = {'infra': 'spacerace/ingest.py', 'gnc': 'spacerace/twin.py', 'agents': 'spacerace/missions.py',
              'economy': 'spacerace/economy.py'}


def refuse(msg):
    print('REFUSED: ' + msg)
    sys.exit(2)


def unit_tests():
    for track, f in TRACK_FILE.items():
        if (ROOT / f).exists():
            r = subprocess.run([sys.executable, 'check.py', '--track', track], cwd=ROOT, capture_output=True, text=True)
            if r.returncode:
                refuse(f'check.py --track {track} fails; fix it before paying for a stand run.\n{(r.stdout + r.stderr)[-1500:]}')
    if (ROOT / 'tests').is_dir():
        r = subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', 'tests'], cwd=ROOT,
                           capture_output=True, text=True)
        if r.returncode:
            refuse(f'unit tests fail; fix them before paying for a stand run.\n{(r.stdout + r.stderr)[-1500:]}')
    print('gate 1: unit tests pass')


def local_checks(kind, body):
    if kind != 'flight':
        print('gate 2: no local twin for the autonomy stand')
        return
    from spacerace.vm_lint import lint
    for field in SCRIPT_FIELD['flight']:
        if body.get(field):
            problems = lint(body[field])
            if problems:
                refuse(f'flight VM lint on {field}: {problems}')
    if body.get('phase') == 'ascent' and body.get('script') and body.get('blueprint_id') == 'bp_starter_lifter_mk1':
        from spacerace.twin import simulate_ascent
        r = simulate_ascent(body['script'], int(body.get('dispersion_seed') or 0))
        good = (r['periapsis_km'] >= 145 and r['eccentricity'] < 0.22 and r['seco'] and r['max_q_kpa'] <= 54)
        print(f'gate 2: twin {r}')
        if not good:
            refuse('the local twin does not reach the ascent criteria; a paid run would fail too.')
    else:
        print('gate 2: lint passes (no twin for this phase/blueprint)')


def request_key(kind, body):
    canon = json.dumps({'kind': kind, 'body': body}, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(canon.encode()).hexdigest()[:16]


def ledger_rows():
    if not LEDGER.exists():
        return []
    return [json.loads(line) for line in LEDGER.read_text().splitlines() if line.strip()]


def dedup_and_cap(key):
    rows = ledger_rows()
    for row in rows:
        if row.get('key') == key and row.get('charged'):
            print(json.dumps(row, indent=1))
            refuse(f'this exact request already ran ({row["ts"]}); reuse the result above instead of paying again.')
    today = datetime.date.today().isoformat()
    spent = [r for r in rows if r.get('charged') and str(r.get('ts', '')).startswith(today)]
    if len(spent) >= DAILY_CAP:
        refuse(f'{len(spent)} charged stand runs today, cap {DAILY_CAP}. Raising DAILY_CAP is a reviewed commit.')
    print(f'gate 3: new request {key}; gate 4: {len(spent)} of {DAILY_CAP} charged runs used today')


def token():
    tok = os.environ.get('SPACERACE_API_TOKEN')
    if not tok:
        tok = (Path.home() / '.spacerace_team_token').read_text().strip()
    return tok


def post(kind, body):
    req = urllib.request.Request(BASE + PATH[kind], method='POST', data=json.dumps(body).encode(),
                                 headers={'Authorization': 'Bearer ' + token(), 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            return resp.status, json.loads(resp.read() or b'{}')
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b'{}')


def load_body(args):
    body = json.loads(args.body)
    for field, path in (('script', args.script), ('booster_script', args.booster_script), ('code', args.code)):
        if path:
            if field not in SCRIPT_FIELD[args.kind]:
                refuse(f'--{field.replace("_", "-")} does not apply to the {args.kind} stand')
            body[field] = (ROOT / path).read_text() if not os.path.isabs(path) else Path(path).read_text()
    return body


def summary(body):
    out = {k: v for k, v in body.items() if k not in ('script', 'booster_script', 'code')}
    for k in ('script', 'booster_script', 'code'):
        if body.get(k):
            out[k + '_sha256'] = hashlib.sha256(body[k].encode()).hexdigest()[:16]
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog='python3 scripts/stand.py')
    ap.add_argument('kind', choices=['flight', 'autonomy', 'ledger'])
    ap.add_argument('--body', default='{}', help='request JSON without the script text')
    ap.add_argument('--script', help='flight program file (flight stand)')
    ap.add_argument('--booster-script', help='booster landing program file (flight stand)')
    ap.add_argument('--code', help='step_site program file (autonomy stand)')
    ap.add_argument('--reason', default='', help='why this run is worth paying for')
    ap.add_argument('--pay', action='store_true', help='actually POST and pay; without it this is a dry run')
    args = ap.parse_args(argv)
    if args.kind == 'ledger':
        for row in ledger_rows():
            print(json.dumps(row))
        return 0
    body = load_body(args)
    unit_tests()
    local_checks(args.kind, body)
    key = request_key(args.kind, body)
    dedup_and_cap(key)
    if not args.pay:
        print(f'dry run: would POST {PATH[args.kind]} (${COST[args.kind]:,}). Add --pay to run it.')
        return 0
    if not args.reason:
        refuse('--reason is required for a paid run')
    from spacerace.lock import single_instance
    single_instance('stand')
    status, out = post(args.kind, body)
    charged = status == 200
    row = {'ts': datetime.datetime.now().isoformat(timespec='seconds'), 'key': key, 'kind': args.kind,
           'request': summary(body), 'reason': args.reason, 'http_status': status, 'charged': charged,
           'cost_usd': COST[args.kind] if charged else 0, 'result': json.dumps(out)[:1500]}
    with LEDGER.open('a') as f:
        f.write(json.dumps(row) + '\n')
    print(json.dumps(out, indent=1)[:6000])
    print(f'HTTP {status}, charged ${row["cost_usd"]:,}. Now share it: '
          f'git add docs/stand_runs.jsonl && git commit -m "stand run {key}" && git push')
    return 0


if __name__ == '__main__':
    sys.exit(main())
