"""Judge-facing READ-ONLY status server: live operations as JSON, one HTML page, and JSON-lines logs.

    python3 -m spacerace.status_server                       # live, http://127.0.0.1:8787/  (--host 0.0.0.0 to share)
    python3 -m spacerace.status_server --fixture fixtures/stream-sample.jsonl   # offline replay, no network

    GET /status   one JSON document: tick, cash, NEV, rank, our assemblies (node / health / state), market prices for
                  orbital_compute and beamed_energy, leo_return / leo_freeflyer risk + debris, the last 50 action
                  receipts and events, and the preflight results for the pending launches (beam satellite, then tender)
    GET /         the same JSON as one small HTML page (auto-refresh 10 s)
    GET /logs     newline-delimited JSON of receipts and events (?n=200), also appended to logs/ops.jsonl, plus our
                  own lines: a `snapshot` every minute and a `gate` line when a watched orbit crosses the launch gate

The decisions of scripts/guard_v2.py (data/guard/log.jsonl, one JSON line each) are tailed from disk and shown on
the page, in /status (`guard`) and in /logs. So are the proposals of spacerace/live.py (data/strategist/proposals.jsonl,
`strategist` in /status): suggestions with status "proposed" that a human approves on issue #5, never actions.

It only ever READS, and only the free endpoints: the company stream, whoami, the leaderboard, /v1/market/macro and the
public catalog. It never calls the metered /v1/company/state or /telemetry and has no code path that POSTs an action.
Every non-GET request is answered 405. The team token is never placed in any response or log line.
Standard library only (the HTTP client is spacerace.client.Client).
"""
import argparse
import html
import json
import os
import sys
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
PORT = 8787
KEEP = 50                    # receipts and events shown in /status
LOG_KEEP = 2000              # lines kept in memory for /logs
OPS_LOG = os.path.join('logs', 'ops.jsonl')
GUARD_LOG = os.path.join(ROOT, 'data', 'guard', 'log.jsonl')   # scripts/guard_v2.py writes one decision per line
GUARD_KEEP = 30
STRATEGIST_LOG = os.path.join(ROOT, 'data', 'strategist', 'proposals.jsonl')   # spacerace/live.py: proposals only
STRATEGIST_KEEP = 9          # three rounds of up to three proposals
WATCH_NODES = ('leo_return', 'leo_freeflyer')
SECTORS = ('orbital_compute', 'beamed_energy')
LOGGED_KINDS = ('action_receipt', 'event', 'command_queued')
# Pending launches (issue #5, Leo 21:15Z): the beam satellite on the paid lifter, then the tender on a second one.
PENDING = [{'kit': 'beam', 'dest': 'leo_return', 'site': 'beam_site_v1b', 'lifter': 'zerog-lifter-1'},
           {'kit': 'tender', 'dest': 'leo_return', 'site': 'compute_site_v2', 'lifter': 'lifter-2 (not built)'}]
# Alan's amended launch window (scripts/preflight.py is the gate; these mirror it for the node table).
MAX_RISK_PCT, MAX_DEBRIS_T, QUIET_TICKS, RISK_READS = 50.0, 4.0, 20, 10  # Leo 14:20 PT: launch at <= 50 %
# Launch trigger (issue #5, hack2 proposal v3): the pair flies only when ALL of these hold at the same time.
TRIGGER = {'min_beam_usd': 150.0, 'min_ticks_left': 2500, 'cutoff_tick': None}   # cutoff None = match end
TWIN_OK = {'leo_return'}     # flown three times from Woomera; leo_freeflyer needs Alan's transfer twin (--twin-ok)


class RiskWindow:
    """A node against the launch window: median risk over the last 10 reads, debris, and ticks since an impact."""

    def __init__(self, max_risk=MAX_RISK_PCT, max_debris=MAX_DEBRIS_T, quiet=QUIET_TICKS, reads=RISK_READS):
        self.max_risk, self.max_debris, self.quiet = max_risk, max_debris, quiet
        self.risks = deque(maxlen=reads)
        self.last_tick = self.risk = self.debris = self.impact_tick = None

    def add(self, tick, risk, debris, impact_ticks=()):
        if tick is None or risk is None or debris is None:
            return
        if self.last_tick is not None and tick < self.last_tick:
            self.risks.clear()           # the server rolled back: start again
            self.impact_tick = None
        if tick != self.last_tick:
            self.risks.append(risk)
        self.last_tick, self.risk, self.debris = tick, risk, debris
        for t in impact_ticks:
            if t is not None and t <= tick and (self.impact_tick is None or t > self.impact_tick):
                self.impact_tick = t

    def median(self):
        r = sorted(self.risks)
        return r[len(r) // 2] if r else None

    def quiet_ticks(self):
        return None if self.impact_tick is None else self.last_tick - self.impact_tick

    def passed(self):
        q = self.quiet_ticks()
        return bool(self.risks) and self.median() <= self.max_risk and self.debris <= self.max_debris \
            and (q is None or q >= self.quiet)

    def view(self):
        return {'collision_risk_pct': self.risk, 'median_risk_pct': self.median(), 'risk_reads': len(self.risks),
                'orbital_debris_t': self.debris, 'tick': self.last_tick, 'last_impact_tick': self.impact_tick,
                'quiet_ticks': self.quiet_ticks(), 'gate_ok': self.passed()}


def _state(a):
    if a.get('in_transit'):
        return 'in_transit'
    h = a.get('health')
    if h is not None and h <= 0.05:
        return 'wreck'
    if a.get('has_fault') or a.get('fault_flag'):
        return 'fault'
    if a.get('status'):
        return str(a['status'])
    return 'on_pad' if str(a.get('node_id') or '').startswith('earth') else 'operating'


def _tail(path, offset):
    """The complete JSON-object lines appended to `path` after `offset` -> (lines, new offset). Read-only.

    A missing file is fine (nothing running); a file shorter than the offset was rotated, so start over; an
    unterminated last line waits for the next call."""
    try:
        size = os.path.getsize(path)
        if size < offset:
            offset = 0
        if size == offset:
            return [], offset
        with open(path, 'rb') as f:
            f.seek(offset)
            chunk = f.read(size - offset)
    except OSError:
        return [], offset
    end = chunk.rfind(b'\n') + 1
    out = []
    for raw in chunk[:end].splitlines():
        try:
            line = json.loads(raw)
        except ValueError:
            continue
        if isinstance(line, dict):
            out.append(line)
    return out, offset + end


def _node(cat, nid):
    n = cat.get('nodes') or []
    return n.get(nid) if isinstance(n, dict) else next((x for x in n if x.get('id') == nid), None)


class Collector:
    """Everything /status shows. Fed with stream packets and the free REST documents; thread-safe."""

    def __init__(self, source='live', ops_log=None):
        self.lock = threading.Lock()
        self.source = source
        self.company_id = self.name = None
        self.tick = self.cash = self.nev = self.rank = self.companies = None
        self.pulse = None
        self.market = {}
        self.windows = {n: RiskWindow() for n in WATCH_NODES}
        self.impacts = []
        self.catalog = None
        self.receipts, self.events = deque(maxlen=KEEP), deque(maxlen=KEEP)
        self.lines = deque(maxlen=LOG_KEEP)
        self.seen = set()
        self.last_seq = 0
        self.errors = {}
        self.updated = {}
        self.guard = deque(maxlen=GUARD_KEEP)
        self.guard_log, self.guard_offset = None, 0
        self.strategist = deque(maxlen=STRATEGIST_KEEP)
        self.strategist_log, self.strategist_offset = None, 0
        self.ops_log = ops_log
        if ops_log:
            os.makedirs(os.path.dirname(os.path.abspath(ops_log)), exist_ok=True)
            self._load_ops_log()

    def _load_ops_log(self):
        """A restart must not write the same receipt twice: remember what the log already holds."""
        try:
            with open(self.ops_log) as f:
                for raw in f:
                    try:
                        r = json.loads(raw)
                    except ValueError:
                        continue
                    self.seen.add((r.get('tick'), r.get('seq')))
                    self._remember(r)
        except FileNotFoundError:
            pass

    def _remember(self, line):
        self.lines.append(line)
        if line.get('kind') == 'action_receipt':
            self.receipts.append(line)
        elif line.get('kind') == 'event':
            self.events.append(line)

    def packets(self, packets):
        fresh = []
        with self.lock:
            for p in packets:
                kind, data = p.get('kind'), p.get('data') if isinstance(p.get('data'), dict) else {}
                seq = p.get('seq')
                if isinstance(seq, int):
                    self.last_seq = max(self.last_seq, seq)
                if kind == 'hello':
                    self.company_id = p.get('company_id') or self.company_id
                elif kind == 'telemetry_pulse':
                    if self.pulse is None or (p.get('tick') or 0) >= (self.pulse.get('tick') or 0):
                        self.pulse = {'tick': p.get('tick'), 'seq': seq, **data}
                        self.tick = max(self.tick or 0, p.get('tick') or 0)
                        if data.get('cash') is not None:
                            self.cash = data['cash']
                elif kind in LOGGED_KINDS and (p.get('tick'), seq) not in self.seen:
                    self.seen.add((p.get('tick'), seq))
                    line = {'seq': seq, 'tick': p.get('tick'), 'kind': kind,
                            **{k: v for k, v in data.items() if k not in ('tick', 'company_id')}}
                    self._remember(line)
                    fresh.append(line)
            self.updated['stream'] = time.time()
            self._write(fresh)
        return fresh

    def _write(self, lines):
        if lines and self.ops_log:
            with open(self.ops_log, 'a') as f:
                for line in lines:
                    f.write(json.dumps(line, sort_keys=True) + '\n')

    def note(self, kind, **fields):
        """Our own operations line (a gate change, a periodic snapshot) in the same log as receipts and events."""
        with self.lock:
            line = {'seq': None, 'tick': self.tick, 'kind': kind, **fields}
            self.lines.append(line)
            self._write([line])

    def snapshot(self):
        s = self.status()
        self.note('snapshot', cash_usd=s['cash_usd'], nev_usd=s['nev_usd'], rank=s['rank'], spend_hold=s['spend_hold'],
                  assemblies=[{k: a[k] for k in ('label', 'node', 'health', 'state')} for a in s['assemblies']],
                  nodes={n: {k: v[k] for k in ('collision_risk_pct', 'median_risk_pct', 'orbital_debris_t', 'gate_ok')}
                         for n, v in s['nodes'].items()},
                  prices={k: v['price_usd'] for k, v in s['market'].items()}, preflight_pass=s['preflight']['pass'])

    def whoami(self, w):
        with self.lock:
            self.company_id, self.name = w.get('company_id') or self.company_id, w.get('name') or self.name
            if w.get('tick') is not None:
                self.tick = max(self.tick or 0, w['tick'])
            self.cash = w.get('cash_usd', self.cash)
            self.nev = w.get('net_economic_value', self.nev)
            self.updated['whoami'] = time.time()

    def leaderboard(self, lb):
        rows = lb.get('leaderboard') or []
        with self.lock:
            self.companies = len(rows)
            for e in rows:
                s = e.get('score') or {}
                if s.get('company_id') == self.company_id:
                    self.rank, self.nev = e.get('rank'), s.get('net_economic_value', self.nev)
            self.updated['leaderboard'] = time.time()

    def macro(self, m):
        sectors = m.get('sectors') or (m.get('macro_economy') or {}).get('sectors') or {}
        with self.lock:
            for sid in SECTORS:
                s = sectors.get(sid)
                if s:
                    self.market[sid] = {'price_usd': s.get('clearing_price_usd'), 'base_price_usd': s.get('base_price_usd'),
                                        'saturation_ratio': s.get('saturation_ratio'),
                                        'world_supply': s.get('tick_world_supply'), 'unit': s.get('unit_label')}
            self.updated['market'] = time.time()

    def set_catalog(self, cat):
        changes = []
        with self.lock:
            self.catalog = cat
            impacts = [i for i in cat.get('recent_impacts') or [] if isinstance(i, dict)]
            self.impacts = impacts[:8]
            for nid, w in self.windows.items():
                node = _node(cat, nid)
                if node:
                    was = w.passed() if w.last_tick is not None else None
                    w.add(cat.get('tick'), node.get('collision_risk_pct'), node.get('orbital_debris_t'),
                          [i.get('tick') for i in impacts if i.get('node_id') == nid])
                    if was is not None and was != w.passed():
                        changes.append({'node': nid, 'inside_gate': w.passed(), 'at_tick': w.last_tick,
                                        'collision_risk_pct': w.risk, 'median_risk_pct': w.median(),
                                        'orbital_debris_t': w.debris, 'quiet_ticks': w.quiet_ticks()})
            self.updated['catalog'] = time.time()
        for c in changes:
            self.note('gate', **c)
        if not self.market and cat.get('macro_economy'):
            self.macro(cat)

    def error(self, what, exc):
        with self.lock:
            self.errors[what] = {'at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                                 'error': f'{type(exc).__name__}: {str(exc)[:160]}'}

    def assemblies(self):
        out = []
        for a in (self.pulse or {}).get('assemblies') or []:
            out.append({'assembly_id': a.get('assembly_id'), 'label': a.get('label'), 'node': a.get('node_id'),
                        'health': a.get('health', a.get('health_bucket')), 'state': _state(a),
                        'bus_temp_k': a.get('bus_temp_k'), 'power_ratio': a.get('power_ratio'),
                        'fuel_t': a.get('fuel_t'), 'link': a.get('link_tier')})
        return out

    def preflight(self, mission):
        """The gate scripts/preflight.py applies to a pending launch, on the data already collected (no I/O)."""
        if self.catalog is None or self.cash is None:
            return {'mission': mission, 'pass': False, 'checks': [], 'note': 'waiting for catalog and cash'}
        sys.path.insert(0, os.path.join(ROOT, 'scripts'))
        import preflight
        risks = list(self.windows[mission['dest']].risks) if mission['dest'] in self.windows else None
        checks = (preflight.check_destination(self.catalog, mission['dest'], risks) + _static_checks(mission['site'])
                  + preflight.check_repair(mission['kit'], mission['dest'], self.assemblies())
                  + preflight.check_cash(mission['kit'], self.cash))
        return {'mission': mission, 'pass': all(ok for _, ok, _ in checks),
                'checks': [{'name': n, 'ok': bool(ok), 'detail': why} for n, ok, why in checks]}

    def launch_trigger(self):
        """Is this the moment to ASK for the launch? Shown only: nothing here launches or approves anything."""
        price = (self.market.get('beamed_energy') or {}).get('price_usd')
        total = ((self.catalog or {}).get('meta') or {}).get('default_match_ticks') or 10_080
        cutoff = TRIGGER['cutoff_tick'] or total
        left = None if self.tick is None else cutoff - self.tick
        site = PENDING[0]['site']
        try:
            sys.path.insert(0, os.path.join(ROOT, 'scripts'))
            bad = [n for n, ok, _ in _static_checks(site) if not ok]
        except Exception as e:                # a broken gate script must not take the page down
            bad = [f'preflight unavailable: {type(e).__name__}']
        common = [('beam price', price is not None and price >= TRIGGER['min_beam_usd'],
                   f'{_money(price)}/MWh (min ${TRIGGER["min_beam_usd"]:.0f})'),
                  ('ticks left', left is not None and left >= TRIGGER['min_ticks_left'],
                   f'{left} before tick {cutoff} (min {TRIGGER["min_ticks_left"]})'),
                  (f'{site} ascent twin + stands', not bad, 'all pass' if not bad else 'failing: ' + ', '.join(bad)[:160])]
        nodes = {}
        for n, w in self.windows.items():
            q, med = w.quiet_ticks(), w.median()
            checks = [('median risk', len(w.risks) >= RISK_READS and med <= w.max_risk,
                       f'{_num(med, "{:.1f}")} % over {len(w.risks)} read(s) (max {w.max_risk:.0f} % over {RISK_READS})'),
                      ('debris', w.debris is not None and w.debris <= w.max_debris,
                       f'{_num(w.debris, "{:.1f}")} t (max {w.max_debris:.0f} t)'),
                      ('quiet', w.last_tick is not None and (q is None or q >= w.quiet),
                       'no impact seen' if q is None else f'{q} ticks since an impact (min {w.quiet})'),
                      ('transfer twin', n in TWIN_OK, 'flown from Woomera' if n in TWIN_OK else "needs Alan's twin (--twin-ok)")]
            nodes[n] = {'ok': all(ok for _, ok, _ in checks),
                        'checks': [{'name': c, 'ok': bool(ok), 'detail': why} for c, ok, why in checks]}
        open_nodes = [n for n, v in nodes.items() if v['ok']]
        return {'met': bool(open_nodes) and all(ok for _, ok, _ in common), 'nodes_open': open_nodes,
                'common': [{'name': c, 'ok': bool(ok), 'detail': why} for c, ok, why in common], 'nodes': nodes,
                'note': 'when met: post the launch request on issue #5; a human approves, a human fires'}

    def status(self):
        import spacerace
        with self.lock:
            return {
                'team': self.name or 'ancientscience', 'company_id': self.company_id, 'source': self.source,
                'generated_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                'read_only': True, 'spend_hold': bool(spacerace.HOLD),
                'tick': self.tick, 'cash_usd': self.cash, 'nev_usd': self.nev,
                'rank': self.rank, 'companies': self.companies,
                'revenue_usd': {'orbital_compute': (self.pulse or {}).get('orbital_compute_revenue_usd'),
                                'beamed_power': (self.pulse or {}).get('beamed_power_revenue_usd')},
                'assemblies': self.assemblies(), 'pulse_tick': (self.pulse or {}).get('tick'),
                'in_transit_count': (self.pulse or {}).get('in_transit_count'),
                'home_weather': (self.pulse or {}).get('home_weather'),
                'market': dict(self.market),
                'nodes': {n: w.view() for n, w in self.windows.items()},
                'launch_trigger': self.launch_trigger(),
                'preflight': self.preflight(PENDING[0]), 'preflight_next': [self.preflight(m) for m in PENDING[1:]],
                'recent_impacts': [{k: i.get(k) for k in ('tick', 'node_id', 'kind', 'debris_added_t', 'summary')}
                                   for i in self.impacts],
                'receipts': list(self.receipts), 'events': list(self.events),
                'stream_last_seq': self.last_seq,
                'age_s': {k: round(time.time() - v, 1) for k, v in self.updated.items()},
                'guard': {'log': os.path.basename(self.guard_log or GUARD_LOG),
                          'last_tick': next((g.get('tick') for g in reversed(self.guard) if g.get('tick') is not None), None),
                          'decisions': list(self.guard)},
                'strategist': {'log': os.path.basename(self.strategist_log or STRATEGIST_LOG),
                               'note': 'proposals only: a human approves on issue #5, nothing here executes',
                               'last_tick': max((p.get('tick') or 0 for p in self.strategist), default=None),
                               'proposals': sorted(self.strategist,
                                                   key=lambda p: (-(p.get('tick') or 0), p.get('rank') or 9))},
                'errors': dict(self.errors),
            }

    def tail_guard(self, path=None):
        """Read the guard's decision log from where we stopped: complete lines only, never re-read, never rewritten."""
        path = path or self.guard_log or GUARD_LOG
        with self.lock:
            if path != self.guard_log:
                self.guard_log, self.guard_offset = path, 0
            lines, self.guard_offset = _tail(path, self.guard_offset)
            for line in lines:
                line.setdefault('kind', 'guard')
                self.lines.append(line)
                self.guard.append(line)
            if lines:
                self.updated['guard'] = time.time()
            return len(lines)

    def tail_strategist(self, path=None):
        """The same for the strategist's proposals file (spacerace/live.py). Shown, never acted on."""
        path = path or self.strategist_log or STRATEGIST_LOG
        with self.lock:
            if path != self.strategist_log:
                self.strategist_log, self.strategist_offset = path, 0
            lines, self.strategist_offset = _tail(path, self.strategist_offset)
            for line in lines:
                line.setdefault('kind', 'strategist')
                self.lines.append(line)
                self.strategist.append(line)
            if lines:
                self.updated['strategist'] = time.time()
            return len(lines)

    def log_lines(self, n=LOG_KEEP):
        with self.lock:
            return list(self.lines)[-n:]


_STATIC = {}


def _static_checks(site):
    """The ascent twin and the site-program stand records depend only on files in this repo: compute once per
    version of docs/qualification.json, so a new stand row shows without a restart."""
    try:
        stamp = os.path.getmtime(os.path.join(ROOT, 'docs', 'qualification.json'))
    except OSError:
        stamp = None
    if (site, stamp) not in _STATIC:
        import preflight
        _STATIC[(site, stamp)] = preflight.check_ascent() + preflight.check_site(site)
    return _STATIC[(site, stamp)]


def load_fixture(col, path, catalog=None, whoami=None):
    """Offline: replay a captured stream (JSON lines) plus the catalog / whoami captures. No network."""
    with open(path) as f:
        col.packets(p for p in (json.loads(x) for x in f if x.strip()) if isinstance(p, dict))
    for name, feed in ((whoami or os.path.join(ROOT, 'fixtures', 'v1_company_whoami.json'), 'who'),
                       (catalog or os.path.join(ROOT, 'fixtures', 'v1_catalog.json'), 'cat')):
        if os.path.exists(name):
            with open(name) as f:
                doc = json.load(f)
            if feed == 'cat':
                col.set_catalog(doc)
            else:                         # the capture predates the stream: keep the newer cash and tick
                col.name, col.company_id = doc.get('name'), doc.get('company_id') or col.company_id
    return col


class Poller(threading.Thread):
    """Live feed over the FREE endpoints only. `get(path, params) -> (http_status, json)` is injected in tests."""

    EVERY = {'stream': 5.0, 'whoami': 15.0, 'catalog': 10.0, 'macro': 30.0, 'leaderboard': 30.0}
    PATHS = {'whoami': '/v1/company/whoami', 'catalog': '/v1/catalog', 'macro': '/v1/market/macro',
             'leaderboard': '/v1/leaderboard'}
    SNAPSHOT_EVERY = 60.0     # one of our own 'snapshot' lines in the log per minute

    def __init__(self, col, get=None, guard_log=None, strategist_log=None):
        super().__init__(daemon=True, name='status-poller')
        self.col, self._get, self.due = col, get, {k: 0.0 for k in self.EVERY}
        self.stop = threading.Event()
        self.guard_log, self.strategist_log = guard_log, strategist_log

    def get(self, path, params=None):
        if self._get is None:
            from spacerace.client import Client
            client = Client()
            self._get = lambda p, q=None: client.request('GET', p, params=q)
        status, body = self._get(path, params)
        if status != 200 or not isinstance(body, dict):
            raise RuntimeError(f'GET {path}: HTTP {status}')
        return body

    def poll_stream(self):
        for _ in range(8):
            body = self.get('/v1/company/stream', {'after_seq': self.col.last_seq, 'limit': 1000})
            if (body.get('latest_seq') or 0) < self.col.last_seq:     # new stream epoch: start over
                self.col.last_seq = 0
                continue
            self.col.packets(body.get('packets') or [])
            if not body.get('has_more'):
                break

    def once(self, now=None):
        now = time.time() if now is None else now
        feed = {'whoami': self.col.whoami, 'catalog': self.col.set_catalog, 'macro': self.col.macro,
                'leaderboard': self.col.leaderboard}
        for what in ('whoami', 'stream', 'catalog', 'macro', 'leaderboard'):
            if now < self.due[what]:
                continue
            self.due[what] = now + self.EVERY[what]
            try:
                if what == 'stream':
                    self.poll_stream()
                else:
                    feed[what](self.get(self.PATHS[what]))
                self.col.errors.pop(what, None)
            except Exception as e:        # a network blip must not stop the page
                self.col.error(what, e)

    def run(self):
        next_snapshot, met = 0.0, None
        while not self.stop.is_set():
            self.once()
            with self.col.lock:
                t = self.col.launch_trigger()
            if met is not None and t['met'] != met:        # one log line each time the trigger flips
                self.col.note('launch_trigger', met=t['met'], nodes_open=t['nodes_open'],
                              failing=[c['name'] for c in t['common'] if not c['ok']])
            met = t['met']
            self.col.tail_guard(self.guard_log)       # local file reads, not network calls
            self.col.tail_strategist(self.strategist_log)
            if time.time() >= next_snapshot and self.col.cash is not None:
                next_snapshot = time.time() + self.SNAPSHOT_EVERY
                self.col.snapshot()
            self.stop.wait(1.0)


def _money(v):
    return '-' if v is None else f'${v:,.0f}'


def _num(v, fmt='{:.2f}'):
    return '-' if v is None else fmt.format(v) if isinstance(v, (int, float)) else str(v)


def _brief(d, limit=150):
    """One short line for a guard decision: dry / operator, then its inputs."""
    bits = (['dry-run'] if d.get('dry') else []) + ([f'operator {d["operator"]}'] if d.get('operator') else [])
    inputs = d.get('inputs') if isinstance(d.get('inputs'), dict) else {}
    bits += [f'{k}={json.dumps(v) if isinstance(v, (dict, list)) else v}' for k, v in inputs.items() if v is not None]
    text = ', '.join(bits)
    return text if len(text) <= limit else text[:limit - 1] + '\u2026'


def _table(head, rows):
    e = html.escape
    out = ['<table><tr>' + ''.join(f'<th>{e(h)}</th>' for h in head) + '</tr>']
    for r in rows:
        out.append('<tr>' + ''.join(f'<td class="{e(c[1])}">{e(str(c[0]))}</td>' if isinstance(c, tuple)
                                    else f'<td>{e(str(c))}</td>' for c in r) + '</tr>')
    return ''.join(out) + '</table>'


def render_html(s):
    e = html.escape
    ok = lambda b: ('PASS', 'ok') if b else ('FAIL', 'bad')
    parts = [
        '<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="refresh" content="10">',
        '<title>ancientscience ops</title><style>',
        'body{font:14px/1.45 ui-monospace,Menlo,Consolas,monospace;background:#0c1017;color:#d6dde8;margin:18px}',
        'h1{font-size:19px;margin:0 0 4px}h2{font-size:14px;color:#8fb4ff;margin:18px 0 6px;text-transform:uppercase}',
        'table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:3px 10px 3px 0;',
        'border-bottom:1px solid #1d2532;vertical-align:top}th{color:#7b8798;font-weight:normal}',
        '.kpi{display:inline-block;margin:6px 26px 6px 0}.kpi b{display:block;font-size:20px;color:#fff}',
        '.ok{color:#5fd38a}.bad{color:#ff6b6b}.dim{color:#7b8798}a{color:#8fb4ff}</style></head><body>',
        f'<h1>{e(str(s["team"]))} <span class="dim">({e(str(s["company_id"]))}) Space Race ground segment</span></h1>',
        f'<div class="dim">read-only &middot; source {e(str(s["source"]))} &middot; generated {e(s["generated_at"])} &middot; '
        f'spend hold <span class="{"ok" if s["spend_hold"] else "bad"}">{"ON" if s["spend_hold"] else "OFF"}</span>'
        ' &middot; <a href="/status">/status</a> &middot; <a href="/logs">/logs</a></div>',
    ]
    rank = '-' if s['rank'] is None else f'{s["rank"]} / {s["companies"]}'
    for label, v in (('tick', _num(s['tick'], '{}')), ('cash', _money(s['cash_usd'])), ('NEV', _money(s['nev_usd'])),
                     ('rank', rank), ('compute revenue', _money(s['revenue_usd']['orbital_compute'])),
                     ('beam revenue', _money(s['revenue_usd']['beamed_power']))):
        parts.append(f'<div class="kpi"><span class="dim">{e(label)}</span><b>{e(v)}</b></div>')
    parts.append(f'<h2>Our assemblies <span class="dim">(telemetry pulse, tick {e(str(s["pulse_tick"]))})</span></h2>')
    parts.append(_table(['label', 'id', 'node', 'health', 'state', 'bus K', 'power', 'fuel t'],
                        [[a['label'], a['assembly_id'], a['node'], _num(a['health']),
                          (a['state'], 'bad' if a['state'] in ('wreck', 'fault') else 'ok'), _num(a['bus_temp_k'], '{:.1f}'),
                          _num(a['power_ratio']), _num(a['fuel_t'], '{:.1f}')] for a in s['assemblies']]
                        or [['none in the newest pulse', '', '', '', '', '', '', '']]))
    parts.append('<h2>Market</h2>')
    parts.append(_table(['sector', 'clearing price', 'saturation', 'world supply'],
                        [[k, _money(v['price_usd']), _num(v['saturation_ratio']),
                          f'{_num(v["world_supply"], "{:.1f}")} {v["unit"] or ""}'] for k, v in s['market'].items()]))
    parts.append(f'<h2>Orbit safety <span class="dim">(launch window: median risk &le; {MAX_RISK_PCT:.0f} % over '
                 f'{RISK_READS} reads, debris &le; {MAX_DEBRIS_T:.0f} t, {QUIET_TICKS} ticks since an impact)</span></h2>')
    parts.append(_table(['node', 'risk % now', 'median risk %', 'debris t', 'ticks since impact', 'inside window', 'as of tick'],
                        [[k, _num(v['collision_risk_pct'], '{:.1f}'), _num(v['median_risk_pct'], '{:.1f}'),
                          _num(v['orbital_debris_t'], '{:.1f}'), _num(v['quiet_ticks'], '{}'), ok(v['gate_ok']),
                          _num(v['tick'], '{}')] for k, v in s['nodes'].items()]))
    lt = s.get('launch_trigger')
    if lt:
        parts.append(f'<h2>Launch trigger <span class="{"ok" if lt["met"] else "bad"}">{"MET" if lt["met"] else "NOT MET"}'
                     '</span> <span class="dim">(all must hold at once; then a human asks on issue #5)</span></h2>')
        parts.append(_table(['where', 'condition', 'result', 'detail'],
                            [['any', c['name'], ok(c['ok']), c['detail']] for c in lt['common']]
                            + [[n, c['name'], ok(c['ok']), c['detail']] for n, v in lt['nodes'].items() for c in v['checks']]))
    if s.get('recent_impacts'):
        parts.append('<h2>Recent impacts <span class="dim">(game-wide, public catalog)</span></h2>')
        parts.append(_table(['tick', 'node', 'debris +t', 'what'],
                            [[i.get('tick'), i.get('node_id'), _num(i.get('debris_added_t'), '{:.1f}'), i.get('summary')]
                             for i in s['recent_impacts']]))
    for pf in [s['preflight']] + list(s.get('preflight_next') or []):
        m = pf['mission']
        parts.append(f'<h2>Preflight: {e(m["kit"])} on {e(m["lifter"])} &rarr; {e(m["dest"])} ({e(m["site"])}) '
                     f'<span class="{ok(pf["pass"])[1]}">{ok(pf["pass"])[0]}</span></h2>')
        parts.append(_table(['check', 'result', 'detail'], [[c['name'], ok(c['ok']), c['detail']] for c in pf['checks']]
                            or [[pf.get('note', ''), '', '']]))
    g = s.get('guard') or {'decisions': []}
    parts.append(f'<h2>Guard decisions <span class="dim">(scripts/guard_v2.py, last {len(g["decisions"])})</span></h2>')
    parts.append(_table(['tick', 'action', 'rule', 'asset', 'inputs'],
                        [[d.get('tick'), (d.get('action'), 'bad' if d.get('action') == 'ALERT' else 'ok'),
                          (d.get('rule'), 'bad' if d.get('action') == 'ALERT' else 'dim'),
                          (d.get('asset') or '-', 'bad' if d.get('action') == 'ALERT' else 'dim'),
                          (_brief(d), 'bad' if d.get('action') == 'ALERT' else 'dim')] for d in reversed(g['decisions'])]
                        or [['no guard decisions yet (start scripts/guard_v2.py)', '', '', '', '']]))
    st = s.get('strategist') or {'proposals': []}
    parts.append('<h2>Strategist proposals <span class="dim">(spacerace/live.py asks Claude every 20 ticks; '
                 'proposed only, a human approves on issue #5)</span></h2>')
    parts.append(_table(['tick', '#', 'proposal', 'reason', 'cost', 'status'],
                        [[p.get('tick'), p.get('rank'), p.get('action'), (p.get('reason'), 'dim'),
                          _money(p.get('cost_usd')), (p.get('status'), 'ok' if p.get('status') == 'proposed' else 'bad')]
                         for p in st['proposals']]
                        or [['no proposals yet (start python3 -m spacerace.live)', '', '', '', '', '']]))
    parts.append(f'<h2>Action receipts <span class="dim">(last {len(s["receipts"])})</span></h2>')
    parts.append(_table(['tick', 'seq', 'ok', 'summary'],
                        [[r.get('tick'), r.get('seq'), ok(r.get('ok')), r.get('summary')] for r in reversed(s['receipts'])]))
    parts.append(f'<h2>Events <span class="dim">(last {len(s["events"])})</span></h2>')
    parts.append(_table(['tick', 'severity', 'category', 'message'],
                        [[r.get('tick'), (r.get('severity'), 'bad' if r.get('severity') in ('warning', 'critical') else 'dim'),
                          r.get('category'), r.get('message')] for r in reversed(s['events'])]))
    if s['errors']:
        parts.append('<h2>Feed errors</h2>' + _table(['feed', 'at', 'error'],
                                                     [[k, v['at'], v['error']] for k, v in s['errors'].items()]))
    return ''.join(parts) + '</body></html>'


def make_handler(col):
    class Handler(BaseHTTPRequestHandler):
        server_version = 'ancientscience-status/1'

        def _send(self, code, body, ctype, extra=()):
            data = body.encode()
            self.send_response(code)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            for k, v in extra:
                self.send_header(k, v)
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(data)

        def do_GET(self):
            url = urlparse(self.path)
            if url.path == '/status':
                self._send(200, json.dumps(col.status(), sort_keys=True), 'application/json')
            elif url.path == '/logs':
                try:
                    n = max(1, min(LOG_KEEP, int((parse_qs(url.query).get('n') or [LOG_KEEP])[0])))
                except ValueError:
                    n = LOG_KEEP
                self._send(200, ''.join(json.dumps(x, sort_keys=True) + '\n' for x in col.log_lines(n)),
                           'application/x-ndjson')
            elif url.path in ('/', '/index.html'):
                self._send(200, render_html(col.status()), 'text/html; charset=utf-8')
            else:
                self._send(404, json.dumps({'error': 'not_found', 'paths': ['/', '/status', '/logs']}), 'application/json')

        do_HEAD = do_GET

        def _read_only(self):
            self._send(405, json.dumps({'error': 'method_not_allowed', 'detail': 'read-only: GET only'}),
                       'application/json', [('Allow', 'GET, HEAD')])

        do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _read_only

        def log_message(self, fmt, *args):      # keep the terminal for operations, not for page hits
            pass

    return Handler


def serve(col, host='127.0.0.1', port=PORT):
    return ThreadingHTTPServer((host, port), make_handler(col))


def add_beam_args(p):
    p.add_argument('--beam-site', help=f'site program the beam launch will fly (default {PENDING[0]["site"]})')
    p.add_argument('--beam-dest', help=f'destination node of the beam launch (default {PENDING[0]["dest"]})')
    p.add_argument('--twin-ok', action='append', metavar='NODE', help='a node the transfer twin has cleared (repeatable)')
    p.add_argument('--cutoff-tick', type=int, help='tick at which the score that counts is read (default: match end)')


def set_beam(a):
    """The preflight shown for the beam launch follows the team's choice of program and orbit (issue #5)."""
    PENDING[0].update({k: v for k, v in (('site', a.beam_site), ('dest', a.beam_dest)) if v})
    TWIN_OK.update(a.twin_ok or [])
    if a.cutoff_tick:
        TRIGGER['cutoff_tick'] = a.cutoff_tick


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--host', default='127.0.0.1', help='bind address (0.0.0.0 to show it on the LAN)')
    p.add_argument('--port', type=int, default=PORT)
    p.add_argument('--fixture', help='replay a captured stream (JSON lines) instead of reading live')
    p.add_argument('--catalog', help='with --fixture: catalog JSON (default fixtures/v1_catalog.json)')
    p.add_argument('--ops-log', default=OPS_LOG, help='append receipts/events here as JSON lines')
    p.add_argument('--guard-log', default=GUARD_LOG, help='guard_v2 decision log to show (JSON lines, read-only)')
    p.add_argument('--strategist-log', default=STRATEGIST_LOG, help='spacerace.live proposals to show (read-only)')
    add_beam_args(p)
    a = p.parse_args(argv)
    set_beam(a)
    if a.fixture:
        col = load_fixture(Collector(source='fixture:' + os.path.basename(a.fixture), ops_log=None), a.fixture, a.catalog)
        col.tail_guard(a.guard_log)
        col.tail_strategist(a.strategist_log)
    else:
        col = Collector(source='live', ops_log=a.ops_log)
        Poller(col, guard_log=a.guard_log, strategist_log=a.strategist_log).start()
    httpd = serve(col, a.host, a.port)
    print(f'status server (read-only) on http://{a.host}:{a.port}/  /status  /logs   source={col.source}', flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
