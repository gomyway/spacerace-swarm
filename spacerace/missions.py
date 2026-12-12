"""Mission state machine (CONTRACTS.md section 3, track agents).

A mission moves one state at a time, and only when the stream packet that verifies the next state
is present after the packet that verified the current one. /docs/protocol defines 9
CompanyStreamPacket kinds and no dedicated refuel/launch/arrival kind, so each state uses the
closest distinct kind; distinct kinds mean a missing packet always stalls the mission:

  FUELED            order_fill       propellant (lox/lch4/lh2) fill on Earth
  AWAITING_WEATHER  telemetry_pulse  home_weather clearance observed for the pad
  LAUNCHED          action_receipt   launch_transit result ("Launched asm_... -> ...")
  IN_TRANSIT        flight_playback  completed ascent playback, from_node -> to_node
  ARRIVED           event            company alert for the arrival at the destination
  DEPLOYED          assay_discovery  survey reported from the destination node

State and a JSON history (one entry per transition, carrying the verifying packet's
stream_epoch/seq/tick) are written to the missions row. The last history entry is the cursor:
a later call only counts packets after it.
"""
import json

STATES = ["PLANNED", "FUELED", "AWAITING_WEATHER", "LAUNCHED", "IN_TRANSIT", "ARRIVED", "DEPLOYED"]

VERIFY = {
    "FUELED": "order_fill",
    "AWAITING_WEATHER": "telemetry_pulse",
    "LAUNCHED": "action_receipt",
    "IN_TRANSIT": "flight_playback",
    "ARRIVED": "event",
    "DEPLOYED": "assay_discovery",
}


def _payload(p):
    payload = p.get("payload")
    if payload is None:
        payload = p.get("data")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            payload = {}
    return payload if isinstance(payload, dict) else {}


def _for_mission(p, assembly_id):
    """A packet naming another assembly does not verify this mission."""
    other = _payload(p).get("assembly_id")
    return not (assembly_id and other and other != assembly_id)


def advance(conn, mission_id, packets):
    row = conn.execute("SELECT state, assembly_id, history FROM missions WHERE mission_id = ?",
                       (mission_id,)).fetchone()
    if row is None:
        raise KeyError(f"no mission {mission_id}")
    state, assembly_id = row["state"], row["assembly_id"]
    history = json.loads(row["history"] or "[]")
    cursor = (history[-1]["stream_epoch"], history[-1]["seq"]) if history else None

    ordered = sorted((dict(p) for p in packets), key=lambda p: (p["stream_epoch"], p["seq"]))
    if cursor is not None:
        ordered = [p for p in ordered if (p["stream_epoch"], p["seq"]) > cursor]

    i = STATES.index(state)
    tick = None
    for p in ordered:
        if i + 1 >= len(STATES):
            break
        nxt = STATES[i + 1]
        if p["kind"] != VERIFY[nxt] or not _for_mission(p, assembly_id):
            continue
        history.append({"from": STATES[i], "to": nxt, "kind": p["kind"],
                        "stream_epoch": p["stream_epoch"], "seq": p["seq"], "tick": p.get("tick")})
        i += 1
        tick = p.get("tick")

    if STATES[i] != state:
        conn.execute("UPDATE missions SET state = ?, history = ?, updated_tick = ? WHERE mission_id = ?",
                     (STATES[i], json.dumps(history), tick, mission_id))
    return STATES[i]
