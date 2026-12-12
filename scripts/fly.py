"""Fly the proven recipe: build a lifter + a packed kit at Woomera, launch to leo_return, deploy, keep it healthy.

Every step was flown live on 2026-12-12 (see docs/PLAYBOOK.md). Run one phase at a time and read its receipts:

    python3 scripts/fly.py status                       # free: cash, our assets, rank (never the metered /state)
    python3 scripts/fly.py build  --kit compute --tag pr  # lifter-<tag> + <kit>-kit-<tag> + fuel   (~$455k compute, ~$400k tender)
    python3 scripts/fly.py launch --tag pr --site-id edge-N   # refuel, bind programs, launch (holds through weather scrubs)
    python3 scripts/fly.py deploy --tag pr --site-id edge-N   # after arrival: deploy kit, bind site program, repair
    python3 scripts/fly.py stow   --tag pr                    # after arrival: repack the spent lifter (keeps its NEV); scraps it only if the repack is refused

--site-id is the edge-* id that upload_site_autonomy returned for the site program ($0 to upload). The server binds by
that id, not by the program name, so launch and deploy refuse to send without it.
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
DEST = 'leo_return'                 # the default --dest
# Launch azimuth per node from Woomera (lat -30.955): cos(inc) = cos(lat) * sin(az), docs/server/physics.md s2.
#   leo_return    inc 51.64 -> 46.36, flown 3x: ~176 x 205 km, no plane change.
#   leo_freeflyer inc 28.5 is below the pad latitude, so due east is the closest plane: inc 30.955, a 2.455 deg
#                 plane change (325 m/s by the server formula; with the raise to 560 km ~443 m/s). Twin at az 90,
#                 13.45 t, 20 seeds: 20/20 SECO with >= 1,736 m/s left on stage 2. NEVER FLOWN: how the server
#                 charges that penalty is not in the docs.
AZIMUTH_BY_DEST = {'leo_return': 46.36, 'leo_freeflyer': 90.0}
AZIMUTH = AZIMUTH_BY_DEST[DEST]


def dest_of(a):
    return getattr(a, 'dest', '') or DEST
LIFTER_BP = 'bp_starter_lifter_mk1'
ASCENT = 'gnc-37243'                # ascent_v1, stand-qualified (docs/qualification.md)
SITE = 'compute_site_v1d'           # every off-Earth assembly MUST have a site program or it cooks
FUEL = {'lox': 414.0, 'lch4': 90.2, 'lh2': 15.7}   # tank cap 520 t; 522 t is refused
KITS = {                            # blueprint already registered on our company
    'compute': 'bp-37404',          # frame_orbital, compute_cluster, 3 solar, battery, 2 radiator (11.9 t)
    'tender': 'bp-37900',           # frame_orbital, fabricator, 2 solar, radiator, battery (11.2 t): $0 repairs
    'beam': 'bp-39495',             # frame_orbital, 2 solar_power_transmitter, 2 radiator, 1 solar_array (13.45 t)
    # bp-39495 was refused (tick 5191: vacuum_only). One transmitter builds on Earth; its id comes from the env once a
    # human registers it ($0). The 420 kW power_gen of the transmitter is beam output, not bus power: the solar_array
    # carries the 17.5 kW bus (frame 4 + SPT 12 + radiator 1.5). 8.65 t, $126k import (~$115k at Woomera x0.91).
    'beam1': os.environ.get('SR_BEAM1_BP', 'UNREGISTERED'),
}
BEAM1_MODULES = ['frame_orbital', 'solar_power_transmitter', 'radiator', 'solar_array']  # no electric/nuclear, no solar_area_m2
SPARE_T = {'compute': 1.5, 'tender': 2.2, 'beam': 0.0, 'beam1': 0.0}   # lifter carries 13.5 t: fill the rest with structural_parts for tender-1


SITE_BY_KIT = {'beam': 'beam_site_v1b', 'beam1': 'beam_site_v1b'}  # v1b passed kessler_debris, orbital_conjunction, high_heat on the real stand (691276f)


def site_for(kit):
    return SITE_BY_KIT.get(kit, SITE)


NO_SITE_ID = 'edge-? (pass --site-id)'


def site_id_of(a):
    """What bind_site_autonomy must carry: the edge-* id upload_site_autonomy returned. The server does not bind by name."""
    sid = (getattr(a, 'site_id', '') or '').strip()
    return sid if sid.startswith('edge-') else NO_SITE_ID


def lifter_of(a):
    return a.lifter or f'lifter-{a.tag}'


class Api:
    def __init__(self, dry=False):
        self.dry = dry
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
        if self.dry:
            print(f'DRY RUN {label}: nothing sent')
            for x in actions:
                print('   ' + json.dumps(x))
            return [{'ok': True, 'summary': 'dry run'} for _ in actions]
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
    if KITS[a.kit] == 'UNREGISTERED':
        sys.exit(f'{a.kit}: register the one-transmitter blueprint first ($0, needs a human), then set SR_BEAM1_BP')
    kit = {'kind': 'build_assembly', 'blueprint_id': KITS[a.kit], 'node_id': HOME_PAD, 'packed': True,
           'label': f'{a.kit}-kit-{a.tag}'}
    if a.lifter:   # reuse a lifter already on the pad with its fuel already in stock: build the kit only
        acts = [kit]
    else:
        acts = [{'kind': 'build_assembly', 'blueprint_id': LIFTER_BP, 'node_id': HOME_PAD, 'label': f'lifter-{a.tag}'}, kit]
        acts += [{'kind': 'spot_trade', 'node_id': 'earth', 'commodity': c, 'delta_tonnes': t} for c, t in FUEL.items()]
        acts += [{'kind': 'spot_trade', 'node_id': 'earth', 'commodity': 'lox', 'delta_tonnes': 3.0}]  # launch top-off reserve
    if SPARE_T[a.kit] > 0:
        acts += [{'kind': 'spot_trade', 'node_id': 'earth', 'commodity': 'structural_parts', 'delta_tonnes': SPARE_T[a.kit]}]
    api.act(acts, f'build-{a.tag}')


def cmd_refuel(api, a):
    # Load the lifter's tanks on the pad ahead of the window ($0 from Woomera stock): a refused receipt means the fuel
    # is not in stock and must be bought first. Then `launch --no-refuel` (top up by hand if boil-off shows in the pulse).
    lifter = lifter_of(a)
    r = api.act([{'kind': 'refuel_assembly', 'assembly_id': lifter,
                  'lox_tonnes': FUEL['lox'], 'lch4_tonnes': FUEL['lch4'], 'lh2_tonnes': FUEL['lh2']}], f'refuel-{a.tag}')
    if not (r and r[0].get('ok')):
        sys.exit(f'refuel NOT confirmed ({(r or [{}])[0].get("summary", "receipt missing")}): fuel is probably not in '
                 'Woomera stock. Post it on issue #5 before buying any.')
    print(f'{lifter} fuelled; launch later with --no-refuel')


def cmd_launch(api, a):
    import preflight
    site = getattr(a, 'site', '') or site_for(a.kit)
    ok = preflight.run(a.kit, dest_of(a), site, reads=1 if api.dry else preflight.RISK_READS)
    if not ok and not api.dry:
        sys.exit('preflight FAILED: not launching (docs/LESSONS.md)')
    lifter = lifter_of(a)
    prep = [{'kind': 'refuel_assembly', 'assembly_id': lifter,
             'lox_tonnes': FUEL['lox'], 'lch4_tonnes': FUEL['lch4'], 'lh2_tonnes': FUEL['lh2']},
            {'kind': 'bind_flight_software', 'assembly_id': lifter, 'phase': 'ascent', 'program_id': ASCENT},
            {'kind': 'bind_site_autonomy', 'assembly_id': lifter, 'program_id': site_id_of(a)}]
    if getattr(a, 'no_refuel', False):   # rerun after a refused bind: the tanks are already full
        prep = prep[1:]
    r = api.act(prep, f'fuelbind-{a.tag}')
    # Every one of these must come back ok BEFORE launch_transit: a lifter without a site program cooked at tick ~890
    # (~$290k), and one without fuel or an ascent program is lost on the way up. A missing receipt counts as refused.
    bad = [x.get('summary') for x in r or [] if not x.get('ok')]
    if bad or len(r or []) < len(prep):
        sys.exit(f'fuelbind not confirmed ({bad or "receipt missing"}): NOT launching. Fix it and rerun `launch` '
                 '(add --no-refuel if the refuel receipt above was ok).')
    for attempt in range(8):
        launch = {'kind': 'launch_transit', 'assembly_id': lifter, 'destination_node': dest_of(a),
                  'launch_azimuth_deg': AZIMUTH_BY_DEST[dest_of(a)], 'kits': [f'{a.kit}-kit-{a.tag}'], 'weather_override': False}
        if SPARE_T[a.kit] > 0:   # the 13.45 t beam kit leaves no room for spares
            launch['cargo'] = {'structural_parts': SPARE_T[a.kit]}
        r = api.act([launch], f'launch-{a.tag}-{attempt}')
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
    # One batch: unpack and bind together, so the satellite never spends a tick without a site program.
    label = f'{a.kit}-{a.tag}'
    r = api.act([{'kind': 'deploy_kit', 'kit_id': f'{a.kit}-kit-{a.tag}', 'label': label},
                 {'kind': 'bind_site_autonomy', 'assembly_id': label, 'program_id': site_id_of(a)}],
                f'deploy-{a.tag}')
    # The docs give bind_site_autonomy an asm-* id only (a label is documented for deploy_kit, not for the bind), so
    # bind again by the id the deploy returned: $0, and the satellite is not left without a site program if the
    # same-batch bind by label was refused.
    asm = next((x.get('created_id') for x in r or [] if str(x.get('created_id') or '').startswith('asm-')), None)
    if api.dry:
        asm = asm or '<asm-* id from the deploy receipt>'
    else:
        asm = asm or next((x['assembly_id'] for x in assemblies(api) if x.get('label') == label), None)
    if not asm:
        sys.exit(f'deployed {label} but found no asm-* id: bind_site_autonomy it by hand NOW (program_id {site_id_of(a)})')
    api.act([{'kind': 'bind_site_autonomy', 'assembly_id': asm, 'program_id': site_id_of(a)}], f'bind-{a.tag}')
    if not api.dry:
        cmd_repair(api, a)


def cmd_stow(api, a):
    # After arrival, once the kit is off the lifter: repack the spent lifter into a stowed kit. It keeps its value in
    # NEV (~$220k) and a kit cannot wreck and shatter into debris. Only if the repack is refused, scrap it: a lifter
    # must never sit idle in orbit. Same as tender_mission.py's stow step.
    lifter = lifter_of(a)
    r = api.act([{'kind': 'repack_assembly', 'assembly_id': lifter}], f'stow-{a.tag}')
    if r and r[0].get('ok'):
        print(f'{lifter} repacked: it is a stowed kit at the node now.')
        return
    print(f"repack refused ({(r[0].get('summary') if r else 'receipt missing')}); scrapping {lifter} instead")
    r = api.act([{'kind': 'scrap_assembly', 'assembly_id': lifter}], f'stow-scrap-{a.tag}')
    if not (r and r[0].get('ok')):
        sys.exit(f'repack and scrap both refused: {lifter} is idle in orbit. Stow or scrap it by hand NOW.')


def cmd_scrap(api, a):
    # A spent lifter left in orbit becomes a wreck and then debris; scrap it as soon as the kit is off it.
    api.act([{'kind': 'scrap_assembly', 'assembly_id': lifter_of(a)}], f'scrap-{a.tag}')


def cmd_repair(api, a):
    acts = [{'kind': 'repair_assembly', 'assembly_id': x['assembly_id']} for x in assemblies(api)
            if x.get('node_id') == dest_of(a) and 0.05 < (x.get('health') or 0) < 0.97]
    if acts:
        api.act(acts, 'repair')
    else:
        print(f'nothing at {dest_of(a)} below 97% health')


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('phase', choices=['status', 'build', 'refuel', 'launch', 'deploy', 'stow', 'scrap', 'repair'])
    p.add_argument('--kit', choices=sorted(KITS), default='compute')
    p.add_argument('--tag', default='', help='your initials + a number, e.g. pr1 / ac1 (keeps labels unique)')
    p.add_argument('--lifter', default='', help='label of a lifter already on the pad (e.g. zerog-lifter-1): build the kit only')
    p.add_argument('--dry', action='store_true', help='print every batch and send nothing')
    p.add_argument('--dest', choices=sorted(AZIMUTH_BY_DEST), default=DEST,
                   help='orbit node for launch (sets the azimuth: %s) and repair' % AZIMUTH_BY_DEST)
    p.add_argument('--site', default='', help='site program NAME for the preflight (default: by kit, see SITE_BY_KIT)')
    p.add_argument('--site-id', default='', help='the edge-* id upload_site_autonomy returned for that program ($0): '
                   'the server binds by this id, not by the name; launch and deploy refuse to send without it')
    p.add_argument('--no-refuel', action='store_true', help='launch: skip refuel_assembly (rerun after the refuel '
                   'receipt was ok and a bind was refused)')
    a = p.parse_args(argv)
    import spacerace
    if a.phase in ('build', 'refuel', 'launch', 'deploy', 'stow', 'scrap') and spacerace.HOLD and not a.dry:
        sys.exit('HOLD (Leo, 2026-12-12): no spending. leo_return is a Kessler debris field '
                 '(46 t, 100% collision risk) that destroyed compute-sat-1 and tender-1. Only `status` and '
                 '`repair` run until Leo lifts the hold; see docs/PLAYBOOK.md.')
    if a.phase in ('launch', 'deploy') and not a.dry and site_id_of(a) == NO_SITE_ID:
        sys.exit('launch/deploy need --site-id edge-*: upload_site_autonomy the site program ($0) and pass the id it '
                 'returns (the server binds by id, not by name). Nothing sent.')
    if a.phase in ('build', 'refuel', 'launch', 'deploy', 'stow', 'scrap') and not a.tag:
        p.error('--tag is required for build/launch/deploy/stow/scrap (e.g. --tag pr1)')
    {'status': cmd_status, 'build': cmd_build, 'launch': cmd_launch,
     'deploy': cmd_deploy, 'refuel': cmd_refuel, 'stow': cmd_stow, 'scrap': cmd_scrap, 'repair': cmd_repair}[a.phase](Api(dry=a.dry), a)


if __name__ == '__main__':
    main()
