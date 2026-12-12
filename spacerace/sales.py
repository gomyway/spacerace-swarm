"""Accept buyers' license proposals for our listed programs/blueprints. Free calls only.

Polls GET /v1/p2p/contracts ($0) every POLL_S and queues accept_p2p_contract ($0) only for a proposal addressed to
us, still proposed, for a software_license/blueprint_license item in PRICES, paying at least the listed price.
Anything else is logged and left alone. Accepting a paid license is income, so it is allowed under the HOLD.

    python3 -m spacerace.sales            # run forever
    python3 -m spacerace.sales --once     # one pass, print what it would accept, accept nothing
"""
import argparse
import json
import sys
import time

US = 'co-36906'
POLL_S = 30.0
PRICES = {  # item -> minimum payment, matching our live listings (lst-37689, lst-38235..38240)
    'gnc-38215': 9000, 'gnc-38216': 9000, 'gnc-38217': 8000, 'edge-38218': 7000,
    'bp-37404': 6000, 'bp-37900': 5000, 'gnc-37243': 12000,
}


def _first(d, *keys):
    for k in keys:
        if isinstance(d, dict) and d.get(k) is not None:
            return d[k]
    return None


def decide(c):
    """-> (contract_id or None, reason)."""
    cid = _first(c, 'contract_id', 'id')
    status = str(_first(c, 'status', 'state') or '').lower()
    terms = _first(c, 'terms') or {}
    kind, item = _first(terms, 'kind'), _first(terms, 'program_id', 'blueprint_id')
    pay = _first(c, 'payment', 'payment_usd', 'escrow_usd')
    if not cid or _first(c, 'counterparty_id', 'counterparty', 'to_company_id') != US or 'propos' not in status:
        return None, 'not a proposal to us'
    if kind not in ('software_license', 'blueprint_license') or item not in PRICES:
        return None, f'unknown item {kind!r}/{item!r}'
    if not isinstance(pay, (int, float)) or pay < PRICES[item]:
        return None, f'payment {pay!r} below ${PRICES[item]} for {item}'
    return cid, f'accept {cid} for {item} at ${pay}'


def run(client, once=False, sleep=time.sleep):
    done = set()
    while True:
        status, body = client.request('GET', '/v1/p2p/contracts')
        for k in (body or {}).get('contracts') or [] if status == 200 else []:
            cid, why = decide(k)
            if cid and cid not in done:
                print('[sales]', why, flush=True)
                if not once:
                    print('[sales]', client.post_actions({'idempotency_key': 'accept|' + cid,
                                                          'actions': [{'kind': 'accept_p2p_contract', 'contract_id': cid}]}), flush=True)
                    done.add(cid)
            elif not cid and why != 'not a proposal to us':
                print('[sales] skip:', why, json.dumps(k)[:300], flush=True)
        if status != 200:
            print('[sales] contracts HTTP', status, file=sys.stderr, flush=True)
        if once:
            return
        sleep(POLL_S)


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--once', action='store_true')
    from spacerace.client import Client
    run(Client(), ap.parse_args().once)
