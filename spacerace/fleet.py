"""Compute-satellite fleet orchestrator (builder 'fleet'). Driven by scripts/fleet.py; offline test tests/test_fleet.py.

Per satellite i, one fixed-key batch per step (control.dispatch, key = (f'{fleet_id}-sat{i}', step, 0)):
  build_lifter -> fuel (spot_trade + refuel) -> build_kit (packed) -> bind (ascent [+booster] + site on the lifter)
  -> weather (free whoami: clearance == clear) -> launch (leo_return, az 46.36, kits, no override)
  -> arrive (flight_playback success / telemetry_pulse at dest) -> deploy (deploy_kit) -> activate (site + policy).
Programs are uploaded once per content hash (ref f'{fleet_id}-programs').
Every batch is confirmed by action_receipt packets in stream_packets (written by spacerace/stream.py), never by
state polling. Progress lives in this module's own table fleet_progress, so a restart resumes at the right step
and re-sends only the same key. Any failed receipt, cash below the reserve, a RUD or a timeout aborts the fleet
and records the reason; a recorded abort blocks re-runs until the row is deleted by a human.
"""
import hashlib
import json
import os
import re
import time

from spacerace import control

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TICK_S = 2.5
FUEL = {'lox': 414.0, 'lch4': 90.2, 'lh2': 15.7}  # tank cap 520 t; more is refused
STEPS = ['build_lifter', 'fuel', 'build_kit', 'bind', 'weather', 'launch', 'arrive', 'deploy', 'activate', 'done']
DEFAULTS = {
    'fleet_id': 'fleet', 'count': 1, 'start': 1, 'blueprint_id': 'bp-37404', 'lifter_blueprint': 'bp_starter_lifter_mk1',
    'node': 'earth_woomera', 'dest': 'leo_return', 'azimuth': 46.36, 'reserve_usd': 250_000.0, 'sat_cost_usd': 455_000.0,
    'receipt_timeout_ticks': 40, 'arrive_timeout_ticks': 240, 'weather_timeout_ticks': 2000,
}
SCHEMA = ('CREATE TABLE IF NOT EXISTS fleet_progress (fleet_id TEXT NOT NULL, sat INTEGER NOT NULL, step TEXT NOT NULL, '
          'lifter_id TEXT, kit_id TEXT, sat_id TEXT, mark INTEGER, mark_step TEXT, error TEXT, updated_at REAL, '
          'PRIMARY KEY (fleet_id, sat))')


class FleetAbort(Exception):
    pass


def program_set(ascent=os.path.join(ROOT, 'programs', 'ascent_v1.py'), site=os.path.join(ROOT, 'programs', 'compute_site_v1.py'),
                booster=None):
    """Upload actions with content-hashed names, plus the names to bind. Flight programs must lint clean."""
    from spacerace.vm_lint import lint
    out = {'uploads': [], 'booster': None}
    for role, path, phase in (('ascent', ascent, 'ascent'), ('booster', booster, 'booster_landing'), ('site', site, None)):
        if path is None:
            continue
        with open(path) as f:
            src = f.read()
        if phase and lint(src):
            raise ValueError(f'{path} fails lint: {lint(src)}')
        name = os.path.splitext(os.path.basename(path))[0] + '-' + hashlib.sha256(src.encode()).hexdigest()[:8]
        act = {'kind': 'upload_flight_software', 'name': name, 'phase': phase, 'source': src} if phase else \
            {'kind': 'upload_site_autonomy', 'name': name, 'source': src}
        out['uploads'].append(act)
        out[role] = name
    out['hash'] = hashlib.sha256(''.join(a['name'] for a in out['uploads']).encode()).hexdigest()[:8]
    return out


def _data(payload):
    p = json.loads(payload) if isinstance(payload, str) else (payload or {})
    return p['data'] if isinstance(p.get('data'), dict) else p


def match_receipts(packets, key, n, label=None):
    """The n action_receipt data dicts for batch `key` among packets [(seq, kind, data)] after the mark, else None.

    Receipts carrying idempotency_key are matched by key (ordered by action_index). Receipts without one (the
    documented shape) are taken in stream order; for a build, one naming our label is preferred."""
    rs = [d for _, kind, d in packets if kind == 'action_receipt']
    if any('idempotency_key' in d for d in rs):
        rs = sorted((d for d in rs if d.get('idempotency_key') == key), key=lambda d: d.get('action_index', 0))
    elif label:
        # ponytail: unkeyed receipts are matched by order; a concurrent poster can interleave. Upgrade: server keys.
        rs = [d for d in rs if label in str(d.get('summary', ''))] or rs
    bad = [d for d in rs[:n] if not d.get('ok')]
    if bad:
        raise FleetAbort(f'failed receipt for {key}: {bad[0].get("summary") or bad[0]}')
    return rs[:n] if len(rs) >= n else None


def arrival(packets, ids, dest):
    """'arrived' once the lifter is at dest; FleetAbort on a failed ascent; None while flying."""
    for _, kind, d in packets:
        if kind == 'flight_playback' and d.get('phase', 'ascent') == 'ascent' \
                and (d.get('assembly_id') in ids or d.get('assembly_label') in ids):
            if d.get('outcome') != 'success':
                raise FleetAbort(f'ascent {d.get("outcome")}: {d.get("diagnostic")}')
            return 'arrived'
        if kind == 'telemetry_pulse':
            for a in d.get('assemblies') or []:
                if (a.get('assembly_id') in ids or a.get('label') in ids) and a.get('node_id') == dest \
                        and not a.get('in_transit'):
                    return 'arrived'
    return None


def check_rud(packets):
    for _, kind, d in packets:
        if kind == 'event' and ('rud' in str(d.get('category', '')).lower() or re.search(r'\bRUD\b', str(d.get('message', '')))):
            raise FleetAbort(f'RUD: {d.get("message") or d}')


class Fleet:
    def __init__(self, conn, post=None, get=None, cfg=None, programs=None, execute=False, sleep=time.sleep, out=print):
        self.conn, self.post, self.get, self.execute, self.sleep, self.out = conn, post, get, execute, sleep, out
        self.cfg = dict(DEFAULTS, **(cfg or {}))
        self.progs = programs or program_set()
        conn.execute(SCHEMA)

    # -- persistence -------------------------------------------------------------------------------------------
    def _row(self, sat):
        fid = self.cfg['fleet_id']
        if self.execute:
            self.conn.execute('INSERT OR IGNORE INTO fleet_progress (fleet_id, sat, step, updated_at) VALUES (?, ?, ?, ?)',
                              (fid, sat, STEPS[0] if sat else 'upload', time.time()))
            return dict(self.conn.execute('SELECT * FROM fleet_progress WHERE fleet_id = ? AND sat = ?', (fid, sat)).fetchone())
        return {'sat': sat, 'step': STEPS[0] if sat else 'upload', 'mark': None, 'mark_step': None,
                'lifter_id': None, 'kit_id': None, 'sat_id': None, 'error': None}

    def _save(self, row, **kw):
        row.update(kw, updated_at=time.time())
        if self.execute:
            cols = ', '.join(f'{k} = ?' for k in kw) + ', updated_at = ?'
            self.conn.execute(f'UPDATE fleet_progress SET {cols} WHERE fleet_id = ? AND sat = ?',
                              list(kw.values()) + [row['updated_at'], self.cfg['fleet_id'], row['sat']])

    # -- I/O ---------------------------------------------------------------------------------------------------
    def _whoami(self):
        status, body = self.get('/v1/company/whoami')  # free; never /v1/company/state or /telemetry
        if status != 200 or not isinstance(body, dict):
            raise FleetAbort(f'whoami HTTP {status}')
        return body

    def _packets(self, mark):
        rows = self.conn.execute('SELECT seq, kind, payload FROM stream_packets WHERE stream_epoch = '
                                 '(SELECT MAX(stream_epoch) FROM stream_packets) AND seq > ? ORDER BY seq', (mark,))
        return [(r[0], r[1], _data(r[2])) for r in rows]

    def _wait(self, mark, done, ticks):
        for _ in range(int(ticks)):
            pk = self._packets(mark)
            check_rud(pk)
            got = done(pk)
            if got is not None:
                return got
            self.sleep(TICK_S)
        raise FleetAbort(f'timeout after {ticks} ticks')

    def _batch(self, row, step, actions, label=None):
        """Post one fixed-key batch (exactly once) and return its receipts."""
        ref = f"{self.cfg['fleet_id']}-{'sat%d' % row['sat'] if row['sat'] else 'programs'}"
        key = control.idempotency_key(ref, step, 0)
        if not self.execute:
            self.out(f'[dry-run] {ref} {step} key={key}')
            for a in actions:
                self.out('    ' + json.dumps({k: (v if k != 'source' else f'<{len(v)} B>') for k, v in a.items()}))
            return [{'ok': True, 'created_id': f'<id of {label}>' if label else None}] * len(actions)
        claimed = self.conn.execute('SELECT http_status FROM action_batches WHERE idempotency_key = ?', (key,)).fetchone()
        if claimed is None:
            who = self._whoami()
            cash = float(who.get('cash_usd') or 0.0)
            need = self.cfg['reserve_usd'] + (self.cfg['sat_cost_usd'] if step == 'build_lifter' else 0.0)
            if cash < need:
                raise FleetAbort(f'cash ${cash:,.0f} below ${need:,.0f} (reserve floor) before {ref} {step}')
            self._save(row, mark=int(who.get('stream_latest_seq') or 0), mark_step=step)
            got = control.dispatch(self.conn, self.post, ref, step, 0, actions)
        elif claimed[0] is None:  # claimed but the POST never returned: re-send the SAME key (server dedups)
            status, body = self.post({'idempotency_key': key, 'actions': actions})
            got = {'http_status': status, 'response': json.dumps(body)}
        else:
            got = {'http_status': claimed[0]}
        if got.get('http_status') is None or not 200 <= got['http_status'] < 300:
            raise FleetAbort(f'{ref} {step}: HTTP {got.get("http_status")} {str(got.get("response"))[:300]}')
        self.out(f'posted {ref} {step} key={key}; awaiting {len(actions)} receipt(s)')
        return self._wait(row['mark'], lambda pk: match_receipts(pk, key, len(actions), label),
                          self.cfg['receipt_timeout_ticks'])

    # -- the pipeline ------------------------------------------------------------------------------------------
    def upload(self):
        row = self._row(0)
        done = 'uploaded-' + self.progs['hash']
        if row['step'] != done:
            self._batch(row, 'upload-' + self.progs['hash'], self.progs['uploads'])
            self._save(row, step=done)

    def satellite(self, i):
        c, row = self.cfg, self._row(i)
        lifter_label, kit_label, sat_label = (f"{c['fleet_id']}-{x}-{i}" for x in ('lifter', 'kit', 'sat'))
        if row['error']:
            raise FleetAbort(f'sat {i} aborted earlier ({row["error"]}); delete its fleet_progress row to retry')
        while row['step'] != 'done':
            step = row['step']
            nxt = STEPS[STEPS.index(step) + 1]
            lifter, kit = row['lifter_id'] or lifter_label, row['kit_id'] or kit_label
            if step == 'build_lifter':
                r = self._batch(row, step, [{'kind': 'build_assembly', 'blueprint_id': c['lifter_blueprint'],
                                             'node_id': c['node'], 'label': lifter_label}], lifter_label)
                self._save(row, step=nxt, lifter_id=r[0].get('created_id') or lifter_label)
            elif step == 'fuel':
                acts = [{'kind': 'spot_trade', 'node_id': 'earth', 'commodity': k, 'delta_tonnes': t} for k, t in FUEL.items()]
                acts.append({'kind': 'refuel_assembly', 'assembly_id': lifter,
                             **{f'{k}_tonnes': t for k, t in FUEL.items()}})
                self._batch(row, step, acts)
                self._save(row, step=nxt)
            elif step == 'build_kit':
                r = self._batch(row, step, [{'kind': 'build_assembly', 'blueprint_id': c['blueprint_id'], 'node_id': c['node'],
                                             'label': kit_label, 'packed': True}], kit_label)
                self._save(row, step=nxt, kit_id=r[0].get('created_id') or kit_label)
            elif step == 'bind':
                self.upload()
                p = self.progs
                acts = [{'kind': 'bind_flight_software', 'assembly_id': lifter, 'phase': 'ascent', 'program_id': p['ascent']}]
                if p['booster']:
                    acts.append({'kind': 'bind_flight_software', 'assembly_id': lifter, 'phase': 'booster_landing',
                                 'program_id': p['booster']})
                acts.append({'kind': 'bind_site_autonomy', 'assembly_id': lifter, 'program_id': p['site']})
                self._batch(row, step, acts)
                self._save(row, step=nxt)
            elif step == 'weather':
                self._weather()
                self._save(row, step=nxt)
            elif step == 'launch':
                self._batch(row, step, [{'kind': 'launch_transit', 'assembly_id': lifter, 'destination_node': c['dest'],
                                         'launch_azimuth_deg': c['azimuth'], 'kits': [kit], 'weather_override': False}])
                self._save(row, step=nxt)
            elif step == 'arrive':
                if self.execute:
                    self._wait(row['mark'], lambda pk: arrival(pk, {lifter, lifter_label}, c['dest']),
                               c['arrive_timeout_ticks'])
                else:
                    self.out(f'[dry-run] wait for {lifter} at {c["dest"]} (flight_playback / telemetry_pulse)')
                self._save(row, step=nxt)
            elif step == 'deploy':
                r = self._batch(row, step, [{'kind': 'deploy_kit', 'kit_id': kit, 'label': sat_label}], sat_label)
                self._save(row, step=nxt, sat_id=r[0].get('created_id') or sat_label)
            elif step == 'activate':
                sat = row['sat_id']
                self._batch(row, step, [{'kind': 'bind_site_autonomy', 'assembly_id': sat, 'program_id': self.progs['site']},
                                        {'kind': 'set_policy', 'assembly_id': sat, 'enabled': True}])
                self._save(row, step=nxt)
            self.out(f'sat {i}: {step} -> {row["step"]}')

    def _weather(self):
        if not self.execute:
            self.out('[dry-run] gate: GET /v1/company/whoami home_spaceport.weather.clearance == clear')
            return
        for _ in range(int(self.cfg['weather_timeout_ticks'])):
            w = (self._whoami().get('home_spaceport') or {}).get('weather') or {}
            if w.get('clearance') == 'clear':
                return
            self.out(f'weather {w.get("clearance")}, next clear in ~{w.get("next_clear_eta_ticks")} ticks')
            self.sleep(TICK_S * max(1, int(w.get('next_clear_eta_ticks') or 1)))
        raise FleetAbort('weather never cleared')

    def run(self):
        c = self.cfg
        for i in range(int(c['start']), int(c['start']) + int(c['count'])):
            row = self._row(i)
            try:
                self.satellite(i)
            except FleetAbort as e:
                if not row.get('error'):
                    self._save(self._row(i), error=str(e)[:500])
                raise
        self.out(f'fleet {c["fleet_id"]}: {c["count"]} satellite(s) done')


def plan_from_econ(path=None):
    """{'count', 'blueprint_id'[, 'reserve_usd']} from a `python3 -m spacerace.fleet_econ ... --json` output file.

    Only launches with a blueprint count (one blueprint per fleet run: the first one planned)."""
    out = {}
    try:
        from spacerace import fleet_econ
        out['reserve_usd'] = float(fleet_econ.RESERVE)
    except Exception:  # econ module absent or broken: flags decide
        pass
    if path:
        with open(path) as f:
            launches = [x for x in json.load(f).get('launches', []) if x.get('blueprint')]
        if launches:
            out['blueprint_id'] = launches[0]['blueprint']
            out['count'] = sum(1 for x in launches if x['blueprint'] == out['blueprint_id'])
    return out
