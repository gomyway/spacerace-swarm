"""10,000 seeded end-to-end cases for scripts/profit_watch.py's four-resource launch appraisal.

Each case builds a random but well-formed world (tick, four macro sectors, LEO nodes, impacts, leaderboard, our assets),
serves it through a fake client, and runs the real pipeline: snapshot -> evaluate -> History -> appraisals -> valuation
-> report. Checks per case:
  1. only FREE paths, only GET (no metered telemetry/state, never a POST);
  2. the chunked flow model matches an independent per-tick reference (|err| <= max($50, 1 %));
  3. accounting identities: NEV = revenue - repair + equipment - cash; lifter_paid saves exactly LIFTER_FUEL;
  4. bounds: 0 <= P(survive) <= 1, 0 <= equipment <= book, rank within 1..N;
  5. monotonicity: more risk never raises a no-tender flow appraisal; more rival supply never raises revenue (fixed policy);
  6. rare_metals is always reported infeasible; the report is JSON-serializable;
  7. the break-even risk ceiling zeroes the per-tick deploy rule, rises with price, and rises with a tender.
Run: PYTHONPATH=. python3 tests/test_resources_e2e.py   (CASES env var overrides 10000)
"""
import copy
import json
import math
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'scripts'))
import profit_watch as pw  # noqa: E402

CASES = int(os.environ.get('CASES', '10000'))
NODES = ('leo_return', 'leo_freeflyer', 'leo_equatorial', 'sso_polar')


def world(rng):
    tick = rng.randint(0, pw.TICKS_TOTAL)
    sec = lambda base, cap: {'base_price_usd': base, 'demand_capacity': cap,
                             'tick_world_supply': rng.uniform(0, 4) * cap * rng.random()}
    macro = {'orbital_compute': sec(620.0, rng.uniform(60, 140)), 'beamed_energy': sec(480.0, rng.uniform(90, 160)),
             'zero_g_manufacturing': sec(175_000.0, rng.uniform(80, 140)), 'rare_metals': sec(105_000.0, rng.uniform(150, 260))}
    nodes = [{'id': n, 'collision_risk_pct': rng.choice([rng.uniform(0, 100), rng.uniform(8, 45)]),
              'orbital_debris_t': rng.choice([0.0, rng.uniform(0, 4), rng.uniform(0, 80)]),
              'solar_flux': rng.uniform(0.0, 1.05), 'orbital_elements': {'inc_deg': 51.6}} for n in NODES]
    impacts = [{'id': f'imp-{i}', 'node_id': rng.choice(NODES), 'tick': max(0, tick - rng.randint(0, 400))}
               for i in range(rng.randint(0, 6))]
    board = [{'score': {'company_id': f'co-{i}', 'net_economic_value': rng.uniform(0, 5e7),
                        'physical_off_earth_assets_value': rng.choice([0.0, rng.uniform(0, 9e6)])}} for i in range(rng.randint(1, 80))]
    board.append({'score': {'company_id': pw.US, 'net_economic_value': rng.uniform(1e6, 5e6), 'physical_off_earth_assets_value': 121357.0}})
    labels = ['zerog-lifter-1', 'tender-kit-2', 'compute-sat-2', 'beam-kit-pr1']
    assets = {f'asm-{i}': {'assembly_id': f'asm-{i}', 'label': rng.choice(labels),
                           'node_id': rng.choice(('earth_woomera',) + NODES), 'health': rng.choice([None, rng.random()])}
              for i in range(rng.randint(0, 5))}
    return {
        '/v1/catalog': {'tick': tick, 'nodes': nodes, 'recent_impacts': impacts,
                        'macro_economy': {'sectors': macro}},
        '/v1/rfps': {'rfps': [{'id': 'r1', 'bid_deadline_tick': tick + rng.randint(-50, 50), 'payout': 1e5, 'kind': 'x'}]},
        '/v1/p2p/contracts': {'contracts': [{'id': 'c1', 'status': rng.choice(['proposed', 'active']),
                                             'counterparty_id': pw.US, 'payment': rng.uniform(0, 9000)}]},
        '/v1/company/whoami': {'cash_usd': rng.uniform(0, 3e6), 'net_economic_value': board[-1]['score']['net_economic_value'],
                               'physical_off_earth_assets_value': 121357.0, 'stream_latest_seq': rng.randint(0, 9999)},
        '/v1/leaderboard': {'tick': tick, 'leaderboard': board},
        '/v1/company/stream': {'packets': [{'kind': 'telemetry_pulse', 'data': {'assemblies': assets}}]},
    }


class Fake:
    def __init__(self, w):
        self.w, self.calls = w, []

    def request(self, method, path, params=None):
        self.calls.append((method, path))
        return 200, copy.deepcopy(self.w[path])


def reference_flow(sec, units, ours, left, a, lam, w, grow, book, tender):
    """Independent per-tick expectation (the definition the chunked model must reproduce)."""
    k, stow = 0.65 / sec['demand_capacity'], pw.STOW_AT[tender]
    h = alive = 1.0
    rev = repair = 0.0
    for t in range(left):
        if h <= stow + 1e-9:
            break
        q = sec['tick_world_supply'] + grow * t
        pn, po = sec['base_price_usd'] / (1 + k * (q + units)), sec['base_price_usd'] / (1 + k * q)
        rev += alive * a * (pn * units - (po - pn) * ours) * (1 - pw.FEE)
        if tender:
            repair += alive * a * w * book * pw.REPAIR_PARTS_FRAC
        else:
            h -= a * w
        alive *= 1 - a * lam
    return rev, repair


class ResourcesE2E(unittest.TestCase):
    def test_cases(self):
        worst = 0.0
        for i in range(CASES):
            rng = random.Random(i)
            w = world(rng)
            c = Fake(w)
            hist = pw.History()
            snap = None
            for _ in range(rng.randint(1, 3)):  # a few polls, rival supply drifting up
                snap = pw.snapshot(c)
                hist.add(snap)
                w['/v1/catalog']['tick'] = min(pw.TICKS_TOTAL, w['/v1/catalog']['tick'] + rng.randint(1, 40))
                for s in w['/v1/catalog']['macro_economy']['sectors'].values():
                    s['tick_world_supply'] += rng.uniform(0, 5)
            assets = pw.assets_from_stream(c)
            opps = pw.evaluate(snap)
            apps = pw.appraisals(snap, hist, assets)
            rep = pw.report(snap, opps)
            rep['valuation'] = pw.valuation(snap, assets)
            rep['launch_appraisals'] = apps
            json.dumps(rep)
            ctx = f'case {i}'

            # 1. free paths and GET only
            for method, path in c.calls:
                self.assertEqual(method, 'GET', ctx)
                self.assertIn(path, pw.FREE, ctx)

            # 4 + 6. bounds, infeasible rare metals, zero-cost items really cost nothing
            v = rep['valuation']
            self.assertTrue(1 <= v['rank'] <= v['of'], ctx)
            self.assertTrue(any(o['name'] == 'rare_metals' and not o['feasible'] for o in apps), ctx)
            for o in opps:
                if o['zero_cost']:
                    self.assertEqual(o['cost_usd'], 0, ctx)
            for o in apps:
                if not o['feasible']:
                    continue
                self.assertTrue(0.0 <= o['p_survive'] <= 1.0, ctx)
                self.assertGreaterEqual(o['equipment_end_usd'], 0, ctx)

            # 2 + 3. one random flow candidate against the reference, plus identities
            res = rng.choice(('orbital_compute', 'beamed_energy'))
            node = rng.choice(('leo_return', 'leo_freeflyer'))
            tender, ours = rng.random() < 0.5, rng.choice([0.0, rng.uniform(0, 6)])
            r = pw.RESOURCES[res]
            sec = snap['macro'][res]
            left = max(0, pw.TICKS_TOTAL - snap['tick'])
            cap = pw.max_risk(snap, hist, res, node, tender)
            allowed = 0.0 if cap is None else min(pw.WINDOW_RISK, cap)
            a = hist.active_frac(node, prior=0.5 if allowed >= pw.WINDOW_RISK else 0.5 * allowed / pw.WINDOW_RISK, max_risk=allowed)
            lam = hist.hit_rate(node)
            wr = pw.wear(min(snap['nodes'][node].get('collision_risk_pct', 100.0), allowed))
            grow = max(0.0, hist.slope('supply', res))
            book = r['kit'] * pw.APPRAISE
            got = pw._flow(sec, r['units'], ours, left, a, lam, wr, grow, book, tender, pw.CHUNK)
            ref = reference_flow(sec, r['units'], ours, left, a, lam, wr, grow, book, tender)
            for g, e in zip(got[:2], ref):
                err = abs(g - e)
                worst = max(worst, err / max(50.0, abs(e)))
                self.assertLessEqual(err, max(50.0, 0.01 * abs(e)), f'{ctx} {res} {node} tender={tender}: {g} vs {e}')
            exact = pw._flow(sec, r['units'], ours, left, a, lam, wr, grow, book, tender, 1)
            self.assertAlmostEqual(exact[0], ref[0], delta=1e-6 * max(1.0, abs(ref[0])), msg=ctx)

            full = pw.appraise(snap, hist, res, node, False, tender, ours)
            paid = pw.appraise(snap, hist, res, node, True, tender, ours)
            self.assertEqual(full['cash_usd'] - paid['cash_usd'], pw.LIFTER_FUEL, ctx)
            self.assertLessEqual(full['equipment_end_usd'], round(book) + 1, ctx)
            self.assertGreaterEqual(full['nev_delta_usd'], round(book) - full['cash_usd'] - 1, ctx)  # never below stowed
            if not tender:
                self.assertAlmostEqual(full['nev_delta_usd'],
                                       full['revenue_usd'] + full['equipment_end_usd'] - full['cash_usd'], delta=2, msg=ctx)

            # 7. break-even risk ceiling: at the ceiling the per-tick deploy rule is ~0; a higher price never lowers it
            for ten in (False, True):
                cap = pw.max_risk(snap, hist, res, node, ten)
                if cap is not None and 0.0 < cap < 100.0:
                    m = r['units'] * pw.price_after(sec, r['units']) - book * (
                        pw.wear(cap) * (pw.REPAIR_PARTS_FRAC if ten else 1.0) + lam)
                    self.assertLess(abs(m), 0.002 * book + 1.0, ctx)
                richer = copy.deepcopy(snap)
                richer['macro'][res]['tick_world_supply'] *= 0.5
                c2 = pw.max_risk(richer, hist, res, node, ten)
                self.assertTrue(cap is None or (c2 is not None and c2 >= cap), ctx)
                if not ten and cap is not None:
                    self.assertLessEqual(cap, pw.max_risk(snap, hist, res, node, True), ctx)  # repair raises the ceiling

            # 5. monotonicity: riskier node never appraises higher (no tender); more rival supply never adds revenue
            if not tender:
                worse = copy.deepcopy(snap)
                n = worse['nodes'][node]
                n['collision_risk_pct'] = min(100.0, n.get('collision_risk_pct', 0.0) + rng.uniform(1, 30))
                self.assertLessEqual(pw.appraise(worse, hist, res, node, False, False, ours)['nev_delta_usd'],
                                     full['nev_delta_usd'] + 1, ctx)
            # more rival supply never adds revenue at a fixed policy (the adaptive ceiling may legitimately shift it)
            crowded = dict(sec, tick_world_supply=sec['tick_world_supply'] + rng.uniform(1, 50))
            more = pw._flow(crowded, r['units'], ours, left, a, lam, wr, grow, book, tender, pw.CHUNK)
            self.assertLessEqual(more[0], got[0] + 1e-6, ctx)
        print(f'\n{CASES} e2e cases passed; worst chunked-vs-reference relative error {worst:.2e}')


if __name__ == '__main__':
    unittest.main()
