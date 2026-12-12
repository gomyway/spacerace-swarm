"""LLM strategist (CONTRACTS.md section 3, track agents).

propose(conn, llm) reads only DB tables (missions, stream_packets, company_snapshots, directives),
builds a compact prompt, calls the injected llm(prompt) -> str once and writes the proposals it
accepts as directives rows with status 'proposed'. Each llm call is logged to decisions_log. It
never writes action_batches and never touches the network; a human or rule approves directives
(anti-autopilot contract). claude_llm is the runtime adapter; tests inject a stub instead.
"""
import json
import os
import re
import uuid

# Directive kinds = the action kinds CONTRACTS.md names: spot_trade (the fuel order of
# economy.fuel_order is spot_trade actions), an RFP bid and a consortium proposal.
KINDS = ("spot_trade", "submit_rfp_bid", "propose_consortium")
# A proposal the LLM phrases as a fuel request is stored as the spot_trade it stands for.
ALIASES = {"fuel": ("spot_trade", {"purpose": "fuel"})}
MAX_PROPOSALS = 8
EXPIRY_TICKS = 16  # the stream's retention window
MODEL = "claude-fable-5-2"


def _snapshot(conn):
    missions = [dict(r) for r in conn.execute(
        "SELECT mission_id, state, assembly_id, destination, updated_tick FROM missions ORDER BY mission_id")]
    kinds = {r["kind"]: r["n"] for r in conn.execute(
        "SELECT kind, COUNT(*) AS n FROM stream_packets GROUP BY kind")}
    recent = [{"seq": r["seq"], "tick": r["tick"], "kind": r["kind"], "payload": r["payload"][:200]}
              for r in conn.execute(
                  "SELECT seq, tick, kind, payload FROM stream_packets ORDER BY stream_epoch DESC, seq DESC LIMIT 10")]
    snap = conn.execute("SELECT tick, cash_usd FROM company_snapshots ORDER BY tick DESC LIMIT 1").fetchone()
    directives = [dict(r) for r in conn.execute(
        "SELECT kind, params, status FROM directives ORDER BY rowid DESC LIMIT 10")]
    ticks = [t for t in (snap["tick"] if snap else None, recent[0]["tick"] if recent else None) if t is not None]
    return {
        "tick": max(ticks) if ticks else None,
        "cash_usd": snap["cash_usd"] if snap else None,
        "missions": missions,
        "packet_counts": kinds,
        "recent_packets": recent,
        "recent_directives": directives,
    }


def build_prompt(snapshot):
    return (
        "You are the strategist of team ancientscience in Space Race (goal: first Earth orbit with "
        "asm_starter_lifter_1, then booster recovery). Propose directives only; a human approves them.\n"
        f"Allowed kinds: {', '.join(KINDS)}. Reply with a JSON list, at most {MAX_PROPOSALS} items, each "
        '{"kind": <kind>, "params": {...}}. Reply [] if nothing is needed.\n'
        "State: " + json.dumps(snapshot, separators=(",", ":"), default=str)
    )


def _parse(text):
    m = re.search(r"\[.*\]", text or "", re.S)
    if not m:
        return []
    try:
        items = json.loads(m.group(0))
    except ValueError:
        return []
    return items if isinstance(items, list) else []


def propose(conn, llm):
    snapshot = _snapshot(conn)
    prompt = build_prompt(snapshot)
    tick = snapshot["tick"]
    try:
        response = llm(prompt)
    except Exception as e:
        conn.execute("INSERT INTO decisions_log (tick, agent, summary, payload) VALUES (?, 'strategist', ?, ?)",
                     (tick, f"llm error: {type(e).__name__}", json.dumps({"prompt": prompt, "error": str(e)})))
        raise

    ids, rejected = [], []
    for item in _parse(response)[:MAX_PROPOSALS]:
        if isinstance(item, dict) and item.get("kind") in ALIASES and isinstance(item.get("params", {}), dict):
            kind, extra = ALIASES[item["kind"]]
            item = {"kind": kind, "params": {**extra, **item.get("params", {})}}
        if not (isinstance(item, dict) and item.get("kind") in KINDS and isinstance(item.get("params", {}), dict)):
            rejected.append(item)
            continue
        did = f"dir-{uuid.uuid4().hex[:16]}"
        conn.execute(
            "INSERT INTO directives (directive_id, kind, params, proposed_by, created_tick, expires_tick, status) "
            "VALUES (?, ?, ?, 'strategist', ?, ?, 'proposed')",
            (did, item["kind"], json.dumps(item.get("params", {})), tick,
             tick + EXPIRY_TICKS if tick is not None else None))
        ids.append(did)

    conn.execute(
        "INSERT INTO decisions_log (tick, agent, summary, payload) VALUES (?, 'strategist', ?, ?)",
        (tick, f"proposed {len(ids)} directive(s), rejected {len(rejected)}",
         json.dumps({"prompt": prompt, "response": response, "directive_ids": ids, "rejected": rejected},
                    default=str)))
    return ids


def claude_llm(prompt, max_tokens=1024):
    """Runtime adapter: Claude via the anthropic SDK, key only from env ANTHROPIC_API_KEY."""
    import anthropic  # lazy: check.py and tests run on the standard library alone

    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    msg = client.messages.create(model=MODEL, max_tokens=max_tokens,
                                 messages=[{"role": "user", "content": prompt}])
    return "".join(getattr(b, "text", "") for b in msg.content)
