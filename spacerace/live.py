"""Live strategist: every N ticks, a compact snapshot from FREE reads goes to Claude, which returns 1-3 ranked proposals.

    python3 -m spacerace.live                    # loop: one Claude call every 20 ticks (about 50 s)
    python3 -m spacerace.live --once             # one snapshot, one Claude call, then exit
    python3 -m spacerace.live --once --no-llm    # print the snapshot only (no Claude call)

It PROPOSES ONLY. Each proposal is one JSON line in data/strategist/proposals.jsonl with status "proposed"; the status
server shows them on its page and in /status under "strategist". Nothing here approves or executes anything: a human
posts the approval on GitHub issue #5 and a human runs the mission script.

Operators can put what the free reads do not show (team decisions, stand results) in data/strategist/notes.txt; it is
re-read every round and added to the prompt.

Reads: whoami, the company stream, the public catalog, /v1/market/macro and the leaderboard, through an allowlist that
refuses every other path before the network (so never the metered /v1/company/state or /telemetry). There is no code
path that POSTs to the match server. The team token is never put in the prompt, the log or the output.

The Anthropic SDK is imported on first use only (`pip install anthropic`); the key comes from ANTHROPIC_API_KEY.
"""
import argparse
import json
import os
import sys
import time

from spacerace.status_server import ROOT, Collector, Poller, add_beam_args, set_beam

FREE = ('/v1/company/whoami', '/v1/company/stream', '/v1/catalog', '/v1/market/macro', '/v1/leaderboard')
OUT = os.path.join(ROOT, 'data', 'strategist', 'proposals.jsonl')
NOTES = os.path.join(ROOT, 'data', 'strategist', 'notes.txt')   # optional operator notes, re-read every round
MODEL = 'claude-fable-5-2'
MAX_TOKENS = 2500            # thinking and the answer share it; the answer itself is under 400 tokens
EVERY_TICKS = 20
MATCH_TICKS = 10_080
MAX_PROPOSALS = 3

SYSTEM = """You are the strategist of team ancientscience in Space Race, a multi-team orbital economy match.
Score is net economic value (NEV) at the end of the match. One tick is 8.64 simulated hours.

Standing team decisions (do not propose against them):
- The spend hold is ON. Every paid action needs a human approval on GitHub issue #5. You only propose.
- At most one beam satellite, paid from cash. Never draw credit. No insurance.
- A launch needs the preflight to pass: destination median collision risk <= 45 % over 10 reads, debris <= 4 t,
  20 ticks without an impact at the node, and the site program qualified on the test stands.
- Assets in orbit are protected by the repack guard (stow when risk or damage rises). A wreck must be scrapped.
- The snapshot's launch_trigger lists the team's conditions for asking to launch. If it is not met, do not propose a
  launch now; say which condition is closest to flipping and what to prepare at $0 meanwhile.

Given the snapshot, return the 1 to 3 most valuable next moves for the team, best first. Each needs a concrete action
(what, with which asset, where, under which condition) and a reason that cites numbers from the snapshot. Waiting is a
valid move when the numbers say so: then say what to watch and the threshold that changes the answer.
cost_usd is your estimate of the game cash the move spends (0 for waiting or free moves).
Keep each action under 300 characters and each reason under 500."""

SCHEMA = {
    'type': 'object',
    'properties': {'proposals': {'type': 'array', 'items': {
        'type': 'object',
        'properties': {'rank': {'type': 'integer'}, 'action': {'type': 'string'}, 'reason': {'type': 'string'},
                       'cost_usd': {'type': 'number'}},
        'required': ['rank', 'action', 'reason', 'cost_usd'], 'additionalProperties': False}}},
    'required': ['proposals'], 'additionalProperties': False,
}


def free_get(get=None):
    """`get(path, params) -> (http_status, json)` limited to the FREE read endpoints; anything else never leaves."""
    def guarded(path, params=None):
        nonlocal get
        if path not in FREE:
            raise PermissionError(f'the strategist reads only {", ".join(FREE)}; refused {path}')
        if get is None:
            from spacerace.client import Client
            client = Client()
            get = lambda p, q=None: client.request('GET', p, params=q)
        return get(path, params)
    return guarded


def _preflight(pf):
    m = pf.get('mission') or {}
    return {'kit': m.get('kit'), 'lifter': m.get('lifter'), 'dest': m.get('dest'), 'site': m.get('site'),
            'pass': bool(pf.get('pass')),
            'failing': [f'{c["name"]}: {c["detail"]}'[:200] for c in pf.get('checks') or [] if not c.get('ok')]
                       or ([pf['note']] if pf.get('note') else [])}


def snapshot(status, match_ticks=MATCH_TICKS):
    """The few numbers a strategist needs, from the status server's own document (which is built from free reads)."""
    tick = status.get('tick')
    return {
        'tick': tick, 'ticks_left': None if tick is None else max(0, match_ticks - tick),
        'cash_usd': status.get('cash_usd'), 'nev_usd': status.get('nev_usd'),
        'rank': status.get('rank'), 'companies': status.get('companies'), 'spend_hold': status.get('spend_hold'),
        'revenue_usd': status.get('revenue_usd'),
        'assemblies': [{k: a.get(k) for k in ('label', 'assembly_id', 'node', 'health', 'state')}
                       for a in status.get('assemblies') or []],
        'prices': {k: {'clearing_price_usd': v.get('price_usd'), 'base_price_usd': v.get('base_price_usd'),
                       'saturation_ratio': v.get('saturation_ratio')} for k, v in (status.get('market') or {}).items()},
        'nodes': {n: {k: v.get(k) for k in ('collision_risk_pct', 'median_risk_pct', 'risk_reads', 'orbital_debris_t',
                                             'quiet_ticks', 'gate_ok')} for n, v in (status.get('nodes') or {}).items()},
        'launch_trigger': {'met': (status.get('launch_trigger') or {}).get('met'),
                           'nodes_open': (status.get('launch_trigger') or {}).get('nodes_open'),
                           'failing': [f'{n}: {c["name"]} ({c["detail"]})' for n, cs in
                                       [('any', (status.get('launch_trigger') or {}).get('common') or [])]
                                       + [(k, v['checks']) for k, v in ((status.get('launch_trigger') or {}).get('nodes') or {}).items()]
                                       for c in cs if not c['ok']]},
        'pending_launches': [_preflight(pf) for pf in [status.get('preflight') or {}]
                             + list(status.get('preflight_next') or [])],
    }


def claude(model=MODEL, max_tokens=MAX_TOKENS):
    """The default `llm(system, user) -> text`. The SDK is imported here, so the module itself stays stdlib-only."""
    import anthropic
    client = anthropic.Anthropic()              # ANTHROPIC_API_KEY from the environment

    def ask(system, user):
        r = client.beta.messages.create(
            model=model, max_tokens=max_tokens, system=system,
            betas=['server-side-fallback-2026-07-01'], fallbacks='default',   # a policy decline re-runs on the fallback
            output_config={'effort': 'low', 'format': {'type': 'json_schema', 'schema': SCHEMA}},
            messages=[{'role': 'user', 'content': user}])
        if r.stop_reason in ('refusal', 'max_tokens'):
            raise RuntimeError(f'no usable answer: stop_reason {r.stop_reason}')
        return ''.join(b.text for b in r.content if b.type == 'text')
    return ask


def parse(text):
    """The model's proposals as clean dicts, best first; anything malformed is dropped, never guessed at."""
    try:
        doc = json.loads(text[text.index('{'):text.rindex('}') + 1])
    except (ValueError, TypeError, AttributeError):
        return []
    rows = doc.get('proposals') if isinstance(doc, dict) else None
    out = []
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict) or not isinstance(r.get('action'), str) or not r['action'].strip():
            continue
        cost = r.get('cost_usd')
        out.append({'rank': r.get('rank') if isinstance(r.get('rank'), int) else len(out) + 1,
                    'action': r['action'].strip()[:600], 'reason': str(r.get('reason') or '').strip()[:1000],
                    'cost_usd': cost if isinstance(cost, (int, float)) and not isinstance(cost, bool) else None})
    out.sort(key=lambda p: p['rank'])
    return [{**p, 'rank': i + 1} for i, p in enumerate(out[:MAX_PROPOSALS])]


def read_notes(path, limit=3000):
    """What the operators know that the free reads do not show (team decisions, stand results). Missing file: none."""
    try:
        with open(path) as f:
            return f.read(limit).strip()
    except OSError:
        return ''


def propose(snap, llm, notes=''):
    user = ('Snapshot (free reads only, tick %s):\n%s\n\n' % (snap.get('tick'), json.dumps(snap, sort_keys=True))
            + ('Operator notes (newer than the snapshot where they differ):\n%s\n\n' % notes if notes else '')
            + 'Return JSON: {"proposals": [{"rank": 1, "action": "...", "reason": "...", "cost_usd": 0}]} '
              'with 1 to 3 entries.')
    return parse(llm(SYSTEM, user))


def write(path, snap, proposals, model=MODEL, now=None):
    """Append one line per proposal, always with status "proposed": this file is a list of suggestions, nothing more."""
    at = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now))
    brief = {'cash_usd': snap.get('cash_usd'), 'nev_usd': snap.get('nev_usd'), 'rank': snap.get('rank'),
             'prices': {k: v.get('clearing_price_usd') for k, v in (snap.get('prices') or {}).items()},
             'risk_pct': {k: v.get('collision_risk_pct') for k, v in (snap.get('nodes') or {}).items()},
             'preflight_pass': [p.get('pass') for p in snap.get('pending_launches') or []]}
    lines = [{'kind': 'strategist', 'id': f't{snap.get("tick")}-{p["rank"]}', 'tick': snap.get('tick'), 'at': at,
              'status': 'proposed', 'model': model, **p, 'snapshot': brief} for p in proposals]
    if lines:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, 'a') as f:
            for line in lines:
                f.write(json.dumps(line, sort_keys=True) + '\n')
    return lines


def run(a, get=None, llm=None, sleep=time.sleep, say=print):
    col = Collector(source='live', ops_log=None)
    poller = Poller(col, get=free_get(get))
    asked, tries = None, 0
    while True:
        poller.once()
        tries += 1
        ready = col.tick is not None and col.cash is not None and col.catalog is not None
        if ready and (asked is None or col.tick >= asked + a.every_ticks or col.tick < asked):
            asked = col.tick
            ticks = (col.catalog.get('meta') or {}).get('default_match_ticks') or MATCH_TICKS
            snap = snapshot(col.status(), ticks)
            if a.no_llm:
                say(json.dumps(snap, indent=1, sort_keys=True))
                lines = []
            else:
                try:
                    llm = llm or claude(a.model, a.max_tokens)
                    lines = write(a.out, snap, propose(snap, llm, read_notes(a.notes)), a.model)
                except Exception as e:          # one failed call must not stop the loop; try again in N ticks
                    lines = []
                    say(f'tick {snap["tick"]}: no proposals ({type(e).__name__}: {str(e)[:200]})')
                for line in lines:
                    say(f'tick {line["tick"]} #{line["rank"]} [proposed] {line["action"]}  -- {line["reason"]}')
            if a.once:
                return lines
        elif a.once and tries >= 5:
            raise SystemExit(f'no snapshot after {tries} tries: {json.dumps(col.errors, sort_keys=True)}')
        sleep(a.poll_s)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--every-ticks', type=int, default=EVERY_TICKS, help='ask Claude once per this many ticks')
    p.add_argument('--once', action='store_true', help='one snapshot and one call, then exit')
    p.add_argument('--no-llm', action='store_true', help='print the snapshot, do not call Claude')
    p.add_argument('--out', default=OUT, help='proposals file (JSON lines, append-only)')
    p.add_argument('--notes', default=NOTES, help='operator notes added to every prompt if the file exists')
    p.add_argument('--model', default=MODEL)
    p.add_argument('--max-tokens', type=int, default=MAX_TOKENS)
    p.add_argument('--poll-s', type=float, default=5.0, help='seconds between free-read rounds')
    add_beam_args(p)
    a = p.parse_args(argv)
    set_beam(a)
    try:
        run(a)
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    sys.exit(main())
