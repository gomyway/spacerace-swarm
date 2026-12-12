"""Opportunity executor: turns one opportunity into actions / mission commands, but only inside the hard limits.

    from executor import execute, check
    execute(opp, ctx) -> {'status': 'done'|'refused'|'unknown'|'waiting', 'reasons': [...], 'sent': [...]}

ctx = {tick, cash, nev, book_at_risk, hold, stopped, grants, state, window_open(node)->bool, pad_foreign: [...],
       tenders_at?: [node, ...], post_actions(body)->(status, json), run(cmd)->(code, out)}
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
BEAM_KIT = 190_000            # preflight.COST_USD['beam']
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
def _plan_rfp(opp, ctx):
    r = opp.get('rfp') or {}
    cap, cost = _num(r.get('ceiling') or r.get('payout')), _num(opp.get('cost_usd'))
    p = dict(id=str(r.get('id') or ''), node=None, steps=[], why=[])
    if not p['id'] or not cap or cap <= 0 or cost is None:
        return dict(p, why=['rfp needs rfp.id, rfp.payout (ceiling) and cost_usd'])
    dl = _num(r.get('bid_deadline_tick'))
    if dl is None or ctx['tick'] >= dl:
        p['why'].append('bid deadline passed')
    if r.get('my_bid'):
        p['why'].append('already bid')
    ask = max(cost * RFP_MARGIN, RFP_TARGET * cap, RFP_FLOOR * cap)
    if ask > cap:
        p['why'].append(f'cost x {RFP_MARGIN} = ${cost * RFP_MARGIN:,.0f} above the ceiling ${cap:,.0f}')
    if not opp.get('asset_ready'):
        mg = _grant(ctx, str(opp.get('mission') or ''))
        if not (mg and _num(mg.get('max_usd')) is not None and _num(mg['max_usd']) >= cost
                and ctx['tick'] <= (_num(mg.get('until_tick')) or -1)):
            p['why'].append('no service asset and no approved fundable mission')
    bond = round(RFP_BOND * ask, 2)
    p['steps'] = [('post', 'bid', [{'kind': 'submit_rfp_bid', 'rfp_id': p['id'], 'ask_payout': round(ask, 2)}])]
    return dict(p, spend=bond, loss=bond, book_add=0.0)


def _plan_rideshare(opp, ctx):
    lifter, prop = opp.get('lifter') or {}, opp.get('proposal')
    p = dict(node=None, spend=0.0, loss=0.0, book_add=0.0, why=[], steps=[])
    cap_t = _num(lifter.get('capacity_t')) or 0.0
    if prop:
        terms = prop.get('terms') or {}
        q, pay = _num(terms.get('quantity')), _num(prop.get('payment'))
        p['id'] = 'p2p-' + str(prop.get('contract_id') or '')
        if not prop.get('contract_id') or not q or q <= 0 or pay is None:
            return dict(p, why=['proposal needs contract_id, payment and terms.quantity'])
        if not prop.get('escrowed'):
            p['why'].append('proposal payment not escrowed')
        if pay / q < RIDESHARE_MIN_PER_T:
            p['why'].append(f'${pay / q:,.0f}/t below ${RIDESHARE_MIN_PER_T:,}/t')
        if q > cap_t:
            p['why'].append(f'{q} t exceeds idle lifter capacity {cap_t} t')
        p['steps'] = [('post', 'accept', [{'kind': 'accept_p2p_contract', 'contract_id': str(prop['contract_id'])}])]
        return p
    label, node = lifter.get('label'), lifter.get('node_id')
    p['id'] = 'listing-' + str(label or '')
    if not label or not node or cap_t <= 0:
        return dict(p, why=['no idle lifter capacity (lifter.label, node_id, capacity_t)'])
    act = {'kind': 'publish_service_listing', 'service_kind': 'launch_rideshare', 'node_id': node,
           'unit_price': max(RIDESHARE_MIN_PER_T, _num(opp.get('unit_price')) or 0.0), 'capacity': cap_t,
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
        c, px, q = o.get('commodity'), _num(o.get('price') or o.get('limit_price')), _num(o.get('quantity'))
        on = str(o.get('node_id') or '')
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
    waiting = [k for k, e in st['executed'].items() if k.startswith('fleet:') and e.get('status') == 'waiting']
    used = set(st['fleet_tags']) | {m.group(0) for lb in ctx.get('labels') or [] for m in [re.search(r'ap\d+', str(lb))] if m}
    if waiting:
        tag = waiting[0].split(':', 1)[1]
    else:
        n = 1
        while f'ap{n}' in used:
            n += 1
        tag = f'ap{n}'
    p = dict(id=tag, node=node, why=[], steps=[])
    max_units = int(_num(g.get('max_units')) or 0)
    if not waiting and int(tag[2:]) > max_units:
        p['why'].append(f'fleet at max_units {max_units} (next tag {tag})')
    sid = str(g.get('site_id') or '')
    if not sid.startswith('edge-'):
        p['why'].append('fleet grant has no edge-* site_id')
    tender = bool(g.get('tender'))
    if node not in (ctx.get('tenders_at') or []) and not tender:
        p['why'].append(f'no tender at {node} and none in the grant')
    fly = ['--kit', 'beam', '--tag', tag, '--dest', node]
    p['steps'] = [('run', 'preflight', ['python3', 'scripts/preflight.py', '--kit', 'beam', '--dest', node, '--site', BEAM_SITE], False),
                  ('run', 'build', ['python3', 'scripts/fly.py', 'build'] + fly, True),
                  ('run', 'launch', ['python3', 'scripts/fly.py', 'launch'] + fly + ['--site', BEAM_SITE, '--site-id', sid], True)]
    if tender:
        p['steps'].append(('run', 'tender', ['python3', 'scripts/tender_mission.py', '--execute', '--ok', '--build-lifter',
                                             '--dest', node], True))
    spend = LIFTER_FUEL + BEAM_KIT + (TENDER_COST if tender else 0)
    return dict(p, spend=spend, loss=spend * (1 - WRECK), book_add=spend)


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
        if stop or (len(s) > 4 and not opp.get(s[4])):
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
    return {'status': 'done', 'reasons': [], 'sent': sent}
