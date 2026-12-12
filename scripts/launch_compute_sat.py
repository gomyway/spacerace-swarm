"""Launch one orbital compute satellite (docs/DESIGN.md section 4 pipeline). DRY-RUN BY DEFAULT.

    python3 scripts/launch_compute_sat.py                          # print the whole plan for sat 2, post nothing
    python3 scripts/launch_compute_sat.py --sat 3 --orbit leo_freeflyer
    python3 scripts/launch_compute_sat.py --step build --post      # LIVE: one step, after typing LAUNCH

Steps, posted one at a time (watch /ws/company/stream action_receipt between steps):
  build     build the Starter Lifter + the packed compute kit (bp-37404)     ~ $181k + $168k
  fuel      spot_trade 414.0/90.2/15.7 t at earth + refuel_assembly          ~ $103k
  software  upload + bind ascent, booster_landing and the site program on the lifter (before it leaves the pad)
  launch    launch_transit with the kit, weather_override false (the server holds safely on scrub)
  deploy    deploy_kit + bind_site_autonomy on the new satellite (same batch, so it never runs without one)

Idempotency keys are fixed per (sat, step): a re-run (even after an edit) can never double-buy or double-launch.
Never reads GET /v1/company/state or /v1/company/telemetry (metered). Standard library only.
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import spacerace  # noqa: E402
from spacerace import client, vehicle, vm_lint, vmcheck  # noqa: E402

HOLD = spacerace.HOLD  # team spending hold (spacerace/__init__.py); tests patch this
STEPS = ['build', 'fuel', 'software', 'launch', 'deploy']
CONFIRM = 'LAUNCH'
ASCENT = 'programs/ascent_v2.py'              # ascent_v1 + 34 t S1 landing reserve (sim: 181.6 x 216.5 km w/ 11.95 t)
BOOSTER = 'programs/booster_landing_v1.py'
SITE = 'programs/compute_site_v1.py'          # flown on compute-sat-1 (health 0.99)
STAND_QUALIFIED = {'programs/ascent_v1.py'}   # paid stand runs (docs/qualification.md)


def key(sat, step):
    return f'ancientscience-compute-sat{sat}-{step}-v1'


def program(rel, entry):
    """(name, source, problems). Missing files and VM errors are problems, never notes."""
    path = os.path.join(ROOT, rel)
    if not os.path.exists(path):
        return os.path.splitext(os.path.basename(rel))[0], None, [f'{rel}: missing']
    with open(path) as f:
        src = f.read()
    errs = [f'{rel}: vmcheck {e}' for e in vmcheck.check(src, entry)]
    errs += [f'{rel}: vm_lint {e}' for e in vm_lint.lint(src, entry)]
    return os.path.splitext(os.path.basename(rel))[0], src, errs


def build_plan(sat=2, orbit='leo_return', ascent=ASCENT, booster=BOOSTER, site=SITE, lifter=None, catalog=None):
    cat = catalog or vehicle.load('v1_catalog.json')
    blockers, warnings = [], []
    lifter = lifter or f'ancientscience-lifter-{sat}'
    kit, sat_label = f'compute-kit-{sat}', f'compute-sat-{sat}'

    opt = vehicle.orbit_option(cat, orbit)
    if not opt['in_corridor']:
        blockers.append(f"azimuth {opt['az']} outside the {vehicle.HOME} corridor")
    if not opt['exact']:
        warnings.append(f"{orbit} is not a direct ascent from {vehicle.HOME}: residual plane change "
                        f"{opt['dv_plane_ms']} m/s and a raise to {opt['alt_km']} km that no ascent program flies")
    pay = vehicle.payload(cat)
    lifter_bp = vehicle.load('starter_lifter.json')
    if pay['mass_t'] > lifter_bp['cargo_capacity_t']:
        blockers.append(f"payload {pay['mass_t']} t > cargo {lifter_bp['cargo_capacity_t']} t")
    fuel = vehicle.propellant_load(lifter_bp)

    progs = {}
    for phase, rel, entry in (('ascent', ascent, 'step'), ('booster_landing', booster, 'step'),
                              ('site', site, 'step_site')):
        name, src, errs = program(rel, entry)
        blockers += errs
        progs[phase] = (name, src or '')
    if ascent not in STAND_QUALIFIED:
        warnings.append(f'{ascent} has no paid stand run; --ascent programs/ascent_v1.py is the qualified one')
    if orbit != 'leo_return':
        warnings.append(f'{orbit} has never been flown')

    uploads = [{'kind': 'upload_flight_software', 'name': progs[p][0], 'phase': p, 'source': progs[p][1]}
               for p in ('ascent', 'booster_landing')]
    uploads.append({'kind': 'upload_site_autonomy', 'name': progs['site'][0], 'source': progs['site'][1]})
    binds = [{'kind': 'bind_flight_software', 'assembly_id': lifter, 'phase': p, 'program_id': progs[p][0]}
             for p in ('ascent', 'booster_landing')]
    binds.append({'kind': 'bind_site_autonomy', 'assembly_id': lifter, 'program_id': progs['site'][0]})
    actions = {
        'build': [{'kind': 'build_assembly', 'blueprint_id': vehicle.LIFTER_BP, 'node_id': vehicle.HOME,
                   'label': lifter},
                  {'kind': 'build_assembly', 'blueprint_id': pay['blueprint_id'], 'node_id': vehicle.HOME,
                   'packed': True, 'label': kit}],
        'fuel': [{'kind': 'spot_trade', 'node_id': 'earth', 'commodity': c, 'delta_tonnes': t} for c, t in fuel.items()]
                + [dict({'kind': 'refuel_assembly', 'assembly_id': lifter}, **{f'{c}_tonnes': t for c, t in fuel.items()})],
        'software': uploads + binds,
        'launch': [{'kind': 'launch_transit', 'assembly_id': lifter, 'destination_node': orbit,
                    'launch_azimuth_deg': opt['az'], 'weather_override': False, 'kits': [kit]}],
        'deploy': [{'kind': 'deploy_kit', 'kit_id': kit, 'label': sat_label},
                   {'kind': 'bind_site_autonomy', 'assembly_id': sat_label, 'program_id': progs['site'][0]}],
    }
    # Site rule (DESIGN.md section 3): nothing leaves the pad unless the lifter's site program is bound first.
    assert STEPS.index('software') < STEPS.index('launch') and binds[-1]['kind'] == 'bind_site_autonomy'
    return {'sat': sat, 'orbit': opt, 'payload': pay, 'fuel_t': fuel, 'blockers': blockers, 'warnings': warnings,
            'steps': [{'name': s, 'key': key(sat, s), 'actions': actions[s]} for s in STEPS]}


def render(plan):
    o = plan['orbit']
    out = [f"=== compute-sat-{plan['sat']} -> {o['node']} (dry-run) ===",
           f"azimuth {o['az']} exact={o['exact']} plane-change {o['dv_plane_ms']} m/s, alt {o['alt_km']} km, "
           f"catalog collision_risk_pct {o['collision_risk_pct']}",
           f"payload {plan['payload']['mass_t']} t, build ${plan['payload']['build_usd']:,}; fuel {plan['fuel_t']}"]
    for s in plan['steps']:
        out.append(f"{s['name']}  key={s['key']}")
        out += ['    ' + json.dumps({k: (f'<{len(v)} B>' if k == 'source' else v) for k, v in a.items()})
                for a in s['actions']]
    out += [f'WARNING {w}' for w in plan['warnings']]
    out += [f'BLOCKER {b}' for b in plan['blockers']] or ['blockers: none']
    return '\n'.join(out)


def post(body):
    """POST /v1/company/actions with the team token (never printed). Same wire format as first_launch.py."""
    req = urllib.request.Request(client.base_url() + '/v1/company/actions', method='POST',
                                 data=json.dumps(body).encode(),
                                 headers={'Authorization': 'Bearer ' + client.load_token(),
                                          'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.status, json.loads(resp.read() or b'{}')
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b'{}')


def main(argv=None, ask=input, poster=post, out=print):
    orbits = '; '.join(f'{k}: {v}' for k, v in vehicle.ORBITS.items())
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--sat', type=int, default=2, help='satellite number, part of every key (compute-sat-1 is live)')
    ap.add_argument('--orbit', choices=sorted(vehicle.ORBITS), default='leo_return', help=orbits)
    ap.add_argument('--ascent', default=ASCENT)
    ap.add_argument('--booster', default=BOOSTER)
    ap.add_argument('--site', default=SITE)
    ap.add_argument('--lifter', help='lifter assembly id from the build receipt (default: its label)')
    ap.add_argument('--step', choices=STEPS, help='the one step to post (required with --post)')
    ap.add_argument('--post', action='store_true', help=f'LIVE: post --step after typing {CONFIRM}')
    a = ap.parse_args(argv)
    plan = build_plan(a.sat, a.orbit, a.ascent, a.booster, a.site, a.lifter)
    out(render(plan))
    if not a.post:
        out('\nDRY-RUN: nothing posted. Live: --step <name> --post, then type ' + CONFIRM)
        return 0
    if HOLD:  # same team hold as scripts/fly.py; lift both together (docs/PLAYBOOK.md, issue #5)
        out('REFUSED: HOLD (Leo, 2026-12-12): no spending until Leo lifts the hold. Nothing posted.')
        return 4
    if not a.step:
        out('REFUSED: --post needs --step (one batch at a time).')
        return 2
    if plan['blockers']:
        out('REFUSED: plan has blockers.')
        return 2
    step = next(s for s in plan['steps'] if s['name'] == a.step)
    try:
        typed = ask(f"\nPost step '{step['name']}' ({len(step['actions'])} actions, key {step['key']}) LIVE? "
                    f"Type {CONFIRM}: ")
    except EOFError:
        typed = ''
    if typed != CONFIRM:
        out('REFUSED: confirmation not typed. Nothing posted.')
        return 3
    if a.step == 'launch':
        sys.path.insert(0, os.path.join(ROOT, 'scripts'))
        import preflight
        if not preflight.run('compute', a.orbit, a.site):
            out('REFUSED: preflight FAILED (docs/LESSONS.md). Nothing posted.')
            return 4
    status, body = poster({'idempotency_key': step['key'], 'actions': step['actions']})
    out(f'POST {step["name"]}: HTTP {status}')
    out(json.dumps(body, indent=1)[:6000])
    ok = status == 200 and isinstance(body, dict) and body.get('ok', True) is not False
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
