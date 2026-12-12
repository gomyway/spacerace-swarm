"""Fly the proven recipe: build a lifter + a packed kit at Woomera, launch to leo_return, deploy, keep it healthy.

Every step was flown live on 2026-12-12 (see docs/PLAYBOOK.md). Run one phase at a time and read its receipts:

    python3 scripts/fly.py status                       # free: cash, our assets, rank (never the metered /state)
    python3 scripts/fly.py build  --kit compute --tag pr  # lifter-<tag> + <kit>-kit-<tag> + fuel   (~$455k compute, ~$400k tender)
    python3 scripts/fly.py launch --tag pr              # refuel, bind programs, launch (holds through weather scrubs)
    python3 scripts/fly.py deploy --tag pr              # after arrival: deploy kit, bind site program, repair
    python3 scripts/fly.py repair                       # tender-1 repairs every one of our assets at leo_return ($0)

Token: SPACERACE_API_TOKEN or ~/.spacerace_team_token (ask Leo; never commit it).
Needs python3 and `pip install -r requirements.txt` (requests, websockets). Works on macOS and Linux.
"""
import argparse
import asyncio
import json
import os
import sys
import time
import uuid

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from spacerace.client import base_url, load_token  # noqa: E402

import requests  # noqa: E402

HOME_PAD = 'earth_woomera'
DEST = 'leo_return'
AZIMUTH = 46.36                     # Woomera -> 51.64 deg plane, flown 3x: ~176 x 205 km
LIFTER_BP = 'bp_starter_lifter_mk1'
ASCENT = 'gnc-37243'                # ascent_v1, stand-qualified (docs/qualification.md)
SITE = 'compute_site_v1d'           # every off-Earth assembly MUST have a site program or it cooks
FUEL = {'lox': 414.0, 'lch4': 90.2, 'lh2': 15.7}   # tank cap 520 t; 522 t is refused
KITS = {                            # blueprint already registered on our company
    'compute': 'bp-37404',          # frame_orbital, compute_cluster, 3 solar, battery, 2 radiator (11.9 t)
    'tender': 'bp-37900',           # frame_orbital, fabricator, 2 solar, radiator, battery (11.2 t): $0 repairs
}
SPARE_T = {'compute': 1.5, 'tender': 2.2}   # lifter carries 13.5 t: fill the rest with structural_parts for tender-1


class Api:
    def __init__(self):
        self.url = base_url()
        self.h = {'Authorization': f'Bearer {load_token()}', 'Content-Type': 'application/json'}

    def get(self, path):
        r = requests.get(self.url + path, headers=self.h, timeout=20)
        r.raise_for_status()
        return r.json()

    def post(self, path, body=None):
        r = requests.post(self.url + path, headers=self.h, json=body or {}, timeout=30)
        r.raise_for_status()
        return r.json()

    def act(self, actions, label):
        """Queue a batch, then wait for one action_receipt per action on the company stream."""
        seq = self.get('/v1/company/whoami').get('stream_latest_seq', 0)
        key = f'ancientscience-{label}-{uuid.uuid4().hex[:8]}'
        print(f'-> {label}: {len(actions)} action(s)')
        self.post('/v1/company/actions', {'idempotency_key': key, 'actions': actions})
        return asyncio.run(self._receipts(len(actions), seq))

    async def _receipts(self, n, after_seq, timeout_s=90):
        import websockets
        ticket = self.post('/v1/company/ws-ticket')['ticket']
        ws_url = self.url.replace('https://', 'wss://').replace('http://', 'ws://')
        out = []
        async with websockets.connect(f'{ws_url}/ws/company/stream?ticket={ticket}&after_seq={after_seq}') as ws:
            end = time.time() + timeout_s
            while len(out) < n and time.time() < end:
                try:
                    p = json.loads(await asyncio.wait_for(ws.recv(), timeout=max(1, end - time.time())))
                except asyncio.TimeoutError:
                    break
                if p.get('kind') == 'action_receipt':
                    d = p['data']
                    print(f"   {'ok ' if d.get('ok') else 'ERR'} {d.get('summary')}")
                    out.append(d)
        return out


def assemblies(api):
    # FREE: newest telemetry_pulse on the company stream ($0); 64 packets so a busy tick of receipts can't hide it. Do NOT use /v1/company/telemetry here: beyond
    # 2 compact pulls per 16 ticks each call is billed (~$300 each, seen live 2026-12-12 from repeated `status`).
    seq = api.get('/v1/company/whoami').get('stream_latest_seq', 0)
    pk = api.get(f'/v1/company/stream?after_seq={max(0, seq - 64)}&limit=200').get('packets') or []
    pulses = [p for p in pk if p.get('kind') == 'telemetry_pulse']
    a = (pulses[-1]['data'].get('assemblies') if pulses else None) or []
    out = []
    for aid, x in (a.items() if isinstance(a, dict) else ((y.get('assembly_id'), y) for y in a)):
        hw = x.get('hardware') or {}
        out.append({'assembly_id': x.get('assembly_id', aid), 'label': x.get('label'),
                    'node_id': x.get('node_id') or x.get('location'), 'health': x.get('health'),
                    'bus_temp_k': x.get('bus_temp_k', hw.get('bus_temp_k')),
                    'power_ratio': x.get('power_ratio', x.get('last_power_ratio'))})
    return out


def cmd_status(api, a):
    w = api.get('/v1/company/whoami')
    print('cash', round(w.get('cash_usd', 0)), 'tick', w.get('tick'))
    lb = api.get('/v1/leaderboard')['leaderboard']
    me = [e for e in lb if e['score']['company_id'] == w.get('company_id')]
    if me:
        print('rank', me[0]['rank'], 'of', len(lb), 'NEV', round(me[0]['score']['net_economic_value']))
    for x in assemblies(api):
        print(' ', x.get('label'), x.get('assembly_id'), x.get('node_id'), 'health', x.get('health'),
              'bus', x.get('bus_temp_k'), 'power', x.get('power_ratio'))


def cmd_build(api, a):
    acts = [{'kind': 'build_assembly', 'blueprint_id': LIFTER_BP, 'node_id': HOME_PAD, 'label': f'lifter-{a.tag}'},
            {'kind': 'build_assembly', 'blueprint_id': KITS[a.kit], 'node_id': HOME_PAD, 'packed': True,
             'label': f'{a.kit}-kit-{a.tag}'}]
    acts += [{'kind': 'spot_trade', 'node_id': 'earth', 'commodity': c, 'delta_tonnes': t} for c, t in FUEL.items()]
    acts += [{'kind': 'spot_trade', 'node_id': 'earth', 'commodity': 'lox', 'delta_tonnes': 3.0}]  # launch top-off reserve
    acts += [{'kind': 'spot_trade', 'node_id': 'earth', 'commodity': 'structural_parts', 'delta_tonnes': SPARE_T[a.kit]}]
    api.act(acts, f'build-{a.tag}')


def cmd_launch(api, a):
    import preflight
    if not preflight.run(a.kit, DEST, SITE):
        sys.exit('preflight FAILED: not launching (docs/LESSONS.md)')
    lifter = f'lifter-{a.tag}'
    api.act([{'kind': 'refuel_assembly', 'assembly_id': lifter,
              'lox_tonnes': FUEL['lox'], 'lch4_tonnes': FUEL['lch4'], 'lh2_tonnes': FUEL['lh2']},
             {'kind': 'bind_flight_software', 'assembly_id': lifter, 'phase': 'ascent', 'program_id': ASCENT},
             {'kind': 'bind_site_autonomy', 'assembly_id': lifter, 'program_id': SITE}], f'fuelbind-{a.tag}')
    for attempt in range(8):
        r = api.act([{'kind': 'launch_transit', 'assembly_id': lifter, 'destination_node': DEST,
                      'launch_azimuth_deg': AZIMUTH, 'kits': [f'{a.kit}-kit-{a.tag}'], 'cargo': {'structural_parts': SPARE_T[a.kit]},
                      'weather_override': False}],
                    f'launch-{a.tag}-{attempt}')
        s = (r[0].get('summary') if r else '') or ''
        if r and r[0].get('ok'):
            print('launched; run `deploy` once the arrival event shows (a few ticks).')
            return
        if 'WEATHER' in s:
            print('weather scrub: holding 12 s (never weather_override: wind shear breaks the ascent)')
            time.sleep(12)
        elif 'insufficient' in s:
            api.act([{'kind': 'spot_trade', 'node_id': 'earth', 'commodity': c, 'delta_tonnes': 2.0}
                     for c in FUEL], f'topoff-{a.tag}-{attempt}')
        else:
            sys.exit(f'launch refused: {s}')
    sys.exit('still scrubbed after 8 tries; run `launch` again later')


def cmd_deploy(api, a):
    api.act([{'kind': 'deploy_kit', 'kit_id': f'{a.kit}-kit-{a.tag}', 'label': f'{a.kit}-{a.tag}'}], f'deploy-{a.tag}')
    api.act([{'kind': 'bind_site_autonomy', 'assembly_id': f'{a.kit}-{a.tag}', 'program_id': SITE}], f'site-{a.tag}')
    cmd_repair(api, a)


def cmd_repair(api, a):
    acts = [{'kind': 'repair_assembly', 'assembly_id': x['assembly_id']} for x in assemblies(api)
            if x.get('node_id') == DEST and 0.05 < (x.get('health') or 0) < 0.97]
    if acts:
        api.act(acts, 'repair')
    else:
        print('nothing at leo_return below 97% health')


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('phase', choices=['status', 'build', 'launch', 'deploy', 'repair'])
    p.add_argument('--kit', choices=sorted(KITS), default='compute')
    p.add_argument('--tag', default='', help='your initials + a number, e.g. pr1 / ac1 (keeps labels unique)')
    a = p.parse_args()
    import spacerace
    if a.phase in ('build', 'launch', 'deploy') and spacerace.HOLD:
        sys.exit('HOLD (Leo, 2026-12-12): no spending. leo_return is a Kessler debris field '
                 '(46 t, 100% collision risk) that destroyed compute-sat-1 and tender-1. Only `status` and '
                 '`repair` run until Leo lifts the hold; see docs/PLAYBOOK.md.')
    if a.phase in ('build', 'launch', 'deploy') and not a.tag:
        p.error('--tag is required for build/launch/deploy (e.g. --tag pr1)')
    {'status': cmd_status, 'build': cmd_build, 'launch': cmd_launch,
     'deploy': cmd_deploy, 'repair': cmd_repair}[a.phase](Api(), a)


if __name__ == '__main__':
    main()
