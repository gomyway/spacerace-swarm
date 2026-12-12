"""Offer our step_site program to the teammate-operated compute-sat-1 (asm-37488 at leo_return).

Dry-run by default: prints the 2 actions. --execute needs SPACERACE_API_TOKEN and typing ADOPT, and should
only be run after the teammate who operates compute-sat-1 agrees (binding replaces their site program).

  python3 -m mission.adopt_sat [--assembly asm-37488] [--execute]
"""
import argparse, hashlib, os, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def actions(assembly):
    src = open(os.path.join(ROOT, "gnc", "compute_site.py")).read()
    from sr.vmcheck import check
    errs = check(src, "step_site")
    if errs:
        sys.exit("compute_site.py fails VM check: %s" % errs)
    name = "ws-site-" + hashlib.sha256(src.encode()).hexdigest()[:8]
    return [{"kind": "upload_site_autonomy", "name": name, "source": src},
            {"kind": "bind_site_autonomy", "assembly_id": assembly, "program_id": name}]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--assembly", default="asm-37488")
    ap.add_argument("--execute", action="store_true")
    a = ap.parse_args()
    acts = actions(a.assembly)
    from sr.client import Client
    c = Client(os.environ.get("SPACERACE_API_TOKEN") or "dry-run")
    dry = c.post_actions(acts, execute=False, salt="adopt|" + a.assembly)  # schema validation only
    for x in acts:
        print({k: ("<%d B source>" % len(v) if k == "source" else v) for k, v in x.items()})
    print("idempotency_key", dry["idempotency_key"])
    if not a.execute:
        print("DRY-RUN: nothing submitted.")
        return 0
    if input("Teammate agreed? Type ADOPT to upload+bind to %s: " % a.assembly) != "ADOPT":
        print("aborted")
        return 1
    print(c.post_actions(acts, execute=True, salt="adopt|" + a.assembly))
    print("queued: confirm via action_receipt in the stream (python3 -m mission.daemon)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
