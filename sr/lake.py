"""Always-on, $0 data lake: saves everything the free API exposes, before the server's 16-tick window drops it.

  - our company stream (telemetry, receipts, events, flight_playback, ...) -> data/stream.db  (sr.ingest, WS + backfill)
  - /v1/company/events catch-up (recent_flights, action_results, events, comms, geo_scans) -> data/lake.db
  - public: leaderboard, market/macro, market/orderbook, rfps, p2p/listings, comms (every POLL_S), catalog (every CATALOG_S)
Snapshots are deduplicated by content hash, so an unchanged endpoint costs one row per change, not per poll.
Never calls the metered /v1/company/telemetry or /v1/company/state. Posts nothing.

  python3 -m sr.lake                 # run forever (use scripts/lake.sh to auto-restart)
  python3 -m sr.lake --export DIR    # write every saved flight to DIR/*.json
  python3 -m sr.lake --stats
"""
import argparse, asyncio, hashlib, json, os, sqlite3, sys, threading, time

from sr.client import Client
from sr import ingest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LAKE_DB = os.path.join(ROOT, "data", "lake.db")
POLL_S, CATALOG_S = 10.0, 600.0  # 4 ticks at 2.5 s/tick: well inside the 16-tick retention window
PUBLIC = ["/v1/leaderboard", "/v1/market/macro", "/v1/market/orderbook", "/v1/rfps", "/v1/p2p/listings", "/v1/comms"]


def open_lake(path=LAKE_DB):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE IF NOT EXISTS snapshots (endpoint TEXT, tick INTEGER, fetched_at REAL, sha TEXT, body TEXT,"
               " PRIMARY KEY (endpoint, sha))")
    return db


def save(db, endpoint, body, tick):
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"))
    sha = hashlib.sha256(raw.encode()).hexdigest()
    cur = db.execute("INSERT OR IGNORE INTO snapshots VALUES (?,?,?,?,?)", (endpoint, tick, time.time(), sha, raw))
    db.commit()
    return cur.rowcount


def poll_once(client, db, with_catalog=False):
    tick = client.whoami()["tick"]  # $0 handshake
    new = 0
    for ep in PUBLIC + (["/v1/catalog"] if with_catalog else []):
        try:
            new += save(db, ep, client.get(ep), tick)
        except Exception as e:  # one bad endpoint must not stop the lake
            print("[lake]", ep, repr(e), file=sys.stderr, flush=True)
    new += save(db, "/v1/company/events", client.get("/v1/company/events", since_tick=max(0, tick - 16)), tick)
    return tick, new


def run_stream():
    client, store = Client(), ingest.Store()
    while True:  # ingest.run_ws reconnects itself; this only guards against it returning or crashing
        try:
            ingest.backfill(client, store)
            asyncio.run(ingest.run_ws(client, store))
        except Exception as e:
            print("[lake] stream:", repr(e), file=sys.stderr, flush=True)
        time.sleep(5)


def run_forever():
    threading.Thread(target=run_stream, daemon=True).start()
    client, db, last_cat = Client(), open_lake(), 0.0
    while True:
        try:
            cat = time.time() - last_cat > CATALOG_S
            tick, new = poll_once(client, db, cat)
            last_cat = time.time() if cat else last_cat
            print("[lake] tick %s +%d snapshots" % (tick, new), file=sys.stderr, flush=True)
        except Exception as e:
            print("[lake] poll:", repr(e), file=sys.stderr, flush=True)
        time.sleep(POLL_S)


def flights(stream_db=ingest.DEFAULT_DB, lake_db=LAKE_DB):
    """Every saved flight: stream flight_playback packets + events.recent_flights, deduplicated."""
    out = {}
    if os.path.exists(stream_db):
        for tick, payload in sqlite3.connect(stream_db).execute(
                "SELECT tick, data FROM packets WHERE kind = 'flight_playback' ORDER BY seq"):
            f = json.loads(payload)
            out[f.get("flight_id") or hashlib.sha256(payload.encode()).hexdigest()[:16]] = dict(f, _tick=tick)
    if os.path.exists(lake_db):
        for tick, body in open_lake(lake_db).execute(
                "SELECT tick, body FROM snapshots WHERE endpoint = '/v1/company/events'"):
            for f in json.loads(body).get("recent_flights") or []:
                raw = json.dumps(f, sort_keys=True)
                out.setdefault(f.get("flight_id") or hashlib.sha256(raw.encode()).hexdigest()[:16], dict(f, _tick=tick))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--export", metavar="DIR")
    ap.add_argument("--stats", action="store_true")
    a = ap.parse_args(argv)
    if a.export:
        os.makedirs(a.export, exist_ok=True)
        fl = flights()
        for k, f in fl.items():
            json.dump(f, open(os.path.join(a.export, "%s.json" % k), "w"), indent=1)
        print("exported %d flights to %s" % (len(fl), a.export))
    elif a.stats:
        db = open_lake()
        for row in db.execute("SELECT endpoint, count(*), min(tick), max(tick) FROM snapshots GROUP BY endpoint"):
            print(*row)
        if os.path.exists(ingest.DEFAULT_DB):
            for row in sqlite3.connect(ingest.DEFAULT_DB).execute("SELECT kind, count(*) FROM packets GROUP BY kind"):
                print("stream", *row)
        print("flights", len(flights()))
    else:
        run_forever()


if __name__ == "__main__":
    main()
