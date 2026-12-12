"""In-orbit fleet guardian (builder 'health'): stream packets in, fixed-key corrective action batches out.

plan(packets) reads telemetry_pulse (health, bus_temp_k, battery_kwh, power_ratio, has_fault, link_tier),
event (TELEMETRY ANOMALY coolant_loop / SEL / SEU, thermal_runaway) and action_receipt packets, and proposes:
  - repair_assembly when health < REPAIR_BELOW (~$180 per health %),
  - set_policy duty_cycle cuts when the bus runs hot or power is short,
  - upload + bind_site_autonomy of the hardened site program when an assembly shows no site bind or reports an anomaly.
Only assemblies labelled 'fleet-*' unless include_team. Pure: no network, no DB; scripts/fleet_health.py posts.
Each proposal carries (ref_id, step, target_tick) for control.dispatch, so its idempotency key is deterministic.
"""
import re

REPAIR_BELOW = 0.85
REPAIR_USD_PER_PCT = 180.0
WRECK_AT = 0.05             # health <= this is a wreck (/docs/actions scrap_assembly); repair is not proposed
HOT_K = 345.0               # compute_site_v1 halves duty above this
CRIT_K = 375.0              # thermal runaway damage at 395 K
LOW_POWER = 0.9             # power_ratio below this = brownout
WINDOW = 32                 # ticks; repair/duty keys repeat at most once per window (~80 s at 2.5 s/tick)
FLEET_PREFIX = 'fleet-'
SITE_PROGRAM = 'compute_site_v1'

ASM_RE = re.compile(r'\b(asm[-_][\w-]+)')
LABEL_RE = re.compile(r'\bon ([\w.-]+) \((asm[-_][\w-]+)\)')
ANOMALY_RE = re.compile(r'TELEMETRY ANOMALY \[(\w+)\]|\bSEL\b|\bSEU\b|thermal', re.I)


def unpack(p):
    """(kind, tick, data) for a packet as stored by ingest ({kind, tick, payload}) or as sent ({kind, tick, data})."""
    kind = p.get('kind') or p.get('type')
    d = p.get('payload', p)
    if isinstance(d, dict) and isinstance(d.get('data'), dict):
        d = d['data']
    d = d if isinstance(d, dict) else {}
    tick = p.get('tick') if p.get('tick') is not None else d.get('tick')
    return kind, tick, d


def scan(packets):
    """-> (assemblies by id from the latest pulses, anomalies, ids with a site-bind receipt, last tick)."""
    asms, anomalies, bound, last = {}, [], set(), 0
    for p in packets:
        kind, tick, d = unpack(p)
        last = max(last, tick or 0)
        if kind == 'telemetry_pulse':
            for a in d.get('assemblies') or []:
                if a.get('assembly_id'):
                    asms[a['assembly_id']] = dict(asms.get(a['assembly_id'], {}), **a, tick=tick)
        elif kind == 'event':
            msg = str(d.get('message', ''))
            m = ANOMALY_RE.search(msg + ' ' + str(d.get('category', '')))
            ids = ASM_RE.findall(msg)
            if m and ids:
                lm = LABEL_RE.search(msg)
                anomalies.append({'tick': tick, 'assembly_id': ids[0], 'label': lm.group(1) if lm else None,
                                  'code': (m.group(1) or m.group(0)).lower(), 'message': msg})
        elif kind == 'action_receipt' and d.get('ok'):
            s = str(d.get('summary', ''))
            # ponytail: receipt summaries are free text; a site bind is any ok receipt naming the asm and 'site'.
            if 'site' in s.lower():
                bound.update(ASM_RE.findall(s))
    return asms, anomalies, bound, last


def _off_earth(a):
    return not a.get('in_transit') and not str(a.get('node_id', '')).startswith('earth')


def plan(packets, include_team=False, site_program=SITE_PROGRAM, site_source=None):
    """Proposals [{assembly_id, label, step, reason, actions, est_cost_usd, ref_id, target_tick}] for the fleet."""
    asms, anomalies, bound, last = scan(packets)
    window = last // WINDOW * WINDOW
    labels = {i: a.get('label') or '' for i, a in asms.items()}
    for an in anomalies:
        labels.setdefault(an['assembly_id'], an['label'] or '')

    def mine(i):
        return include_team or labels.get(i, '').startswith(FLEET_PREFIX)

    out = []

    def add(i, step, reason, actions, cost=0.0, target_tick=window):
        out.append({'assembly_id': i, 'label': labels.get(i, ''), 'step': step, 'reason': reason,
                    'actions': actions, 'est_cost_usd': round(cost, 2),
                    'ref_id': 'fleet-health:' + i, 'target_tick': target_tick})

    for i, a in sorted(asms.items()):
        if not mine(i) or not _off_earth(a) or a.get('link_tier') == 'occluded_blackout':
            continue  # in orbit only: pad/transit assemblies are the launch pipeline's job
        h = a.get('health')
        if isinstance(h, (int, float)) and WRECK_AT < h < REPAIR_BELOW:
            add(i, 'repair', f'health {h:.2f} < {REPAIR_BELOW}', [{'kind': 'repair_assembly', 'assembly_id': i}],
                (1.0 - h) * 100 * REPAIR_USD_PER_PCT)
        t, pr = a.get('bus_temp_k'), a.get('power_ratio')
        duty = None
        if isinstance(t, (int, float)) and t >= CRIT_K:
            duty, why = 0.2, f'bus {t:.1f} K >= {CRIT_K}'
        elif isinstance(t, (int, float)) and t >= HOT_K:
            duty, why = 0.5, f'bus {t:.1f} K >= {HOT_K}'
        elif isinstance(pr, (int, float)) and pr < LOW_POWER:
            duty, why = 0.6, f'power_ratio {pr:.2f} < {LOW_POWER} (battery {a.get("battery_kwh")} kWh)'
        if duty is not None:
            add(i, f'duty-{duty}', why, [{'kind': 'set_policy', 'assembly_id': i, 'duty_cycle': duty}])

    rebind = {}
    for i, a in asms.items():
        if mine(i) and _off_earth(a) and i not in bound and a.get('link_tier') != 'occluded_blackout':
            rebind[i] = 'no site-autonomy bind seen in the stream'
    for an in anomalies:
        if mine(an['assembly_id']):
            rebind[an['assembly_id']] = f'anomaly {an["code"]} at tick {an["tick"]}: {an["message"][:120]}'
    for i, why in sorted(rebind.items()):
        acts = [{'kind': 'bind_site_autonomy', 'assembly_id': i, 'program_id': site_program}]
        if site_source:
            acts.insert(0, {'kind': 'upload_site_autonomy', 'name': site_program, 'source': site_source})
        # target_tick 0: one rebind per (assembly, program) ever; a new program name gives a new key.
        add(i, 'rebind:' + site_program, why, acts, target_tick=0)
    return out


def handles_coolant(source):
    """True when a site program reads the coolant loop pressures (so it can isolate a leaking loop)."""
    return bool(source) and 'loop_a_kpa' in source
