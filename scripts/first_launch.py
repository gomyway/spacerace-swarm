"""First real launch of the Starter Lifter Mk-I (team ancientscience, 2026-12-12).

    python3 scripts/first_launch.py prepare   # buy propellant, load tanks, upload + bind ascent_v1
    python3 scripts/first_launch.py launch    # launch_transit earth_woomera -> leo_return

Token from env SPACERACE_API_TOKEN or ~/.spacerace_team_token (never printed).
Idempotency keys are fixed, so a re-run cannot double-buy or double-launch.
Standard library only; runs on macOS and Linux.
"""
import json
import math
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

BASE = os.environ.get('SPACERACE_API_URL', 'https://space-race.durableintel.com')
ROOT = Path(__file__).resolve().parent.parent
ASM = 'asm_starter_lifter_1'
PROGRAM_NAME = 'ascent_v1'
LAT = -30.955               # earth_woomera
DEST = 'leo_return'         # 400 km, 51.64 deg, market hub
DEST_INC = 51.64
# Starter Lifter tanks: S1 410 t methalox (78% LOX), S2 110 t hydrolox (85.7% LOX) => 414.1 LOX, 90.2 LCH4, 15.7 LH2.
FUEL = {'lox': 414.0, 'lch4': 90.2, 'lh2': 15.7}  # tank cap 520 t; 522 t was refused


def token():
    tok = os.environ.get('SPACERACE_API_TOKEN')
    if not tok:
        tok = (Path.home() / '.spacerace_team_token').read_text().strip()
    return tok


def call(method, path, body=None):
    req = urllib.request.Request(BASE + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={'Authorization': 'Bearer ' + token(), 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.status, json.loads(resp.read() or b'{}')
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b'{}')


def post_actions(key, actions):
    status, out = call('POST', '/v1/company/actions', {'idempotency_key': key, 'actions': actions})
    print(f'POST actions {key}: HTTP {status}')
    print(json.dumps(out, indent=1)[:6000])
    return status, out


def azimuth():
    return math.degrees(math.asin(math.cos(math.radians(DEST_INC)) / math.cos(math.radians(LAT))))


def prepare():
    src = (ROOT / 'programs' / 'ascent_v1.py').read_text()
    actions = [{'kind': 'spot_trade', 'node_id': 'earth', 'commodity': c, 'delta_tonnes': t} for c, t in FUEL.items()]
    actions.append({'kind': 'refuel_assembly', 'assembly_id': ASM,
                    'lox_tonnes': FUEL['lox'], 'lch4_tonnes': FUEL['lch4'], 'lh2_tonnes': FUEL['lh2']})
    actions.append({'kind': 'upload_flight_software', 'name': PROGRAM_NAME, 'phase': 'ascent', 'source': src})
    actions.append({'kind': 'bind_flight_software', 'assembly_id': ASM, 'phase': 'ascent', 'program_id': PROGRAM_NAME})
    return post_actions('ancientscience-first-launch-prepare-v1', actions)


def launch():
    az = round(azimuth(), 2)
    print(f'launch azimuth {az} deg -> {DEST}')
    return post_actions('ancientscience-first-launch-go-v1', [{
        'kind': 'launch_transit', 'assembly_id': ASM, 'destination_node': DEST, 'launch_azimuth_deg': az,
        'weather_override': False}])


if __name__ == '__main__':
    {'prepare': prepare, 'launch': launch}[sys.argv[1] if len(sys.argv) > 1 else 'prepare']()
