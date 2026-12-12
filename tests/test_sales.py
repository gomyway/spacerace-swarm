"""sr.sales.decide: accept only proposals to us, for listed items, at or above price."""
from sr.sales import decide


def main():
    ok = {"id": "ct-1", "status": "proposed", "counterparty_id": "co-36906", "payment": 9000.0,
          "terms": {"kind": "software_license", "program_id": "gnc-38215"}}
    assert decide(ok)[0] == "ct-1"
    assert decide(dict(ok, payment=8999))[0] is None            # underpaid
    assert decide(dict(ok, counterparty_id="co-1"))[0] is None  # not to us (we proposed it)
    assert decide(dict(ok, status="active"))[0] is None         # already accepted
    assert decide(dict(ok, terms={"kind": "haulage"}))[0] is None
    assert decide(dict(ok, terms={"kind": "software_license", "program_id": "gnc-1"}))[0] is None
    assert decide({"contract_id": "ct-2", "state": "Proposed", "counterparty": "co-36906", "payment": 6000,
                   "terms": {"kind": "blueprint_license", "blueprint_id": "bp-37404"}})[0] == "ct-2"
    print("OK")


if __name__ == "__main__":
    main()
