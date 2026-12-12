"""Opportunity executor: turns one opportunity into actions / mission commands, but only inside the hard limits.

    from executor import execute, check
    execute(opp, ctx) -> {'status': 'done'|'refused'|'unknown'|'waiting', 'reasons': [...], 'sent': [...]}

ctx = {tick, cash, nev, book_at_risk, hold, stopped, grants, state, window_open(node)->bool, pad_foreign: [...],
       tenders_at?: [node, ...], labels?: [asset labels, free stream], built_blueprints?: [bp ids],
       post_actions(body)->(status, json), run(cmd)->(code, out)}
opp carries opportunities.py's structured fields (rfp_id/payout_cap_usd/deadline_tick/service/node; rideshare id,
tonnes, usd_per_t, lifter, proposal; zero_g inputs [{commodity, tonnes, usd_per_t, order_id}]; fleet kit 'beam1',
site, site_id, tag_prefix). A missing field refuses with a reason. Fleet: the first unit of the never-built bp-44947
runs `fly.py build --kit beam1` alone and waits for its receipt (label beam1-kit-<tag>) before any launch.
`stopped` may be a bool or a callable (re-read before every step). `state` is mutated in place; the caller persists it.

Every limit lives in check(), used by every kind. Nothing here reads an endpoint: it only POSTs company actions through
ctx['post_actions'] and runs whitelisted mission scripts through ctx['run']. Grants (approvals.json, written by a human):
    {"opportunities": {"rfp": {"max_usd": 50000, "until_tick": 9000},
                       "rideshare": {"max_usd": 0, "until_tick": 9000},
                       "zero_g": {"max_usd": 700000, "until_tick": 9000},
                       "fleet": {"max_usd": 1000000, "max_units": 3, "until_tick": 9000, "site_id": "edge-42686",
                                 "tender": false}}}
max_usd is cumulative per kind (state['spent'][kind]). A failed or timed-out step marks the opportunity unknown and
blocks its kind (state['blocked'][kind]) until a human deletes that entry after reading the receipts.
"""
import os
import re
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
sys.path.insert(0, ROOT)
from spacerace.control import idempotency_key  # noqa: E402

STOP = os.path.join(ROOT, 'data', 'STOP')
CASH_FLOOR = 1_500_000
MAX_LOSS_FRAC = 0.20          # worst-case loss of the step <= 20 % NEV
MAX_BOOK_FRAC = 0.35          # off-Earth book at risk after the step <= 35 % NEV
WRECK = 0.05                  # salvage share of a lost asset (profit_watch.WRECK)
RIDESHARE_MIN_PER_T = 26_000
RFP_MARGIN = 1.15
RFP_BOND = 0.10               # submit_rfp_bid escrows 10 % of ask_payout
RFP_FLOOR, RFP_TARGET = 0.35, 0.90   # ask must be 35-100 % of the ceiling; we ask >= 90 % of it
LIFTER_FUEL = 284_000         # new starter lifter + fuel (profit_watch.LIFTER_FUEL)
BEAM1_KIT = 101_000           # bp-44947: frame_orbital + 1 solar_power_transmitter + radiator, ~7.8 t
FLEET_KIT, FLEET_BP = 'beam1', 'bp-44947'   # the 2-transmitter 'beam' kit (bp-39495) is vacuum_only: unbuildable
TENDER_COST = 291_000         # preflight.COST_USD['tender']
ZEROG_FIXED = 100_000 + 3_000 + LIFTER_FUEL + 61_000   # factory kit + stands + lifter/fuel + capsule (docs/ZEROG.md)
ZEROG_NEED_T = {'refined_rare': 0.75, 'water_ice': 2.4}  # 3 batches ride with the kit (0.25 / 0.8 t per batch)
ZEROG_NODE = 'leo_return'     # spacerace.zerog.FACTORY_NODE
ZEROG_LIFTER = 'zerog-lifter-1'
BEAM_SITE = 'beam_site_v1b'
LAUNCH_KINDS = ('zero_g', 'fleet')
# Exact action fields (docs/server/actions.md): an unknown field rejects the whole batch.
FIELDS = {'submit_rfp_bid': {'rfp_id', 'ask_payout'},
          'publish_service_listing': {'service_kind', 'node_id', 'unit_price', 'capacity', 'description', 'destination_node'},
          'accept_p2p_contract': {'contract_id'},
          'post_market_order': {'node_id', 'commodity', 'side', 'limit_price', 'quantity', 'ttl_ticks'}}
ACTIONS_BY_KIND = {'rfp': {'submit_rfp_bid'}, 'rideshare': {'publish_service_listing', 'accept_p2p_contract'},
                   'zero_g': {'post_market_order'}, 'fleet': set()}
# Mission scripts and phases we may run. Never fly.py status (metered /state), never a test stand.
SCRIPTS = {'scripts/preflight.py': None, 'scripts/fly.py': {'build', 'launch'},
           'scripts/zerog_factory.py': {'build', 'launch', 'deploy'}, 'scripts/tender_mission.py': None}
FORBIDDEN = ('telemetry', '/state', 'stand', 'status')


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _stopped(ctx):
    s = ctx.get('stopped')
    return bool(s() if callable(s) else s) or os.path.exists(STOP)


def _book(ctx):
    st = ctx['state']
    for k in ('executed', 'spent', 'blocked'):
        st.setdefault(k, {})
    st.setdefault('fleet_tags', [])
    return st


def _grant(ctx, kind):
    g = (ctx.get('grants') or {}).get('opportunities', {})
    g = g.get(kind) if isinstance(g, dict) else None
    return g if isinstance(g, dict) else None


def _cmd_ok(cmd):
    if len(cmd) < 2 or cmd[0] != 'python3' or cmd[1] not in SCRIPTS:
        return False
    phases = SCRIPTS[cmd[1]]
    if phases is not None and (len(cmd) < 3 or cmd[2] not in phases):
        return False
    return not any(w in str(a).lower() for a in cmd[2:] for w in FORBIDDEN)


# ---- per-kind plans: what would be sent and what it puts at risk ------------------------------------------------
# Field names are opportunities.py's structured ones; the older nested shapes ({'rfp': {...}}, {'proposal': {...}})
# still read as a fallback. A missing required field is a refusal reason, never a crash.
def _get(d, *names):
    for n in names:
        v = d.get(n) if isinstance(d, dict) else None
        if v not in (None, ''):
            return v
    return None


def _plan_rfp(opp, ctx):
    r = opp.get('rfp') or {}
    rid = _get(opp, 'rfp_id') or _get(r, 'id')
    cap = _num(_get(opp, 'payout_cap_usd') or _get(r, 'ceiling', 'payout'))
    cost, dl = _num(opp.get('cost_usd')), _num(_get(opp, 'deadline_tick') or _get(r, 'bid_deadline_tick'))
    p = dict(id=str(rid or ''), node=_get(opp, 'node'), steps=[], why=[])
    miss = [n for n, v in (('rfp_id', rid), ('payout_cap_usd', cap), ('cost_usd', cost), ('deadline_tick', dl)) if v is None]
    if miss or cap <= 0:
        return dict(p, why=['rfp missing or bad: ' + ', '.join(miss or ['payout_cap_usd <= 0'])])
    if ctx['tick'] >= dl:
        p['why'].append('bid deadline passed')
    if r.get('my_bid') or opp.get('my_bid'):
        p['why'].append('already bid')
    ask = max(cost * RFP_MARGIN, RFP_TARGET * cap, RFP_FLOOR * cap)
    if ask > cap:
        p['why'].append(f'cost x {RFP_MARGIN} = ${cost * RFP_MARGIN:,.0f} above the ceiling ${cap:,.0f}')
    if not opp.get('asset_ready'):
        mg = _grant(ctx, str(_get(opp, 'mission', 'service') or ''))
        if not (mg and _num(mg.get('max_usd')) is not None and _num(mg['max_usd']) >= cost
                and ctx['tick'] <= (_num(mg.get('until_tick')) or -1)):
            p['why'].append('no service asset and no approved fundable mission')
    bond = round(RFP_BOND * ask, 2)
    p['steps'] = [('post', 'bid', [{'kind': 'submit_rfp_bid', 'rfp_id': p['id'], 'ask_payout': round(ask, 2)}])]
    return dict(p, spend=bond, loss=bond, book_add=0.0)


def _plan_rideshare(opp, ctx):
    lifter, prop = opp.get('lifter'), opp.get('proposal') or {}
    lifter = lifter if isinstance(lifter, dict) else {'label': lifter} if lifter else {}
    p = dict(node=None, spend=0.0, loss=0.0, book_add=0.0, why=[], steps=[])
    tonnes = _num(_get(opp, 'tonnes'))
    cap_t = _num(lifter.get('capacity_t')) or tonnes or 0.0
    oid = str(opp.get('id') or '')   # opportunities.py: 'p2p-<contract_id>' or 'listing-<listing_id>'
    cid = _get(opp, 'proposal_id', 'contract_id') or _get(prop, 'contract_id') or (oid[4:] if oid.startswith('p2p-') else None)
    if cid:
        terms = prop.get('terms') or {}
        q = tonnes or _num(terms.get('quantity'))
        per_t = _num(_get(opp, 'usd_per_t'))
        pay = per_t * q if per_t is not None and q else _num(prop.get('payment'))
        p['id'] = 'p2p-' + str(cid)
        if not q or q <= 0 or pay is None:
            return dict(p, why=['proposal needs tonnes and usd_per_t (or payment, terms.quantity)'])
        if not (opp.get('escrowed') or prop.get('escrowed')):
            p['why'].append('proposal payment not escrowed')
        if pay / q < RIDESHARE_MIN_PER_T:
            p['why'].append(f'${pay / q:,.0f}/t below ${RIDESHARE_MIN_PER_T:,}/t')
        if not _num(lifter.get('capacity_t')):
            p['why'].append('no idle lifter capacity known (lifter.capacity_t)')
        elif q > cap_t:
            p['why'].append(f'{q} t exceeds idle lifter capacity {cap_t} t')
        p['steps'] = [('post', 'accept', [{'kind': 'accept_p2p_contract', 'contract_id': str(cid)}])]
        return p
    label, node = lifter.get('label'), lifter.get('node_id') or _get(opp, 'node')
    p['id'] = 'listing-' + str(_get(opp, 'listing_id') or (oid[8:] if oid.startswith('listing-') else label) or '')
    if not label or not node or cap_t <= 0:
        return dict(p, why=['no idle lifter capacity (lifter label, node, tonnes / capacity_t)'])
    act = {'kind': 'publish_service_listing', 'service_kind': 'launch_rideshare', 'node_id': node,
           'unit_price': max(RIDESHARE_MIN_PER_T, _num(_get(opp, 'usd_per_t', 'unit_price')) or 0.0), 'capacity': cap_t,
           'description': f'rideshare on {label}: {cap_t:g} t, escrowed P2P contract only'}
    if lifter.get('destination_node'):
        act['destination_node'] = lifter['destination_node']
    p['steps'] = [('post', 'listing', [act])]
    return p


def _plan_zero_g(opp, ctx):
    node = opp.get('node') or ZEROG_NODE
    p = dict(id=str(opp.get('id') or 'zerog-1'), node=node, why=[], steps=[])
    if not opp.get('capsule_ready'):
        p['why'].append('capsule leg missing (no qualified return capsule): refuse')
    need, buys = dict(ZEROG_NEED_T), []
    for o in opp.get('inputs') or []:
        if not isinstance(o, dict):
            continue
        c = o.get('commodity')
        px, q = _num(_get(o, 'usd_per_t', 'price', 'limit_price')), _num(_get(o, 'tonnes', 'quantity'))
        on = str(_get(o, 'node_id', 'node') or 'earth')   # ponytail: no node on an input = the Earth book
        if c in need and need[c] > 0 and px and q and (on.startswith('earth') or on == node):
            take = round(min(q, need[c]), 3)
            need[c] -= take
            buys.append({'kind': 'post_market_order', 'node_id': on, 'commodity': c, 'side': 'buy',
                         'limit_price': px, 'quantity': take, 'ttl_ticks': 20})
    if any(v > 1e-9 for v in need.values()):
        p['why'].append('inputs not for sale in full at earth / %s: short %s' % (node, {k: round(v, 3) for k, v in need.items() if v > 1e-9}))
    lifter = str(opp.get('lifter') or ZEROG_LIFTER)
    zf = ['python3', 'scripts/zerog_factory.py']
    p['steps'] = [('run', 'preflight', ['python3', 'scripts/preflight.py', '--kit', 'zerog', '--dest', node,
                                        '--site', 'zerog_site_v1'], False),
                  ('post', 'buy', buys),
                  ('run', 'build', zf + ['build', '--node', node, '--execute'], True),
                  ('run', 'launch', zf + ['launch', '--node', node, '--lifter', lifter, '--execute'], True),
                  ('run', 'deploy', zf + ['deploy', '--node', node, '--execute'], True, 'arrived')]
    spend = max(ZEROG_FIXED + sum(b['limit_price'] * b['quantity'] for b in buys), _num(opp.get('cost_usd')) or 0)
    return dict(p, spend=spend, loss=spend * (1 - WRECK), book_add=spend)


def _plan_fleet(opp, ctx):
    st, g = _book(ctx), _grant(ctx, 'fleet') or {}
    node = opp.get('node') or 'leo_return'
    kit = str(opp.get('kit') or FLEET_KIT)
    pre = str(opp.get('tag_prefix') or 'ap')
    waiting = [k for k, e in st['executed'].items() if k.startswith('fleet:') and e.get('status') == 'waiting']
    labels = [str(x) for x in ctx.get('labels') or []]
    used = set(st['fleet_tags']) | {m.group(0) for lb in labels for m in [re.search(re.escape(pre) + r'\d+', lb)] if m}
    if waiting:
        tag = waiting[0].split(':', 1)[1]
    else:
        n = 1
        while f'{pre}{n}' in used:
            n += 1
        tag = f'{pre}{n}'
    p = dict(id=tag, node=node, why=[], steps=[], ready=set())
    if kit != FLEET_KIT:
        p['why'].append(f'fleet kit {kit!r} not buildable (only {FLEET_KIT!r} = {FLEET_BP})')
    max_units = int(_num(g.get('max_units')) or 0)
    num = re.search(r'\d+$', tag)
    if not waiting and (not num or int(num.group(0)) > max_units):
        p['why'].append(f'fleet at max_units {max_units} (next tag {tag})')
    gs, os_ = str(g.get('site_id') or ''), str(opp.get('site_id') or '')
    sid = gs or os_
    if gs and os_ and gs != os_:
        p['why'].append(f'site_id {os_} differs from the granted {gs}')
    if not sid.startswith('edge-'):
        p['why'].append('no edge-* site_id (grant or opportunity)')
    site = str(opp.get('site') or BEAM_SITE)
    tender = bool(g.get('tender'))
    if node not in (ctx.get('tenders_at') or []) and not tender:
        p['why'].append(f'no tender at {node} and none in the grant')
    # A never-built blueprint: its first build_assembly goes alone and its receipt (the kit label in the free asset
    # stream, or opp['build_receipt']) must be seen before any launch. Later units build and launch in one pass.
    built = (kit in st.setdefault('built_kits', []) or FLEET_BP in (ctx.get('built_blueprints') or [])
             or any(lb.startswith(f'{kit}-kit-') for lb in labels))
    if f'{kit}-kit-{tag}' in labels or opp.get('build_receipt'):
        p['ready'].add('build_receipt')
    fly = ['--kit', kit, '--tag', tag, '--dest', node]
    launch = ('run', 'launch', ['python3', 'scripts/fly.py', 'launch'] + fly + ['--site', site, '--site-id', sid], True)
    p['steps'] = [('run', 'preflight', ['python3', 'scripts/preflight.py', '--kit', kit, '--dest', node, '--site', site], False),
                  ('run', 'build', ['python3', 'scripts/fly.py', 'build'] + fly, True),
                  launch if built else launch + ('build_receipt',)]
    if tender:
        p['steps'].append(('run', 'tender', ['python3', 'scripts/tender_mission.py', '--execute', '--ok', '--build-lifter',
                                             '--dest', node], True))
    spend = LIFTER_FUEL + BEAM1_KIT + (TENDER_COST if tender else 0)
    return dict(p, spend=spend, loss=spend * (1 - WRECK), book_add=spend, kit=kit)


PLANS = {'rfp': _plan_rfp, 'rideshare': _plan_rideshare, 'zero_g': _plan_zero_g, 'fleet': _plan_fleet}


def check(opp, ctx):
    """(reasons, plan): every hard limit for every kind. Empty reasons = allowed."""
    kind = (opp or {}).get('kind')
    if kind == 'mining':
        return ['mining is propose-only (no lander, no way home)'], None
    if kind not in PLANS:
        return [f'unknown kind {kind!r}'], None
    st = _book(ctx)
    plan = PLANS[kind](opp, ctx)
    why = list(plan.get('why', []))
    key = f"{kind}:{plan.get('id')}"
    entry = st['executed'].get(key)
    resume = bool(entry and entry.get('status') == 'waiting')
    if entry and not resume:
        why.append(f"{key} already {entry.get('status')}")
    if ctx.get('hold'):
        why.append('HOLD is on')
    if _stopped(ctx):
        why.append('data/STOP')
    if st['blocked'].get(kind):
        why.append(f"{kind} blocked: {st['blocked'][kind]} (a human clears state['blocked'])")
    tick, cash, nev = _num(ctx.get('tick')), _num(ctx.get('cash')), _num(ctx.get('nev'))
    if tick is None or cash is None or not nev or nev <= 0:
        return why + ['tick / cash / NEV unknown'], plan
    g = _grant(ctx, kind)
    spend, loss, book = (0.0, 0.0, 0.0) if resume else (plan.get('spend', 0.0), plan.get('loss', 0.0), plan.get('book_add', 0.0))
    if g is None or _num(g.get('max_usd')) is None:
        why.append(f'no standing grant for {kind}')
    else:
        if tick > (_num(g.get('until_tick')) or -1):
            why.append(f'{kind} grant expired')
        if st['spent'].get(kind, 0.0) + spend > _num(g['max_usd']):
            why.append(f"{kind} grant ${_num(g['max_usd']):,.0f} does not cover ${spend:,.0f} more (spent ${st['spent'].get(kind, 0):,.0f})")
    if cash - spend < CASH_FLOOR:
        why.append(f'cash after ${cash - spend:,.0f} < ${CASH_FLOOR:,}')
    if loss > MAX_LOSS_FRAC * nev:
        why.append(f'worst-case loss ${loss:,.0f} > {MAX_LOSS_FRAC:.0%} NEV')
    if (_num(ctx.get('book_at_risk')) or 0.0) + book > MAX_BOOK_FRAC * nev:
        why.append(f'book at risk after the step > {MAX_BOOK_FRAC:.0%} NEV')
    if kind in LAUNCH_KINDS:
        wo = ctx.get('window_open')
        if not (callable(wo) and wo(plan['node'])):
            why.append(f"{plan['node']} outside the launch window (median <= 50 %, debris <= 4 t, 20 quiet ticks)")
        if ctx.get('pad_foreign'):
            why.append('human mission on the pad: %s' % ', '.join(map(str, ctx['pad_foreign'])))
    for s in plan.get('steps', []):
        if s[0] == 'post':
            for a in s[2]:
                if a.get('kind') not in ACTIONS_BY_KIND[kind] or set(a) - {'kind'} - FIELDS.get(a['kind'], set()):
                    why.append(f'action not allowed for {kind}: {a}')
        elif not _cmd_ok(s[2]):
            why.append(f'command not allowed: {s[2]}')
    return why, plan


def _fail(st, key, kind, why, sent):
    st['executed'][key]['status'] = 'unknown'
    st['blocked'][kind] = f'{key}: {why}'
    return {'status': 'unknown', 'reasons': [why], 'sent': sent}


def execute(opp, ctx):
    why, plan = check(opp, ctx)
    if why:
        return {'status': 'refused', 'reasons': why, 'sent': []}
    st, kind = ctx['state'], opp['kind']
    key = f"{kind}:{plan['id']}"
    entry = st['executed'].get(key)
    if entry is None:   # claim before anything moves: a crash after this point can never send it twice
        entry = st['executed'][key] = {'status': 'claimed', 'tick': ctx['tick'], 'steps': [], 'spend': plan['spend']}
        st['spent'][kind] = st['spent'].get(kind, 0.0) + plan['spend']
        if kind == 'fleet':
            st['fleet_tags'].append(plan['id'])
    sent = []
    for s in plan['steps']:
        name = s[1]
        if name in entry['steps']:
            continue
        stop = _stopped(ctx)
        if stop or (len(s) > 4 and not (s[4] in plan.get('ready', ()) or opp.get(s[4]))):
            entry['status'] = 'waiting'
            return {'status': 'waiting', 'reasons': ['data/STOP' if stop else f'{name} waits for {s[4]}'], 'sent': sent}
        try:
            if s[0] == 'post':
                if s[2]:
                    body = {'actions': s[2], 'idempotency_key': idempotency_key(key, name, 0)}
                    code, resp = ctx['post_actions'](body)
                    sent.append(body)
                    if code != 200 or not (isinstance(resp, dict) and resp.get('ok')):
                        return _fail(st, key, kind, f'{name}: HTTP {code} {resp}', sent)
            else:
                code, out = ctx['run'](s[2])
                sent.append(s[2])
                if code != 0:
                    if not s[3] and not entry['steps']:   # preflight FAIL before any money: release the claim
                        del st['executed'][key]
                        st['spent'][kind] -= plan['spend']
                        if kind == 'fleet':
                            st['fleet_tags'].remove(plan['id'])
                        return {'status': 'refused', 'reasons': [f'{name} FAIL: {str(out)[-200:]}'], 'sent': sent}
                    return _fail(st, key, kind, f'{name}: exit {code} {str(out)[-200:]}', sent)
        except Exception as e:  # noqa: BLE001 -- timeout / network: we cannot know whether it ran
            return _fail(st, key, kind, f'{name}: {type(e).__name__}: {e}', sent)
        entry['steps'].append(name)
    entry['status'] = 'done'
    if kind == 'fleet' and plan.get('kit') not in st.setdefault('built_kits', []):
        st['built_kits'].append(plan['kit'])
    return {'status': 'done', 'reasons': [], 'sent': sent}
