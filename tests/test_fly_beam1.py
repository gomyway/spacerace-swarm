"""beam1 kit: one-transmitter station that builds on Earth (offline, fixtures/v1_catalog.json)."""
import json
import os
import sys
import types
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
sys.path.insert(0, os.path.join(ROOT, 'scripts'))
import fly  # noqa: E402

CAT = {m['kind']: m for m in json.load(open(os.path.join(ROOT, 'fixtures', 'v1_catalog.json')))['modules']}


def total(field, mods=fly.BEAM1_MODULES):
    return sum(CAT[k][field] for k in mods)


class Beam1Test(unittest.TestCase):
    def test_spec(self):
        self.assertAlmostEqual(total('mass_t'), 8.65)
        self.assertLessEqual(total('mass_t'), 13.5)                    # lifter payload
        self.assertEqual(total('import_cost'), 126000)
        self.assertLess(total('heat_gen_kw'), total('heat_reject_kw'))  # 75 vs 222 kW
        self.assertLessEqual(len(fly.BEAM1_MODULES) - 1, CAT['frame_orbital']['slot_capacity'])

    def test_bus_power_closes_only_with_solar_array(self):
        draw = total('power_draw_kw')                                   # 17.5 kW
        bus_gen = lambda mods: sum(CAT[k]['power_gen_kw'] for k in mods if k != 'solar_power_transmitter')
        self.assertGreaterEqual(bus_gen(fly.BEAM1_MODULES), draw)
        self.assertEqual(bus_gen([k for k in fly.BEAM1_MODULES if k != 'solar_array']), 0)

    def test_not_vacuum_only(self):
        self.assertEqual(fly.BEAM1_MODULES.count('solar_power_transmitter'), 1)
        for k in fly.BEAM1_MODULES:
            self.assertNotRegex(k, 'nuclear|ion_|ntp|shipyard|power_beamer')
        # one 120 kW ROSA; 300 m2 holds ~2 ROSA-class arrays, bp-39495's 2 SPT pushed it over
        self.assertEqual(fly.BEAM1_MODULES.count('solar_array'), 1)
        self.assertEqual(CAT['solar_power_transmitter']['fab_rare_t'] > 0, True)  # note: needs rare at fab, not refined_rare

    def test_unregistered_refused(self):
        if fly.KITS['beam1'] != 'UNREGISTERED':
            self.skipTest('SR_BEAM1_BP set')
        sent = []
        api = types.SimpleNamespace(act=lambda acts, label: sent.append(acts))
        a = types.SimpleNamespace(kit='beam1', tag='t', lifter='')
        with self.assertRaises(SystemExit) as e:
            fly.cmd_build(api, a)
        self.assertIn('register the one-transmitter blueprint first ($0, needs a human)', str(e.exception))
        self.assertEqual(sent, [])


if __name__ == '__main__':
    unittest.main()
