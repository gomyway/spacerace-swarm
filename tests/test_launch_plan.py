"""scripts/launch_compute_sat.py + spacerace/vehicle.py, fully offline (any socket connect fails the run).

python3 -m unittest discover -s tests -p test_launch_plan.py -v
"""
import importlib.util
import os
import socket
import unittest


def _no_network(*a, **k):
    raise AssertionError('network access attempted')


socket.socket.connect = _no_network
socket.create_connection = _no_network

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location('launch_compute_sat', os.path.join(ROOT, 'scripts', 'launch_compute_sat.py'))
L = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(L)
from spacerace import vehicle  # noqa: E402


class Poster:
    def __init__(self):
        self.bodies = []

    def __call__(self, body):
        self.bodies.append(body)
        return 200, {'ok': True}


def run(argv, typed='LAUNCH', hold=False):
    p, lines = Poster(), []
    L.HOLD = hold  # gate tests run with the team hold lifted; test_hold_refuses checks it
    rc = L.main(argv, ask=lambda _: typed, poster=p, out=lines.append)
    return rc, p.bodies, '\n'.join(lines)


class VehicleTest(unittest.TestCase):
    def test_fuel_is_the_accepted_load_under_the_cap(self):
        self.assertEqual(vehicle.propellant_load(), {'lox': 414.0, 'lch4': 90.2, 'lh2': 15.7})

    def test_payload_fits(self):
        pay = vehicle.payload(vehicle.load('v1_catalog.json'))
        self.assertAlmostEqual(pay['mass_t'], 11.95)
        self.assertEqual(pay['build_usd'], 168350)  # DESIGN.md: packed kit $168,350
        self.assertLessEqual(pay['slots'], pay['slot_capacity'])

    def test_orbits(self):
        cat = vehicle.load('v1_catalog.json')
        ret, ff = vehicle.orbit_option(cat, 'leo_return'), vehicle.orbit_option(cat, 'leo_freeflyer')
        self.assertEqual((ret['az'], ret['exact'], ret['dv_plane_ms']), (46.36, True, 0.0))
        self.assertEqual((ff['az'], ff['exact']), (90.0, False))
        self.assertGreater(ff['dv_plane_ms'], 300)


class PlanTest(unittest.TestCase):
    def test_dry_run_default_posts_nothing(self):
        rc, bodies, text = run([])
        self.assertEqual((rc, bodies), (0, []))
        self.assertIn('DRY-RUN', text)
        self.assertIn('blockers: none', text)

    def test_plan_shape(self):
        plan = L.build_plan()
        self.assertEqual(plan['blockers'], [])
        steps = {s['name']: s for s in plan['steps']}
        sw = steps['software']['actions']
        bound = {(a['kind'], a.get('phase'), a['program_id']) for a in sw if a['kind'].startswith('bind')}
        self.assertEqual(bound, {('bind_flight_software', 'ascent', 'ascent_v2'),
                                 ('bind_flight_software', 'booster_landing', 'booster_landing_v1'),
                                 ('bind_site_autonomy', None, 'compute_site_v1')})
        names = [s['name'] for s in plan['steps']]
        self.assertLess(names.index('software'), names.index('launch'))  # site bound before leaving the pad
        launch = steps['launch']['actions'][0]
        self.assertEqual((launch['launch_azimuth_deg'], launch['weather_override']), (46.36, False))
        dep = steps['deploy']['actions']
        self.assertEqual([a['kind'] for a in dep], ['deploy_kit', 'bind_site_autonomy'])
        self.assertTrue(all(len(s['actions']) <= 64 for s in plan['steps']))
        for s in plan['steps']:
            for a in s['actions']:
                self.assertNotIn('/v1/company/state', str(a))

    def test_keys_fixed_per_sat_and_step(self):
        k2 = [s['key'] for s in L.build_plan(sat=2)['steps']]
        self.assertEqual(k2, [s['key'] for s in L.build_plan(sat=2, orbit='leo_freeflyer')['steps']])
        self.assertEqual(len(set(k2)), len(k2))
        self.assertTrue(set(k2).isdisjoint(s['key'] for s in L.build_plan(sat=3)['steps']))

    def test_missing_program_blocks(self):
        plan = L.build_plan(booster='programs/does_not_exist.py')
        self.assertIn('programs/does_not_exist.py: missing', plan['blockers'])
        rc, bodies, text = run(['--booster', 'programs/does_not_exist.py', '--step', 'build', '--post'])
        self.assertEqual((rc, bodies), (2, []))

    def test_freeflyer_warns(self):
        plan = L.build_plan(orbit='leo_freeflyer')
        self.assertEqual(plan['orbit']['az'], 90.0)
        self.assertTrue(any('not a direct ascent' in w for w in plan['warnings']))

    def test_hold_refuses(self):
        self.assertEqual(run(['--step', 'fuel', '--post'], hold=True)[:2], (4, []))

    def test_post_gates(self):
        self.assertEqual(run(['--post'])[:2], (2, []))                                  # no --step
        self.assertEqual(run(['--step', 'fuel', '--post'], typed='launch')[:2], (3, []))  # exact phrase only
        self.assertEqual(run(['--step', 'fuel'])[:2], (0, []))                          # no --post
        rc, bodies, _ = run(['--step', 'fuel', '--post'])
        self.assertEqual(rc, 0)
        self.assertEqual(len(bodies), 1)
        self.assertEqual(bodies[0]['idempotency_key'], 'ancientscience-compute-sat2-fuel-v1')
        self.assertEqual(bodies[0]['actions'][-1]['kind'], 'refuel_assembly')

    def test_eof_on_confirm_refuses(self):
        def eof(_):
            raise EOFError
        bodies = Poster()
        L.HOLD = False
        self.assertEqual(L.main(['--step', 'launch', '--post'], ask=eof, poster=bodies, out=lambda *_: None), 3)
        self.assertEqual(bodies.bodies, [])


if __name__ == '__main__':
    unittest.main()
