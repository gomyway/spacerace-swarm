"""1 s ground-segment fast loop. Observe-only by default.

  python3 -m mission.daemon [--seconds N] [--execute]

Packet source: sr/ingest.py's sqlite db (data/stream.db) if present, else polls
GET /v1/company/stream ($0, read-only). Tracks the launch flight_playback outcome,
compute revenue, pass state and battery/thermal alarms. With --execute (plus an
interactive "yes") it submits corrective set_policy actions with idempotency keys;
otherwise it only prints what it would send.
"""
import argparse, json, os, sqlite3, sys, time, urllib.request, urllib.error

BASE = "https://space-race.durableintel.com"
DB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "stream.db")

# Thresholds from docs/physics.md §5 (bus limits; compute junction derate 335..385 K).
T_FREEZE, T_COLD, T_DERATE, T_HOT = 218.0, 238.0, 335.0, 385.0
MIN_POWER_RATIO = 0.9
LOW_BATTERY_KWH = 20.0  # ponytail: absolute kWh (pulse has no battery cap); tune per blueprint


def new_state():
    return {"tick": None, "cash": None, "compute_rev": None, "compute_rev_prev": None,
            "launch": None, "assemblies": {}, "duty": {}, "alarms": [], "last_seq": 0,
            "epoch": None, "notes": []}


def desired_duty(a):
    """Duty cycle the daemon wants for a Tier-1 assembly, or None if no opinion."""
    t, pr, batt = a.get("bus_temp_k"), a.get("power_ratio"), a.get("battery_kwh")
    if t is None:
        return None
    if t >= T_HOT or t < T_FREEZE:
        return 0.0 if t >= T_HOT else 1.0  # too hot: shed load; freezing: cluster's own heat warms the bus
    if t > T_DERATE:
        return 0.5
    if (pr is not None and pr < MIN_POWER_RATIO) or (batt is not None and batt < LOW_BATTERY_KWH):
        return 0.5
    return 1.0


def alarms_for(a):
    out, aid = [], a.get("assembly_id")
    t = a.get("bus_temp_k")
    if t is not None:
        if t > 395: out.append(f"{aid} THERMAL_RUNAWAY {t:.0f}K")
        elif t > T_DERATE: out.append(f"{aid} hot {t:.0f}K")
        elif t < T_FREEZE: out.append(f"{aid} FREEZE {t:.0f}K")
        elif t < T_COLD: out.append(f"{aid} cold {t:.0f}K")
    if a.get("battery_kwh") is not None and a["battery_kwh"] < LOW_BATTERY_KWH:
        out.append(f"{aid} battery {a['battery_kwh']:.0f}kWh")
    if a.get("power_ratio") is not None and a["power_ratio"] < MIN_POWER_RATIO:
        out.append(f"{aid} power_ratio {a['power_ratio']:.2f}")
    if a.get("has_fault") or a.get("fault_flag"):
        out.append(f"{aid} FAULT")
    if a.get("alive") is False:
        out.append(f"{aid} DEAD")
    return out


def handle_packet(state, pkt):
    """Fold one CompanyStreamPacket into state; return list of set_policy actions wanted."""
    kind, d = pkt.get("kind"), pkt.get("data") or {}
    if "seq" in pkt:
        state["last_seq"] = max(state["last_seq"], pkt["seq"])
    if kind == "hello":
        if state["epoch"] is not None and d.get("stream_epoch") != state["epoch"]:
            state["notes"].append("epoch reset")
            state["last_seq"] = 0
        state["epoch"] = d.get("stream_epoch", pkt.get("stream_epoch"))
        return []
    if kind == "stream_lagged":
        state["notes"].append(f"lagged skipped={d.get('skipped', pkt.get('skipped'))}")
        return []
    if kind == "flight_playback":
        if d.get("phase") == "ascent":
            state["launch"] = {k: d.get(k) for k in ("id", "assembly_id", "outcome", "diagnostic",
                               "achieved_apoapsis_m", "achieved_periapsis_m", "booster_recovered")}
        else:
            state["notes"].append(f"{d.get('phase')} {d.get('assembly_id')}: {d.get('outcome')}")
        return []
    if kind == "event":
        if d.get("severity") in ("warning", "critical", "error"):
            state["notes"].append(f"{d.get('category')}: {d.get('message')}")
        return []
    if kind == "action_receipt":
        if not d.get("ok"):
            state["notes"].append(f"receipt FAIL: {d.get('summary')}")
        return []
    if kind != "telemetry_pulse":
        return []

    state["tick"], state["cash"] = d.get("tick", pkt.get("tick")), d.get("cash")
    rev = d.get("orbital_compute_revenue_usd")
    if rev is not None:
        state["compute_rev_prev"], state["compute_rev"] = state["compute_rev"], rev
    state["alarms"], actions = [], []
    for a in d.get("assemblies") or []:
        aid = a.get("assembly_id")
        state["assemblies"][aid] = a
        state["alarms"] += alarms_for(a)
        # Only Tier-1 high_gain_pass gives full telemetry and executes commands immediately.
        if a.get("link_tier") != "high_gain_pass" or a.get("in_transit"):
            continue
        want = desired_duty(a)
        if want is not None and state["duty"].get(aid, 1.0) != want:
            actions.append({"kind": "set_policy", "assembly_id": aid, "duty_cycle": want})
            state["duty"][aid] = want
    return actions


def idem_key(tick, actions):
    return f"daemon-t{tick}-" + "-".join(f"{a['assembly_id']}@{a['duty_cycle']}" for a in actions)


def status_line(state):
    rev, prev = state["compute_rev"], state["compute_rev_prev"]
    drev = f"+{rev - prev:.0f}" if rev is not None and prev is not None else "?"
    L = state["launch"]
    if L:
        launch = f"{L['outcome']} {(L['achieved_apoapsis_m'] or 0)/1e3:.0f}x{(L['achieved_periapsis_m'] or 0)/1e3:.0f}km"
    else:
        launch = "none"
    tiers = ",".join(f"{k}:{(v.get('link_tier') or '?')[:4]}" for k, v in state["assemblies"].items()) or "-"
    cash = f"{state['cash']:.0f}" if isinstance(state["cash"], (int, float)) else "?"
    s = (f"t={state['tick']} seq={state['last_seq']} cash={cash} compute_rev={rev} ({drev}) "
         f"launch={launch} pass=[{tiers}] alarms={state['alarms'] or '-'}")
    if state["notes"]:
        s += f" notes={state['notes'][-3:]}"
        state["notes"].clear()
    return s


# ---- I/O ----------------------------------------------------------------------------

def http(path, token=None, body=None):
    h = {"Accept": "application/json", "X-Spacerace-Source": "daemon"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    data = None
    if body is not None:
        data, h["Content-Type"] = json.dumps(body).encode(), "application/json"
    req = urllib.request.Request(BASE + path, data=data, headers=h, method="POST" if body is not None else "GET")
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())


def read_db(after_seq):
    """Read packets from sr/ingest.py's sqlite db without assuming its exact schema:
    any table with a `seq` column and a column holding packet/data JSON."""
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        for (tbl,) in con.execute("SELECT name FROM sqlite_master WHERE type='table'"):
            cols = [r[1] for r in con.execute(f"PRAGMA table_info('{tbl}')")]
            if "seq" not in cols:
                continue
            out = []
            for row in con.execute(f"SELECT * FROM '{tbl}' WHERE seq > ? ORDER BY seq LIMIT 1000", (after_seq,)):
                r = dict(zip(cols, row))
                pkt = None
                for c in ("packet", "raw", "json", "payload", "data"):
                    if isinstance(r.get(c), str):
                        try:
                            pkt = json.loads(r[c])
                        except ValueError:
                            continue
                        break
                if isinstance(pkt, dict) and "kind" not in pkt:  # column held only `data`
                    pkt = {"seq": r["seq"], "tick": r.get("tick"), "kind": r.get("kind"), "data": pkt}
                if isinstance(pkt, dict):
                    pkt.setdefault("seq", r["seq"])
                    out.append(pkt)
            return out
    finally:
        con.close()
    return []


def fetch_packets(state, token):
    if os.path.exists(DB):
        try:
            return read_db(state["last_seq"])
        except sqlite3.Error as e:
            state["notes"].append(f"db error {e}; falling back to HTTP")
    if not token:
        return []
    out, after = [], state["last_seq"]
    while True:
        r = http(f"/v1/company/stream?after_seq={after}&limit=1000", token)
        if state["epoch"] is not None and r.get("stream_epoch") != state["epoch"]:
            state["notes"].append("epoch reset")
        state["epoch"] = r.get("stream_epoch")
        if r.get("buffer_evicted_before_seq") and after and r["buffer_evicted_before_seq"] > after + 1:
            state["notes"].append(f"gap: evicted before seq {r['buffer_evicted_before_seq']}")
        pk = r.get("packets") or []
        out += pk
        if not r.get("has_more") or not pk:
            return out
        after = pk[-1]["seq"]


def submit(actions, tick, token, execute):
    body = {"actions": actions, "idempotency_key": idem_key(tick, actions)}
    if not execute:
        print("  DRY-RUN would POST /v1/company/actions", json.dumps(body))
        return
    try:
        print("  POST", http("/v1/company/actions", token, body))
    except urllib.error.URLError as e:  # safe to retry next tick: deterministic idempotency key
        print("  POST failed:", e)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=0, help="stop after N seconds (0 = forever)")
    ap.add_argument("--execute", action="store_true", help="actually submit set_policy actions")
    ap.add_argument("--whoami-every", type=int, default=10)
    args = ap.parse_args(argv)
    token = os.environ.get("SPACERACE_API_TOKEN")
    if args.execute:
        if not token:
            sys.exit("--execute needs SPACERACE_API_TOKEN")
        if input("Daemon will SUBMIT LIVE set_policy actions. Type 'yes': ").strip() != "yes":
            sys.exit("aborted")
    print(f"daemon: mode={'EXECUTE' if args.execute else 'observe-only'} "
          f"source={'sqlite ' + DB if os.path.exists(DB) else 'HTTP /v1/company/stream'} token={'yes' if token else 'NO'}")
    state, start, n = new_state(), time.time(), 0
    while not args.seconds or time.time() - start < args.seconds:
        t0 = time.time()
        try:
            if token and n % args.whoami_every == 0:
                w = http("/v1/company/whoami", token)
                state["compute_rev_prev"] = state["compute_rev"]
                state["compute_rev"], state["cash"], state["tick"] = (
                    w.get("orbital_compute_revenue_usd"), w.get("cash_usd"), w.get("tick"))
            elif not token and n % args.whoami_every == 0:
                state["tick"] = http("/v1/health").get("tick")
                state["notes"].append("no token: public /v1/health only")
            for pkt in fetch_packets(state, token):
                acts = handle_packet(state, pkt)
                if acts:
                    submit(acts, pkt.get("tick"), token, args.execute)
        except (urllib.error.URLError, OSError, ValueError) as e:
            state["notes"].append(f"io error: {e}")
        print(status_line(state), flush=True)
        n += 1
        time.sleep(max(0.0, 1.0 - (time.time() - t0)))


if __name__ == "__main__":
    main()
