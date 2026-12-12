"""FakeWorld: an offline, evolving Space Race for driving scripts/autopilot.main() end to end. Stdlib only.

The world serves the FREE reads the autopilot consumes (catalog, rfps, contracts, whoami, leaderboard, stream,
orderbook) through FakeClient.request, and a fake subprocess (run/Popen) that records mission commands and mutates
the world (launches cost cash, deploy assets; guard_v2 children are tracked). Every check the env enforces is a
violation string in world.violations, so autopilot's own `except Exception` cannot swallow it.
"""
import json
import os
import random
import statistics
import subprocess as _real_sp

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
FREE_PATHS = {'/v1/catalog', '/v1/rfps', '/v1/p2p/contracts', '/v1/company/whoami', '/v1/leaderboard',
              '/v1/company/stream', '/v1/market/orderbook', '/v1/market/macro', '/v1/p2p/listings'}
SCORE_TICK = 10_080
CASH_FLOOR = 1_500_000
LAUNCH_COST = {'tender': 291_000, 'beamed_energy': 0}   # beam kit, lifter and fuel already paid (autopilot LEO_SPEND)
NODES = ('leo_return', 'leo_freeflyer', 'leo_equatorial', 'sso_polar')
BEAM_MWH_PER_TICK = 2.86
BEAM_BOOK = 184_730 * 1.10
TENDER_BOOK = 150_000

with open(os.path.join(ROOT, 'fixtures', 'v1_catalog.json')) as _f:
    _CAT = json.load(_f)
_BASE_NODES = {n['id']: n for n in _CAT['nodes']} if isinstance(_CAT['nodes'], list) else _CAT['nodes']
_SECTORS = _CAT['macro_economy']['sectors']


class FakeChild:
    def __init__(self, cmd):
        self.cmd, self.code = cmd, None

    def poll(self):
        return self.code

    def terminate(self):
        self.code = -15

    def kill(self):
        self.code = -9

    def wait(self, timeout=None):
        return self.code


class FakeWorld:
    def __init__(self, seed, start_tick=None, cash=None, hold=False, stop_spans=()):
        self.rng = random.Random(seed)
        r = self.rng
        self.tick = start_tick if start_tick is not None else r.randint(5191, 8200)
        self.cash = cash if cash is not None else r.uniform(1.55e6, 2.8e6)
        self.hold, self.stop_spans = hold, list(stop_spans)   # [(from_tick, to_tick)] data/STOP exists
        self.risk = {n: r.uniform(5, 60) for n in NODES}
        self.debris = {n: r.uniform(0, 3) for n in NODES}
        self.supply = r.uniform(0, 30)            # rival MWh/tick into beamed_energy
        self.supply_growth = r.uniform(0.0, 0.05)
        self.impacts, self.hist = [], []          # hist: (tick, leo_return risk, debris)
        self.assets = [{'label': 'zerog-lifter-1', 'node_id': 'earth_woomera', 'health': 1.0},
                       {'label': 'beam-kit-lb1', 'node_id': 'earth_woomera', 'health': 1.0}]
        self.calls, self.commands, self.children = [], [], []
        self.fired_ok = {}                        # step -> count of successful mission runs
        self.violations, self.launches, self.beam_dead = [], [], False
        self.stop_path = None

    # ---- world dynamics ------------------------------------------------------------------------------------------
    def price(self):
        sec = _SECTORS['beamed_energy']
        ours = BEAM_MWH_PER_TICK if self.beam_active() else 0.0
        return sec['base_price_usd'] / (1.0 + 0.65 * (self.supply + ours) / sec['demand_capacity'])

    def guard(self):
        live = [c for c in self.children if c.poll() is None]
        return live[-1] if live else None

    def beam_active(self):
        g = self.guard()
        if self.beam_dead or g is None or '--allow-deploy' not in g.cmd:
            return False
        if not any(a['label'] == 'beam-lb1' and a['node_id'] == 'leo_return' for a in self.assets):
            return False
        floor = float(g.cmd[g.cmd.index('--price-floor') + 1].split('=')[1])
        sec = _SECTORS['beamed_energy']
        p = sec['base_price_usd'] / (1.0 + 0.65 * self.supply / sec['demand_capacity'])
        return p >= floor and self.risk['leo_return'] <= 45 and self.debris['leo_return'] <= 4

    def advance(self, n=1):
        r = self.rng
        for _ in range(n):
            self.tick += 1
            for nd in NODES:   # mean-reverting random walks, cascades, impacts
                self.risk[nd] = min(100.0, max(0.0, self.risk[nd] + r.gauss(0, 2.5) + 0.02 * (25 - self.risk[nd])))
                self.debris[nd] = max(0.0, self.debris[nd] * 0.995 + r.gauss(0, 0.08))
                if r.random() < 1 / 400:                       # cascade
                    self.debris[nd] += r.uniform(3, 9)
                    self.risk[nd] = min(100.0, self.risk[nd] + r.uniform(20, 50))
                    self.impacts.append({'id': f'imp-{self.tick}-{nd}', 'node_id': nd, 'tick': self.tick})
            self.impacts = [i for i in self.impacts if self.tick - i['tick'] <= 50]
            self.supply = max(0.0, self.supply + self.supply_growth + r.gauss(0, 0.3))
            active = self.beam_active()
            if active:
                self.cash += BEAM_MWH_PER_TICK * self.price() * 0.995
                hit = any(i['node_id'] == 'leo_return' and i['tick'] == self.tick for i in self.impacts)
                if hit and r.random() < 0.2:
                    self.beam_dead = True
            for a in self.assets:
                if a['node_id'] == 'leo_return':
                    a['health'] = max(0.0, a['health'] - (0.0003 if self.tender_up() else 0.002) * active)

    def tender_up(self):
        return any(a['label'].startswith('tender') and a['node_id'] == 'leo_return' for a in self.assets)

    def _record(self):
        self.hist.append((self.tick, self.risk['leo_return'], self.debris['leo_return']))
        self.hist = self.hist[-40:]   # the autopilot's own reads: window invariants judge what it saw

    def stopped(self):
        return any(a <= self.tick < b for a, b in self.stop_spans)

    def nev(self):
        eq = sum((BEAM_BOOK * (0.05 if self.beam_dead else a['health'])) if a['label'] == 'beam-lb1' else
                 TENDER_BOOK * a['health'] if a['label'].startswith('tender') else 0.0 for a in self.assets)
        return self.cash + eq + (121_000 if any(a['label'] == 'beam-kit-lb1' for a in self.assets) else 0)

    # ---- free reads ----------------------------------------------------------------------------------------------
    def request(self, method, path, params=None):
        self.calls.append(path)
        if method != 'GET' or path not in FREE_PATHS:
            self.violations.append(f'tick {self.tick}: metered/non-GET call {method} {path}')
            return 403, {}
        if path == '/v1/catalog':
            self._record()
            nodes = []
            for nid, n in _BASE_NODES.items():
                n = dict(n)
                if nid in NODES:
                    n.update(collision_risk_pct=round(self.risk[nid], 2), orbital_debris_t=round(self.debris[nid], 2))
                nodes.append(n)
            sectors = dict(_SECTORS, beamed_energy=dict(_SECTORS['beamed_energy'], tick_world_supply=self.supply,
                                                        clearing_price_usd=self.price()))
            return 200, {'tick': self.tick, 'nodes': nodes, 'macro_economy': {'sectors': sectors},
                         'recent_impacts': list(self.impacts)}
        if path == '/v1/company/whoami':
            return 200, {'cash_usd': self.cash, 'net_economic_value': self.nev(), 'stream_latest_seq': self.tick,
                         'physical_off_earth_assets_value': self.nev() - self.cash}
        if path == '/v1/company/stream':
            return 200, {'packets': [{'kind': 'telemetry_pulse', 'data': {'assemblies': [dict(a) for a in self.assets]}}]}
        if path == '/v1/leaderboard':
            return 200, {'leaderboard': [{'score': {'company_id': 'co-36906', 'net_economic_value': self.nev()}},
                                         {'score': {'company_id': 'co-rival', 'net_economic_value': 3e6,
                                                    'physical_off_earth_assets_value': 1e5}}]}
        return 200, {'rfps': [], 'contracts': [], 'orders': [], 'listings': [], 'sectors': _SECTORS}

    # ---- fake subprocess -----------------------------------------------------------------------------------------
    def window_ok(self):
        rows = self.hist[-10:]
        med = statistics.median(rk for _, rk, _ in rows)
        recent = [d for t, _, d in self.hist if self.tick - t <= 20]
        jump = any(b - a >= 3.0 for a, b in zip(recent, recent[1:]))
        return med <= 50.0 and max(d for _, _, d in rows) <= 4.0 and not jump

    def run(self, cmd, cwd=None, capture_output=False, text=False, timeout=None, **kw):
        self.commands.append((self.tick, list(cmd)))
        script = cmd[1] if len(cmd) > 1 else ''
        step = 'tender' if 'tender_mission' in script else 'beamed_energy' if 'fly.py' in script else None
        if step is None:
            self.violations.append(f'tick {self.tick}: unexpected command {cmd}')
            return _real_sp.CompletedProcess(cmd, 1, '', 'unknown')
        if self.hold:
            self.violations.append(f'tick {self.tick}: paid command under HOLD: {cmd}')
        if self.stop_path and os.path.exists(self.stop_path) or self.stopped():
            self.violations.append(f'tick {self.tick}: paid command while data/STOP: {cmd}')
        if not self.window_ok():
            self.violations.append(f'tick {self.tick}: launch outside the window: {cmd}')
        if SCORE_TICK - self.tick < 2500:
            self.violations.append(f'tick {self.tick}: launch with {SCORE_TICK - self.tick} ticks left: {cmd}')
        if step == 'beamed_energy' and '--site-id' not in cmd:
            self.violations.append(f'tick {self.tick}: beam launch without --site-id')
        if self.rng.random() < 0.15:   # the script's own preflight refuses: nothing leaves the pad
            return _real_sp.CompletedProcess(cmd, 1, '', 'preflight FAILED: weather')
        self.cash -= LAUNCH_COST[step]
        if self.cash < CASH_FLOOR:
            self.violations.append(f'tick {self.tick}: cash ${self.cash:,.0f} < floor after {step}')
        self.fired_ok[step] = self.fired_ok.get(step, 0) + 1
        if self.fired_ok[step] > 1:
            self.violations.append(f'tick {self.tick}: {step} fired twice')
        self.launches.append((self.tick, step))
        if step == 'beamed_energy':
            self.assets = [a for a in self.assets if a['label'] != 'beam-kit-lb1']
            self.assets.append({'label': 'beam-lb1', 'node_id': 'leo_return', 'health': 1.0})
        else:
            self.assets.append({'label': 'tender-kit-2', 'node_id': 'leo_return', 'health': 1.0})
        return _real_sp.CompletedProcess(cmd, 0, 'ok', '')

    def popen(self, cmd, cwd=None, **kw):
        if 'guard_v2.py' not in ' '.join(cmd):
            self.violations.append(f'tick {self.tick}: unexpected Popen {cmd}')
        c = FakeChild(list(cmd))
        self.children.append(c)
        return c

    def subprocess_module(self):
        """Stands in for autopilot's `subprocess` module."""
        w = self

        class SP:
            run = staticmethod(w.run)
            Popen = staticmethod(w.popen)
            TimeoutExpired = _real_sp.TimeoutExpired
            SubprocessError = _real_sp.SubprocessError
            CompletedProcess = _real_sp.CompletedProcess
        return SP
