"""Accept buyers' license proposals for our listed software/blueprints. Uses only free calls.

Polls GET /v1/p2p/contracts ($0) every POLL_S and sends accept_p2p_contract ($0 action) for a proposal only when
it is addressed to us, still proposed, its terms are a software_license/blueprint_license for an item in PRICES,
and its payment is at least the listed price. Anything it can't parse is logged and left alone.

  python3 -m sr.sales            # run forever (scripts/sales.sh keeps it alive)
  python3 -m sr.sales --once     # one pass, print what it would do, accept nothing
"""
import argparse, json, sys, time

from sr.client import Client

US = "co-36906"
POLL_S = 30.0
PRICES = {  # item id -> minimum payment (our listings)
    "gnc-38215": 9000, "gnc-38216": 9000, "gnc-38217": 8000, "edge-38218": 7000,
    "bp-37404": 6000, "bp-37900": 5000,
    "gnc-37243": 12000,  # team's ascent_v1 listing lst-37689
}


def first(d, *keys):
    for k in keys:
        if isinstance(d, dict) and d.get(k) is not None:
            return d[k]
    return None


def decide(c):
    """-> (contract_id or None, reason)."""
    cid = first(c, "contract_id", "id")
    status = str(first(c, "status", "state") or "").lower()
    to = first(c, "counterparty_id", "counterparty", "to_company_id")
    terms = first(c, "terms") or {}
    kind = first(terms, "kind")
    item = first(terms, "program_id", "blueprint_id")
    pay = first(c, "payment", "payment_usd", "escrow_usd")
    if not cid or to != US or "propos" not in status:
        return None, "not a proposal to us"
    if kind not in ("software_license", "blueprint_license") or item not in PRICES:
        return None, "unknown item %r/%r" % (kind, item)
    if not isinstance(pay, (int, float)) or pay < PRICES[item]:
        return None, "payment %r below $%d for %s" % (pay, PRICES[item], item)
    return cid, "accept %s for %s at $%s" % (cid, item, pay)


def run(once=False):
    c, done = Client(), set()
    while True:
        try:
            body = c.get("/v1/p2p/contracts")
            for k in body.get("contracts") or []:
                cid, why = decide(k)
                if cid and cid not in done:
                    print("[sales]", why, flush=True)
                    if not once:
                        print("[sales]", c.post_actions([{"kind": "accept_p2p_contract", "contract_id": cid}],
                                                         execute=True, salt="accept|" + cid), flush=True)
                        done.add(cid)
                elif not cid and why != "not a proposal to us":
                    print("[sales] skip:", why, json.dumps(k)[:300], flush=True)
        except Exception as e:
            print("[sales] error:", repr(e), file=sys.stderr, flush=True)
        if once:
            return
        time.sleep(POLL_S)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    run(ap.parse_args().once)
