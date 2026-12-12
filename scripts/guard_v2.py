"""Guard v2: conservative repack guard (Alan's spec, issue #5, 2026-12-12 21:08Z and 21:10Z). $0 to run.

    python3 scripts/guard_v2.py --dry                        # print and log decisions, send nothing (run one window first)
    python3 scripts/guard_v2.py --operator leo               # live: repack / repair only
    python3 scripts/guard_v2.py --operator leo --allow-deploy --kit kit-38028:leo_return:edge-41631:0.65:compute-lt2

It reads only free endpoints (FREE: the company stream, /v1/catalog, whoami; anything else raises, so the metered
/v1/company/telemetry and /state can never be called) and sends only repack_assembly, repair_assembly,
scrap_assembly (only for one of our own wrecks, health <= 0.05) and cancel_queued_command, plus deploy_kit +
bind_site_autonomy behind --allow-deploy (any other action kind raises). It never builds, buys, fuels, launches or
bids, and never touches a healthy lifter.

SCRAP: any of our off-Earth assets at health <= 0.05 is a wreck; it is scrapped on its second low read (a wreck
shatters about 50 ticks later into 8-14 t of debris that hits our other assets; scrap cannot be undone). CANCEL: a
deploy the server queued for a later uplink pass is cancelled (cancel_queued_command) if a stow trigger fires at its
node before it executes.

STOW (repack_assembly, the same tick, all exposed assets in one batch) on any one of:
  R1 debris at the node jumped >= +0.5 t since the last read      R6 health < 0.75 with a tender (repair below 0.90)
  R2 a new recent_impacts entry at the node                       R7 health slope <= -0.006 per tick over 5 ticks
  R3 debris > 4 t                                                 R8 health unknown 3+ ticks, no fresh pulse 5+ ticks,
  R4 median of the last 10 risk reads > 45 %                         or health_bucket not nominal
  R5 health < 0.80 with no tender at the node                     R9 sector price below break-even for 10 ticks
  R10 the tick went backwards or stream_epoch changed: every stow of the last 40 ticks is sent again
A missing `health` (beacon ticks) is UNKNOWN, never 0. Each send has a fresh idempotency key; a stow with no OK
receipt after 2 ticks is sent again until the receipt is OK or the asset is gone from the pulse.

DEPLOY (deploy_kit alone; bind_site_autonomy + repair_assembly follow in the NEXT batch, by asm-* id) is OFF unless
--allow-deploy, never runs under the team spend HOLD, and needs all of: D1 no trigger at the node for 30 ticks; D2
debris <= 2 t and median risk <= 40 %; D3 30 ticks since the kit was stowed; D4 kit health at stow >= 0.80 without a
tender (with one, the asset is stowed again if it is below 0.85 after the follow-up repair); D5 one of our assets at
the node is in a high_gain_pass (unknown = blocked; --skip-pass-check waives); D6 a site program is known for the bus.
The server docs take a label only for deploy_kit; bind, repair and repack need the asm-* id. The id comes from the
deploy receipt (created_id) or from the first pulse that shows the label, and only then is the bind sent (with a
repair when a tender is at the node). The server binds by the edge-* id that upload_site_autonomy returned, never by
the program name: SITE in --kit must be that id for a live --allow-deploy (refused at startup otherwise), and it is
the only thing the guard ever sends as program_id. A kit the guard re-created by its own repack keeps the edge id of
the --kit record of that label; with no edge id on record the bind is skipped, because a program bound before
packing survives the repack.

TENDER (E4): a tender (label contains "tender") stays stowed. With --allow-deploy and --tender-parts-t >= 0.5 the
guard runs deploy -> repair -> repack: it deploys the tender kit when an asset at its node is below 0.90, repairs
that asset (by id) once the tender shows in the pulse, and repacks the tender when nothing there is below 0.90 or
after 6 ticks. With a tender available the health stow threshold is 0.75 (R6) instead of 0.80 (R5). The free pulse
does not show node inventory, so "the tender has >= 0.5 t parts" is the operator's word (--tender-parts-t).
R9 classifies an asset by its site program NAME when the operator gave one (--site LABEL=PROGRAM, beam_site_* /
compute_site_*, or a name as SITE in --kit), else by its label; an asset it cannot classify is stowed when EITHER
sector is under its floor.
A tender is never stowed on price. The floors are --price-floor SECTOR=USD (default beam 250, compute 200).
STREAM: every poll reads all pages (has_more); the cursor moves only when the stream and the catalog were both read;
if the cursor fell behind min_available_seq, packets were lost and it is handled like R10.
R2 reads catalog `recent_impacts` rows by their `id` and `node_id` (live shape at tick 3414: id, tick, node_id, kind,
debris_added_t, summary); the list holds only the last few impacts game-wide, so it is read every loop.

One instance (lockfile data/guard.lock), one named operator. Decisions go to data/guard/log.jsonl, one JSON line each
with tick, asset, action, rule and inputs; spacerace.status_server shows them on /logs. Exits 2 after 5 errors in a row.
"""
import argparse
import hashlib
import json
import os
import re
import statistics
import sys
import time
from collections import deque

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
sys.path.insert(0, ROOT)

FREE = ('/v1/company/stream', '/v1/catalog', '/v1/company/whoami')
ACTIONS_PATH = '/v1/company/actions'
PROTECT_KINDS = ('repack_assembly', 'repair_assembly', 'scrap_assembly', 'cancel_queued_command')
DEPLOY_KINDS = ('deploy_kit', 'bind_site_autonomy')
LOG_PATH = os.path.join(ROOT, 'data', 'guard', 'log.jsonl')
LOCK_PATH = os.path.join(ROOT, 'data', 'guard.lock')

CFG = {
    'debris_jump_t': 0.5, 'debris_max_t': 4.0, 'risk_median_max': 45.0, 'risk_reads': 10,
    'health_min': 0.80, 'health_min_tender': 0.75, 'repair_below': 0.90, 'slope_max': -0.006, 'slope_ticks': 5,
    'unknown_ticks': 3, 'stale_ticks': 5, 'price_ticks': 10, 'price_min': {'beam': 250.0, 'compute': 200.0},
    'restow_window': 40, 'receipt_ticks': 2, 'repack_floor': 0.50, 'wreck_health': 0.05, 'tender_cycle_ticks': 6,
    'wreck_prior_health': 0.30, 'cancel_sends': 5, 'follow_sends': 2, 'stream_pages': 20,
    'deploy_quiet_ticks': 30, 'deploy_debris_max_t': 2.0, 'deploy_risk_median_max': 40.0, 'deploy_dwell_ticks': 30,
    'deploy_kit_health': 0.80, 'deploy_health_after_repair': 0.85, 'tender_parts_min_t': 0.5,
}


_FITS = {'repack_assembly': ('repack', 'stow'), 'repair_assembly': ('repair',), 'scrap_assembly': ('scrap',),
         'cancel_queued_command': ('cancel',), 'deploy_kit': ('deploy',), 'bind_site_autonomy': ('bound', 'bind')}


def _named(text, name):
    """Is this id or label in the summary as a whole word? ('asm-1' is not in 'asm-12'.)"""
    return bool(name) and re.search(r'(?<![\w-])' + re.escape(str(name)) + r'(?![\w-])', text) is not None


def _fits(kind, text, receipt):
    """A receipt can only answer a send of its own kind: 'bound ... to beam-1' does not confirm a repack of beam-1."""
    kit = receipt.get('created_id')
    return any(w in text.lower() for w in _FITS.get(kind, ())) \
        or (kind == 'repack_assembly' and isinstance(kit, str) and kit.startswith('kit-'))


def _is_tender(label):
    return 'tender' in str(label or '').lower()


def _impact_at(entry, nid):
    """Catalog recent_impacts rows carry node_id (seen live at tick 3414); fall back to any mention of the node."""
    if isinstance(entry, dict) and entry.get('node_id'):
        return entry['node_id'] == nid
    return nid in json.dumps(entry)


def _impact_id(entry):
    if isinstance(entry, dict) and entry.get('id'):
        return str(entry['id'])
    return hashlib.sha1(json.dumps(entry, sort_keys=True).encode()).hexdigest()[:12]


def sector_of(label):
    s = str(label or '').lower()
    return 'beam' if ('beam' in s or 'spt' in s) else 'compute' if 'compute' in s else None


def is_edge(site):
    """The server binds a site program by the edge-* id from upload_site_autonomy, not by its name."""
    return str(site or '').startswith('edge-')


def site_sector(site):
    s = str(site or '').lower()
    return 'beam' if s.startswith('beam_site') else 'compute' if s.startswith('compute_site') else None


class Io:
    """The only door to the server: GETs from the FREE allowlist, POSTs of allowed action kinds, nothing else."""

    def __init__(self, request, allow_deploy=False, dry=False):
        self.request, self.allow_deploy, self.dry = request, allow_deploy, dry

    def get(self, path, params=None):
        if path not in FREE:
            raise PermissionError(f'{path} is not on the free allowlist; refusing')
        status, body = self.request('GET', path, params=params)
        if status != 200 or not isinstance(body, dict):
            raise RuntimeError(f'GET {path}: HTTP {status}')
        return body

    def send(self, key, actions, wrecks=()):
        allowed = PROTECT_KINDS + (DEPLOY_KINDS if self.allow_deploy else ())
        for a in actions:
            if a.get('kind') not in allowed:
                raise PermissionError(f"action kind {a.get('kind')!r} is not allowed for the guard; refusing")
            if a['kind'] == 'scrap_assembly' and a.get('assembly_id') not in wrecks:
                raise PermissionError(f"scrap_assembly {a.get('assembly_id')!r}: not one of our wrecks; refusing")
        if self.dry or not actions:
            return None
        status, body = self.request('POST', ACTIONS_PATH, json={'idempotency_key': key, 'actions': actions})
        if status != 200:
            raise RuntimeError(f'POST actions: HTTP {status}')
        return body


class Guard:
    """Pure decision logic: step(obs) -> (batches, decisions). No I/O, no clock; tests drive it tick by tick.

    obs = {tick, epoch, pulse_tick, assemblies (newest pulse or None), receipts [{tick, ok, summary, created_id}],
           nodes {id: {risk, debris}}, impacts [raw catalog entries], prices {beam, compute},
           lost (the stream cursor fell out of the server's buffer: packets are missing)}
    """

    def __init__(self, cfg=None, allow_deploy=False, hold=True, kits=(), tender_parts_t=0.0, skip_pass_check=False,
                 nonce='g', sites=None):
        self.cfg = dict(CFG, **(cfg or {}))
        self.allow_deploy, self.hold, self.tender_parts_t = allow_deploy, hold, tender_parts_t
        self.skip_pass_check, self.nonce, self.sends = skip_pass_check, nonce, 0
        self.tick = self.epoch = self.start_tick = self.pulse_tick = None
        self.asm = {}            # assembly_id -> newest pulse row
        self.health = {}         # assembly_id -> {'h', 'tick', 'hist': deque[(tick, h)], 'unknown': n}
        self.node = {}           # node_id -> {'risks': deque, 'debris', 'impacts': set|None, 'trigger_tick'}
        self.low_price = {'beam': 0, 'compute': 0}
        self.want = {}           # assembly_id -> stow we want: {'tick', 'rules', 'label', 'node', 'health', 'done'}
        self.pending = {}        # idempotency key -> {'kind', 'ids', 'tick'}
        self.kits = {}           # kit_id -> {'node', 'site', 'health', 'label', 'stow_tick'}
        self.deployed = {}       # label -> {'tick', 'kit_id'}: deploys awaiting the post-repair health check (D4)
        self.blocked = {}        # kit_id -> last logged block reasons
        self.wrecks = set()      # our off-Earth assets at health <= 0.05: the only things scrap_assembly may name
        self.queued = {}         # command_id -> {'kit_id', 'node', 'label', 'execute_tick'}: deploys awaiting a pass
        self.seen = {}           # assembly_id -> first tick it was seen exposed (tender cycle age)
        self.names = dict(sites or {})   # label -> site program NAME (operator): the R9 sector
        self.sites = {}          # label -> SITE of the --kit record it came from (an edge-* id, or a name in a dry run)
        self.follow = {}         # label -> {'site', 'node', 'tick', 'asm', 'sends'}: bind/repair owed after a deploy
        for k in kits:
            self.kits[k['kit_id']] = dict(k, stow_tick=None)
            if k.get('site'):
                self.sites[k.get('label') or k['kit_id']] = k['site']
                if not is_edge(k['site']):
                    self.names.setdefault(k.get('label') or k['kit_id'], k['site'])

    # ---- helpers
    def _key(self, what):
        self.sends += 1
        return f'guard-{what}-{self.tick}-{self.nonce}{self.sends}'

    def _node(self, nid):
        return self.node.setdefault(nid, {'risks': deque(maxlen=self.cfg['risk_reads']), 'debris': None,
                                          'impacts': None, 'trigger_tick': None})

    def _median_risk(self, nid):
        r = self._node(nid)['risks']
        return statistics.median(r) if r else None

    def _sector(self, label):
        """The market an asset sells into: by the site program we know it runs, else by its label."""
        return site_sector(self.names.get(label)) or sector_of(label)

    def _price_low(self, label, ticks=None):
        """R9. An asset we cannot classify gets the stricter reading: either sector under its floor counts."""
        ticks = self.cfg['price_ticks'] if ticks is None else ticks
        sec = self._sector(label)
        return (self.low_price[sec] if sec else max(self.low_price.values())) >= ticks

    def _exposed(self, a):
        node = str(a.get('node_id') or '')
        return bool(node) and not node.startswith('earth') and not a.get('in_transit') \
            and 'lifter' not in str(a.get('label') or '').lower()

    def _tender_at(self, nid):
        """A deployed, working tender with parts at the node: repairs there are possible right now."""
        if self.tender_parts_t < self.cfg['tender_parts_min_t']:
            return False
        return any(_is_tender(a.get('label')) and a.get('node_id') == nid and self._exposed(a)
                   and (self.health.get(i, {}).get('h') or 0) >= 0.5 for i, a in self.asm.items())

    def _tender_kit(self, nid):
        """A stowed tender kit the guard is allowed to cycle (deploy -> repair -> repack)."""
        if self.tender_parts_t < self.cfg['tender_parts_min_t'] or not self.allow_deploy or self.hold:
            return None
        return next((k for k in self.kits.values() if k['node'] == nid and _is_tender(k.get('label'))
                     and (k.get('site') or k.get('carried'))), None)

    def _damaged(self, nid):
        return [i for i, a in self.asm.items() if a.get('node_id') == nid and self._exposed(a)
                and not _is_tender(a.get('label')) and i not in self.want and self.health[i]['unknown'] == 0
                and self.health[i]['h'] is not None
                and self.cfg['wreck_health'] < self.health[i]['h'] < self.cfg['repair_below']]

    # ---- one tick
    def step(self, obs):
        if obs.get('tick') is None:                           # a read without a tick: keep the state, do nothing
            return [], [{'tick': self.tick, 'asset': None, 'action': 'skip', 'rule': 'E0',
                         'inputs': {'note': 'this read carried no tick'}}]
        c, tick, out, batches = self.cfg, obs['tick'], [], []
        log = lambda action, rule, asset=None, **inputs: out.append(
            {'tick': tick, 'asset': asset, 'action': action, 'rule': rule, 'inputs': inputs})
        rollback = self.tick is not None and (tick < self.tick or (
            obs.get('epoch') is not None and self.epoch is not None and obs['epoch'] != self.epoch))
        lost = bool(obs.get('lost')) and self.tick is not None and not rollback
        if rollback or lost:                                  # R10; lost stream packets may hide a rollback or a receipt
            redo = [i for i, w in self.want.items() if w['tick'] >= self.tick - c['restow_window']]
            log('rollback' if rollback else 'lost_packets', 'R10', was_tick=self.tick, now_tick=tick,
                was_epoch=self.epoch, epoch=obs.get('epoch'), restow=redo)
            for i in redo:
                self.want[i].update(tick=tick, done=False, rules=sorted(set(self.want[i]['rules'] + ['R10'])))
            self.pending = {k: p for k, p in self.pending.items() if lost and p['kind'] == 'deploy_kit'}
        if rollback:
            self.pulse_tick, self.queued = None, {}
            for h in self.health.values():
                h['hist'].clear()
            for n in self.node.values():
                n['debris'] = None
            for k in self.kits.values():
                k['stow_tick'] = tick if k['stow_tick'] is not None else None
        if self.start_tick is None or rollback:
            self.start_tick = tick
        self.tick = tick
        if obs.get('epoch') is not None:                      # a read without an epoch must not erase the baseline
            self.epoch = obs['epoch']

        # pulse: health is recorded only when the pulse carries it
        fresh = obs.get('assemblies') is not None and obs.get('pulse_tick') is not None \
            and (self.pulse_tick is None or obs['pulse_tick'] > self.pulse_tick)
        if fresh:
            self.pulse_tick = obs['pulse_tick']
            self.asm = {a['assembly_id']: a for a in obs['assemblies'] if a.get('assembly_id')}
            for i, a in self.asm.items():
                h = self.health.setdefault(i, {'h': None, 'tick': None, 'hist': deque(maxlen=16), 'unknown': 0})
                if isinstance(a.get('health'), (int, float)):
                    h.update(h=float(a['health']), tick=self.pulse_tick, unknown=0)
                    h['hist'].append((self.pulse_tick, float(a['health'])))
                else:
                    h['unknown'] += 1
                if self._exposed(a):
                    self.seen.setdefault(i, self.pulse_tick)
                    self._landed(a.get('label'), asm=i)
        stale = tick - (self.pulse_tick if self.pulse_tick is not None else self.start_tick)

        # node reads: R1-R4, and R9 from the macro prices
        watched = {a['node_id'] for a in self.asm.values() if self._exposed(a)} | {k['node'] for k in self.kits.values()}
        node_rules = {}
        for nid in watched:
            n, read = self._node(nid), (obs.get('nodes') or {}).get(nid)
            rules = []
            if read:
                risk, debris = read.get('risk'), read.get('debris')
                if risk is not None:
                    n['risks'].append(risk)
                if debris is not None:
                    if n['debris'] is not None and debris - n['debris'] >= c['debris_jump_t']:
                        rules.append('R1')
                    if debris > c['debris_max_t']:
                        rules.append('R3')
                    n['debris'] = debris
                ids = {_impact_id(e) for e in obs.get('impacts') or [] if _impact_at(e, nid)}
                if n['impacts'] is not None and ids - n['impacts']:
                    rules.append('R2')
                n['impacts'] = ids if n['impacts'] is None else n['impacts'] | ids
            med = self._median_risk(nid)
            if med is not None and med > c['risk_median_max']:
                rules.append('R4')
            if rules:
                n['trigger_tick'] = tick
            node_rules[nid] = rules
        for sec, floor in c['price_min'].items():
            p = (obs.get('prices') or {}).get(sec)
            self.low_price[sec] = self.low_price[sec] + 1 if (p is not None and p < floor) else 0

        try:
            self._receipts(obs.get('receipts') or [], log)
        except Exception as e:                                # a receipt we cannot read must never stop the stows
            log('ALERT', 'E1', None, note=f'receipt handling failed: {type(e).__name__}: {str(e)[:120]}')
        for key, p in list(self.pending.items()):             # a send this old was superseded by its resend
            if p['kind'] != 'deploy_kit' and tick - p['tick'] > 3 * c['receipt_ticks']:
                del self.pending[key]

        # a queued deploy must not land in a node that has just triggered: cancel, and resend until an OK receipt
        for cmd, q in list(self.queued.items()):
            why = node_rules.get(q['node']) or (['R9'] if self._price_low(q.get('label')) else [])
            if why and not q.get('cancel'):
                q['cancel'] = why
            if not q.get('cancel'):
                continue
            over = q.get('execute_tick') is not None and tick > q['execute_tick'] + c['receipt_ticks']
            if over or q.get('cancels', 0) >= c['cancel_sends']:
                log('ALERT', 'E1', q['kit_id'], command_id=cmd, node=q['node'],
                    note='cancel of the queued deploy was never confirmed; if it deployed, the stow rules take it')
                del self.queued[cmd]
            elif not self._waiting('cancel_queued_command', cmd):
                key = self._key('cancel')
                q['cancels'] = q.get('cancels', 0) + 1
                self.pending[key] = {'kind': 'cancel_queued_command', 'ids': [cmd], 'tick': tick}
                batches.append((key, [{'kind': 'cancel_queued_command', 'command_id': cmd}]))
                log('cancel', q['cancel'][0], q['kit_id'], command_id=cmd, node=q['node'], rules=q['cancel'], key=key,
                    execute_tick=q.get('execute_tick'), send=q['cancels'])
            if q['kit_id'] in self.kits:
                self.kits[q['kit_id']]['stow_tick'] = tick

        # our own wrecks are scrapped, lifters included: a wreck shatters into debris. Scrap cannot be undone, so one
        # read at 0 is not enough: the read before it must also be low (a second wreck read, or health under 0.30)
        self.wrecks = set()
        for i, a in self.asm.items():
            h, node = self.health[i], str(a.get('node_id') or '')
            if node and not node.startswith('earth') and not a.get('in_transit') and h['unknown'] == 0 \
                    and h['h'] is not None and h['h'] <= c['wreck_health'] \
                    and len(h['hist']) >= 2 and h['hist'][-2][1] < c['wreck_prior_health']:
                self.wrecks.add(i)
                self.want.pop(i, None)
                if not self._waiting('scrap_assembly', i):
                    key = self._key('scrap')
                    self.pending[key] = {'kind': 'scrap_assembly', 'ids': [i], 'tick': tick}
                    batches.append((key, [{'kind': 'scrap_assembly', 'assembly_id': i}]))
                    log('scrap', 'W1', i, label=a.get('label'), node=node, health=h['h'], key=key)

        # per-asset rules -> the stows we want
        for i, a in self.asm.items():
            if not self._exposed(a) or i in self.wrecks:
                continue
            h, nid, label = self.health[i], a['node_id'], a.get('label')
            is_tender = _is_tender(label)
            tender = not is_tender and (self._tender_at(nid) or self._tender_kit(nid) is not None)
            rules = list(node_rules.get(nid, []))
            known = h['unknown'] == 0 and h['h'] is not None
            if known and h['h'] < (c['health_min_tender'] if tender else c['health_min']):
                rules.append('R6' if tender else 'R5')
            old = [(t, v) for t, v in h['hist'] if t <= h['hist'][-1][0] - c['slope_ticks']] if h['hist'] else []
            if old and (h['hist'][-1][1] - old[-1][1]) / (h['hist'][-1][0] - old[-1][0]) <= c['slope_max']:
                rules.append('R7')
            bucket = a.get('health_bucket')
            if h['unknown'] >= c['unknown_ticks'] or stale >= c['stale_ticks'] or (bucket and bucket != 'nominal'):
                rules.append('R8')
            if not is_tender and self._price_low(label):       # a tender earns nothing: it is never stowed on price
                rules.append('R9')
            dep = self.deployed.get(label)
            if dep and known and tick - dep['tick'] > c['receipt_ticks']:    # one tick more: the repair is a batch later
                if h['h'] < c['deploy_health_after_repair'] and tender:
                    rules.append('D4')
                del self.deployed[label]
            if is_tender and (not self._damaged(nid) or tick - self.seen.get(i, tick) >= c['tender_cycle_ticks']):
                rules.append('E4')                             # the tender is out only while it repairs
            if [r for r in rules if r != 'E4']:
                self._node(nid)['trigger_tick'] = tick
            w = self.want.get(i)
            if rules and (w is None or (w['done'] and tick - w.get('done_tick', tick) >= c['receipt_ticks'])):
                self.want[i] = {'tick': tick, 'rules': rules, 'label': label, 'node': nid, 'health': h['h'], 'done': False}
                log('stow', rules[0], i, label=label, node=nid, rules=rules, health=h['h'], health_known=known,
                    debris_t=self._node(nid)['debris'], median_risk=self._median_risk(nid), stale_ticks=stale)
            elif known and not is_tender and self._tender_at(nid) and h['h'] < c['repair_below'] \
                    and i not in self.want and not self._waiting('repair_assembly', i):
                key = self._key('repair')
                self.pending[key] = {'kind': 'repair_assembly', 'ids': [i], 'tick': tick}
                batches.append((key, [{'kind': 'repair_assembly', 'assembly_id': i}]))
                log('repair', 'R6', i, label=label, node=nid, health=h['h'], key=key)

        # E1/E2: every wanted stow still exposed goes out in ONE batch, first; resend after 2 ticks with no OK receipt
        stows, ids = [], []
        for i, w in list(self.want.items()):
            if tick - w['tick'] > c['restow_window'] and w['done']:
                del self.want[i]
                continue
            a = self.asm.get(i)
            if fresh and (a is None or not self._exposed(a)):
                if not w['done']:
                    w.update(done=True, done_tick=tick)
                    log('stow_confirmed', w['rules'][0], i, label=w['label'], by='gone from the pulse')
                continue
            if w['done'] and not (a and self._exposed(a)):
                continue
            if w['done'] and tick - w.get('done_tick', tick) < c['receipt_ticks']:
                continue                                       # the pulse may lag the OK receipt by a tick
            if w['done']:                                      # it is back in the pulse inside the window: stow again
                w['done'] = False
                log('restow', 'R10', i, label=w['label'], node=w['node'])
            if self._waiting('repack_assembly', i):
                continue
            if w.get('queued_until') is not None and tick <= w['queued_until'] + c['receipt_ticks']:
                continue                                       # the repack waits for its uplink pass: do not pile up
            h = self.health.get(i, {}).get('h')
            if h is not None and h < c['repack_floor']:        # E3
                if not w.get('alerted'):
                    w['alerted'] = True
                    log('ALERT', 'E3', i, label=w['label'], node=w['node'], health=h,
                        note='below the 0.50 repack floor: repair needs a tender; post tick and asset on issue #5')
                if self._tender_at(w['node']) and not self._waiting('repair_assembly', i):
                    key = self._key('repair')
                    self.pending[key] = {'kind': 'repair_assembly', 'ids': [i], 'tick': tick}
                    batches.append((key, [{'kind': 'repair_assembly', 'assembly_id': i}]))
            ids.append(i)
            stows.append({'kind': 'repack_assembly', 'assembly_id': i})
        if stows:
            key = self._key('stow')
            self.pending[key] = {'kind': 'repack_assembly', 'ids': ids, 'tick': tick}
            batches.insert(0, (key, stows))
            log('send_stow', 'E2', None, key=key, assets=ids)

        batches += self._followups(log)
        batches += self._deploys(node_rules, log)
        return batches, out

    def _followups(self, log):
        """After a deploy: bind the site program (and repair, with a tender at the node) by the new asm-* id.

        The docs take a label only for deploy_kit, so nothing is sent before the receipt or the pulse gave the id."""
        c, out = self.cfg, []
        for label, f in list(self.follow.items()):
            i = f.get('asm')
            if self.tick - f['tick'] > c['restow_window'] or (i and (i in self.want or i in self.wrecks)):
                del self.follow[label]                         # it never landed, or it is being stowed again
                continue
            if not i or self._waiting('bind_site_autonomy', i):
                continue
            if f['sends'] >= c['follow_sends']:
                log('bind_unconfirmed', 'E1', i, label=label, site=f['site'], sends=f['sends'],
                    note='no receipt matched the bind; the kit carries the program it was packed with')
                del self.follow[label]
                continue
            key = self._key('bind')
            f['sends'] += 1
            actions = [{'kind': 'bind_site_autonomy', 'assembly_id': i, 'program_id': f['site']}]
            self.pending[key] = {'kind': 'bind_site_autonomy', 'ids': [i], 'tick': self.tick, 'label': label}
            repair = not _is_tender(label) and self._tender_at(f['node']) and not self._waiting('repair_assembly', i)
            if repair:
                actions.append({'kind': 'repair_assembly', 'assembly_id': i})
                self.pending[key + ':repair'] = {'kind': 'repair_assembly', 'ids': [i], 'tick': self.tick}
            out.append((key, actions))
            log('bind', 'D6', i, label=label, site=f['site'], repair=repair, key=key, send=f['sends'])
        return out

    def _waiting(self, kind, asset):
        return any(p['kind'] == kind and asset in p['ids'] and self.tick - p['tick'] < self.cfg['receipt_ticks']
                   for p in self.pending.values())

    def _receipts(self, receipts, log):
        """Receipts carry no idempotency key: match the asset id or label in the summary as a whole word, and only a
        summary that fits the kind we sent, oldest send first. A receipt that only says "queued" confirms nothing."""
        for r in receipts:
            text = str(r.get('summary') or '')
            rtick = r.get('tick') if r.get('tick') is not None else self.tick
            deferred = bool(r.get('command_id')) and not r.get('created_id') \
                and not (r.get('execute_tick') is not None and r['execute_tick'] <= rtick)
            if r.get('command_id') and not text:              # a command_queued packet: no summary, no ok
                self._queued_packet(r, log)
                continue
            for key, p in sorted(self.pending.items(), key=lambda kv: kv[1]['tick']):
                if not _fits(p['kind'], text, r):
                    continue
                label_of = lambda i: (self.want.get(i) or {}).get('label') or (self.asm.get(i) or {}).get('label')
                hit = [i for i in p['ids'] if _named(text, i) or _named(text, label_of(i))]
                if not hit and not _named(text, p.get('label')):
                    continue
                for i in hit or p['ids']:
                    log('receipt', 'E1', i, key=key, kind=p['kind'], ok=bool(r.get('ok')), summary=text[:160],
                        queued=deferred)
                    if p['kind'] == 'repack_assembly' and i in self.want and deferred:
                        self.want[i]['queued_until'] = r.get('execute_tick') if r.get('execute_tick') is not None \
                            else self.tick + self.cfg['receipt_ticks']
                    elif p['kind'] == 'repack_assembly' and r.get('ok') and i in self.want:
                        w = self.want[i]
                        w.update(done=True, done_tick=self.tick)
                        kit = r.get('created_id')
                        if isinstance(kit, str) and kit.startswith('kit-'):
                            self.kits[kit] = {'kit_id': kit, 'node': w['node'], 'label': w['label'], 'health': w['health'],
                                              'site': self.sites.get(w['label']), 'carried': True,
                                              'stow_tick': self.tick}   # it was running a program when we packed it
                    elif p['kind'] == 'cancel_queued_command' and r.get('ok') and i in self.queued:
                        q = self.queued.pop(i)
                        self.follow.pop(q.get('label'), None)
                        if q['kit_id'] in self.kits:
                            self.kits[q['kit_id']]['stow_tick'] = self.tick
                    elif p['kind'] == 'bind_site_autonomy' and r.get('ok') and not deferred:
                        self.follow.pop(p.get('label'), None)
                    if r.get('ok') and not deferred:           # a refusal keeps the send pending: resend in 2 ticks
                        p['ids'] = [x for x in p['ids'] if x != i]
                if p['kind'] == 'deploy_kit':
                    if deferred:                               # deferred to the next uplink pass: still cancellable
                        self.queued[r['command_id']] = {
                            'kit_id': p['kit_id'], 'label': p['label'], 'execute_tick': r.get('execute_tick'),
                            'node': r.get('target_node') or (self.kits.get(p['kit_id']) or {}).get('node')}
                    elif r.get('ok'):
                        made = r.get('created_id')
                        self._landed(p['label'], p['kit_id'], made if str(made).startswith('asm-') else None)
                    else:                                      # refused: the dwell starts again, no deploy every tick
                        self.follow.pop(p['label'], None)
                        if p['kit_id'] in self.kits:
                            self.kits[p['kit_id']]['stow_tick'] = self.tick
                    p['ids'] = []
                if not p['ids']:
                    self.pending.pop(key, None)                # _landed may have removed it already
                break

    def _queued_packet(self, r, log):
        """command_queued: attach it to our oldest pending deploy for that node, so a later trigger can cancel it."""
        node = r.get('target_node')
        for key, p in sorted(self.pending.items(), key=lambda kv: kv[1]['tick']):
            kit_node = (self.kits.get(p.get('kit_id')) or {}).get('node')
            if p['kind'] == 'deploy_kit' and (node is None or kit_node is None or kit_node == node):
                self.queued[r['command_id']] = {'kit_id': p['kit_id'], 'label': p['label'], 'node': node or kit_node,
                                                'execute_tick': r.get('execute_tick')}
                log('receipt', 'E1', p['kit_id'], key=key, kind=p['kind'], ok=True, queued=True,
                    command_id=r['command_id'], execute_tick=r.get('execute_tick'))
                self.pending.pop(key, None)
                return
        for i, w in self.want.items():                        # else it is a stow of ours waiting for its pass
            if not w['done'] and (node is None or w['node'] == node) and self._waiting('repack_assembly', i):
                w['queued_until'] = r.get('execute_tick') if r.get('execute_tick') is not None \
                    else self.tick + self.cfg['receipt_ticks']

    def _landed(self, label, kit_id=None, asm=None):
        """A deploy is done when its receipt is OK or its label shows up in the pulse; either one gives the asm-* id."""
        if asm and label in self.follow and not self.follow[label].get('asm'):
            self.follow[label]['asm'] = asm
        for cmd, q in list(self.queued.items()):
            if q['label'] == label:
                kit_id = kit_id or q['kit_id']
                del self.queued[cmd]
        for key, p in list(self.pending.items()):
            if p['kind'] == 'deploy_kit' and p['label'] == label:
                kit_id = kit_id or p['kit_id']
                del self.pending[key]
        if kit_id and kit_id in self.kits:
            if self.kits[kit_id].get('site'):
                self.sites[label] = self.kits[kit_id]['site']
            del self.kits[kit_id]
            self.deployed[label] = {'tick': self.tick, 'kit_id': kit_id}
            self._forget_stow(label)

    def _forget_stow(self, label):
        """We are deploying this label ourselves: its finished stow must not be read as "it came back, stow again"."""
        for i, w in list(self.want.items()):
            if w['label'] == label and w['done']:
                del self.want[i]

    def _busy(self, kit_id):
        return any(p['kind'] == 'deploy_kit' and p['kit_id'] == kit_id for p in self.pending.values()) \
            or any(q['kit_id'] == kit_id for q in self.queued.values())

    def _tender_cycle(self, k, node_rules, log):
        """E4: deploy the tender; the repair rule fixes the damaged assets (by id) once it shows in the pulse, and the
        E4 stow rule packs it again."""
        nid, label = k['node'], k.get('label') or k['kit_id']
        hurt = self._damaged(nid)
        since = self.tick - (k['stow_tick'] if k['stow_tick'] is not None else self.start_tick)
        if not hurt or not self._kit_at_node(k) or node_rules.get(nid) or self._tender_kit(nid) is None \
                or (k['stow_tick'] is not None and since < self.cfg['receipt_ticks']):
            return []
        key = self._key('tender')
        self.pending[key] = {'kind': 'deploy_kit', 'ids': [k['kit_id']], 'tick': self.tick, 'kit_id': k['kit_id'],
                             'label': label}
        self._forget_stow(label)
        self._owe(label, k, log)
        log('tender_cycle', 'E4', k['kit_id'], node=nid, label=label, repair=hurt, key=key)
        return [(key, [{'kind': 'deploy_kit', 'kit_id': k['kit_id'], 'label': label}])]

    def _owe(self, label, k, log):
        """Remember the bind owed to this deploy. Only an edge-* id is ever bound: the server does not bind by name."""
        self.follow.pop(label, None)
        if is_edge(k.get('site')):
            self.follow[label] = {'site': k['site'], 'node': k['node'], 'tick': self.tick, 'asm': None, 'sends': 0}
        else:
            log('bind_skipped', 'D6', k['kit_id'], label=label, site=k.get('site'),
                note='no edge-* id for this kit: nothing is bound, it keeps the program it was packed with '
                     '(a live bind needs SITE = the edge-* id in --kit)')

    def _kit_at_node(self, k):
        """D7 (Leo's agent, 14:45 PT): a kit is at its node only if the guard stowed it there itself, or one of our lifters
        sits at that node and is not in transit (it carried the kit up). Without this, a --kit spec for a kit still on
        the Woomera pad would be deployed on Earth the moment the orbital node calmed down."""
        if k.get('stow_tick') is not None:
            return True
        return any(a.get('node_id') == k['node'] and not a.get('in_transit') and 'lifter' in str(a.get('label') or '').lower()
                   for a in self.asm.values())

    def _deploys(self, node_rules, log):
        c, tick, batches = self.cfg, self.tick, []
        for kit_id, k in list(self.kits.items()):
            if self._busy(kit_id):
                continue
            if _is_tender(k.get('label')):
                batches += self._tender_cycle(k, node_rules, log)
                continue
            nid, why = k['node'], []
            if not self.allow_deploy:
                why.append('--allow-deploy not set')
            if self.hold:
                why.append('team spend HOLD is on')
            last = self._node(nid)['trigger_tick']
            quiet = tick - max(last if last is not None else self.start_tick, self.start_tick)
            if node_rules.get(nid) or quiet < c['deploy_quiet_ticks'] or self._price_low(k.get('label'), 1):
                why.append(f'D1 quiet {quiet}/{c["deploy_quiet_ticks"]} ticks')
            med, debris = self._median_risk(nid), self._node(nid)['debris']
            if debris is None or med is None or len(self._node(nid)['risks']) < c['risk_reads'] \
                    or debris > c['deploy_debris_max_t'] or med > c['deploy_risk_median_max']:
                why.append(f'D2 debris {debris} t, median risk {med}')
            since = tick - (k['stow_tick'] if k['stow_tick'] is not None else self.start_tick)
            if since < c['deploy_dwell_ticks']:
                why.append(f'D3 dwell {since}/{c["deploy_dwell_ticks"]} ticks')
            if not self._tender_at(nid) and (k.get('health') is None or k['health'] < c['deploy_kit_health']):
                why.append(f'D4 kit health at stow {k.get("health")} < {c["deploy_kit_health"]} and no tender')
            in_pass = any(a.get('node_id') == nid and a.get('link_tier') == 'high_gain_pass' for a in self.asm.values())
            if not in_pass and not self.skip_pass_check:
                why.append('D5 no own asset at the node reports high_gain_pass')
            if not (k.get('site') or k.get('carried')):
                why.append('D6 no site program known for this bus')
            if not self._kit_at_node(k):
                why.append(f'D7 kit not seen at {nid} (no lifter of ours there, not stowed there by the guard)')
            if why:
                if self.blocked.get(kit_id) != [w.split(' ')[0] for w in why]:
                    self.blocked[kit_id] = [w.split(' ')[0] for w in why]
                    log('deploy_blocked', why[0].split(' ')[0], kit_id, node=nid, reasons=why)
                continue
            label, key = k.get('label') or kit_id, self._key('deploy')
            self.pending[key] = {'kind': 'deploy_kit', 'ids': [kit_id], 'tick': tick, 'kit_id': kit_id, 'label': label}
            self.blocked.pop(kit_id, None)
            self._forget_stow(label)
            self._owe(label, k, log)
            batches.append((key, [{'kind': 'deploy_kit', 'kit_id': kit_id, 'label': label}]))
            log('deploy', 'D1-D6', kit_id, node=nid, label=label, site=k.get('site'), key=key, kit_health=k.get('health'),
                debris_t=debris, median_risk=med)
        return batches


class Feed:
    """Turns the three free reads into one obs per loop."""

    def __init__(self, io):
        self.io, self.last_seq = io, 0

    def read(self):
        cursor, packets, lost, restarted, s = self.last_seq, [], False, False, {}
        for page in range(CFG['stream_pages']):                 # every page of this poll (has_more), not just the first
            s = self.io.get('/v1/company/stream', {'after_seq': cursor, 'limit': 1000})
            if (s.get('latest_seq') or 0) < cursor and not restarted:   # the stream restarted: read it from the start
                cursor, packets, restarted = 0, [], True
                continue
            low = s.get('min_available_seq') if s.get('min_available_seq') is not None \
                else s.get('buffer_evicted_before_seq')
            if page == 0 and cursor and isinstance(low, int) and cursor + 1 < low:
                lost = True                                     # packets between our cursor and the buffer are gone
            got = s.get('packets') or []
            packets += got
            cursor = max([cursor] + [p['seq'] for p in got if isinstance(p.get('seq'), int)])
            if not s.get('has_more') or not got:
                break
        pulses = [p for p in packets if p.get('kind') == 'telemetry_pulse']
        cat = self.io.get('/v1/catalog')
        self.last_seq = cursor                                  # only now: a failed poll is read again in full
        nodes = cat.get('nodes') or []
        nodes = nodes.values() if isinstance(nodes, dict) else nodes
        sectors = (cat.get('macro_economy') or {}).get('sectors') or {}
        price = lambda sid: (sectors.get(sid) or {}).get('clearing_price_usd')
        rows = (pulses[-1].get('data') or {}).get('assemblies') if pulses else None
        tick = s.get('current_tick') if s.get('current_tick') is not None else cat.get('tick')
        return {'tick': tick, 'epoch': s.get('stream_epoch'), 'lost': lost,
                'pulse_tick': pulses[-1].get('tick') if pulses else None,
                'assemblies': rows if isinstance(rows, list) else None,   # a pulse without the list is no pulse
                'receipts': [dict(p.get('data') or {}, tick=p.get('tick')) for p in packets
                             if p.get('kind') in ('action_receipt', 'command_queued')],
                'nodes': {n['id']: {'risk': n.get('collision_risk_pct'), 'debris': n.get('orbital_debris_t')}
                          for n in nodes if isinstance(n, dict) and n.get('id')},
                'impacts': cat.get('recent_impacts') or [],
                'prices': {'beam': price('beamed_energy'), 'compute': price('orbital_compute')}}


def run_once(guard, feed, io, write):
    batches, decisions = guard.step(feed.read())
    for d in decisions:
        write(d)
    for key, actions in batches:
        io.send(key, actions, wrecks=guard.wrecks)
    return decisions


def _lock(path):
    import fcntl
    os.makedirs(os.path.dirname(path), exist_ok=True)
    f = open(path, 'a+')
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.seek(0)
        sys.exit(f'guard_v2: another guard holds {path} ({f.read().strip()}); only one instance may run')
    return f


def parse_kit(text):
    kit_id, node, site, health, *label = text.split(':')
    return {'kit_id': kit_id, 'node': node, 'site': site or None, 'health': float(health) if health else None,
            'label': label[0] if label else kit_id}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--dry', action='store_true', help='decide and log, send nothing')
    p.add_argument('--operator', help='who is running it (required when not --dry; post it on issue #5)')
    p.add_argument('--allow-deploy', action='store_true', help='allow deploy_kit + bind (needs Leo\'s OK; never under HOLD)')
    p.add_argument('--kit', action='append', default=[], metavar='KIT:NODE:SITE:HEALTH[:LABEL]',
                   help='a stowed kit the guard may redeploy, e.g. kit-38028:leo_return:edge-41631:0.65:compute-lt2; '
                        'SITE is the edge-* id upload_site_autonomy returned (a name only in a dry run)')
    p.add_argument('--tender-parts-t', type=float, default=0.0, help='structural_parts at the tender node (not visible for free)')
    p.add_argument('--skip-pass-check', action='store_true', help='waive D5 (the server queues the batch for the next pass)')
    p.add_argument('--site', action='append', default=[], metavar='LABEL=PROGRAM',
                   help='site program NAME an asset runs, e.g. beam-1=beam_site_v1b (only for the R9 sector)')
    p.add_argument('--price-floor', action='append', default=[], metavar='SECTOR=USD',
                   help='R9 break-even floor for beam or compute, e.g. beam=120 (default beam 250, compute 200)')
    p.add_argument('--every', type=float, default=2.5, help='seconds between reads (1 tick = 2.5 s)')
    p.add_argument('--log', default=LOG_PATH)
    a = p.parse_args(argv)
    if not a.dry and not a.operator:
        p.error('--operator NAME is required when not --dry')
    kits = [parse_kit(k) for k in a.kit]
    named = [f'{k["kit_id"]} (SITE {k.get("site")!r})' for k in kits if not is_edge(k.get('site'))]
    if named and a.allow_deploy and not a.dry:
        p.error('--allow-deploy binds by the edge-* id upload_site_autonomy returned, not by a program name; '
                'give SITE as edge-N in --kit for: ' + ', '.join(named))
    import spacerace
    from spacerace.client import Client
    lock = _lock(LOCK_PATH)
    lock.truncate(0)
    lock.write(f'pid {os.getpid()} operator {a.operator or "dry-run"} since {time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}\n')
    lock.flush()
    client = Client()
    io = Io(lambda method, path, params=None, json=None: client.request(method, path, params=params, json=json),
            allow_deploy=a.allow_deploy, dry=a.dry)
    floors = dict(CFG['price_min'])
    for text in a.price_floor:
        sector, _, usd = text.partition('=')
        if sector not in floors:
            p.error(f'--price-floor {text}: sector must be one of {sorted(floors)}')
        floors[sector] = float(usd)
    guard = Guard(cfg={'price_min': floors}, allow_deploy=a.allow_deploy, hold=spacerace.HOLD,
                  kits=kits, tender_parts_t=a.tender_parts_t,
                  skip_pass_check=a.skip_pass_check, nonce=f'{int(time.time()):x}-',
                  sites=dict(t.split('=', 1) for t in a.site if '=' in t))
    os.makedirs(os.path.dirname(os.path.abspath(a.log)), exist_ok=True)

    def write(d):
        line = json.dumps(dict(d, kind='guard', dry=a.dry, operator=a.operator), sort_keys=True)
        print(line, flush=True)
        with open(a.log, 'a') as f:
            f.write(line + '\n')

    print(f'guard_v2: dry={a.dry} allow_deploy={a.allow_deploy} hold={spacerace.HOLD} kits={list(guard.kits)} '
          f'sites={guard.sites} price_floor={floors}', flush=True)
    if named:
        write({'tick': None, 'asset': None, 'action': 'note', 'rule': 'D6', 'inputs': {
            'kits': named, 'note': 'SITE is not an edge-* id: nothing would be bound; a live deploy needs the edge id'}})
    feed, errors = Feed(io), 0
    while True:
        try:
            run_once(guard, feed, io, write)
            errors = 0
        except PermissionError:
            raise
        except Exception as e:
            errors += 1
            print(f'guard_v2 error {errors}/5: {type(e).__name__}: {str(e)[:160]}', file=sys.stderr, flush=True)
            if errors >= 5:
                write({'tick': guard.tick, 'asset': None, 'action': 'ALERT', 'rule': 'exit',
                       'inputs': {'note': 'guard exiting after 5 consecutive errors: assets are UNGUARDED'}})
                sys.exit(2)
        time.sleep(a.every)


if __name__ == '__main__':
    main()
