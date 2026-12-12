"""Company stream ingestor -> sqlite data/stream.db keyed (stream_epoch, seq).

WS /ws/company/stream (websockets pkg) with HTTP backfill; falls back to polling
GET /v1/company/stream if websockets is missing. Read-only: only $0 calls.

    python3 -m sr.ingest [--seconds N] [--poll] [--db data/stream.db]
"""
import argparse
import asyncio
import json
import os
import sqlite3
import sys
import time
import urllib.parse

from sr.client import Client

DEFAULT_DB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "stream.db")


def log(*a):
    print("[ingest]", *a, file=sys.stderr, flush=True)


class Store:
    def __init__(self, path=DEFAULT_DB):
        if path != ":memory:":
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS packets (stream_epoch INTEGER, seq INTEGER, tick INTEGER, kind TEXT,
                data TEXT, received_at REAL, PRIMARY KEY (stream_epoch, seq));
            CREATE INDEX IF NOT EXISTS packets_kind ON packets(kind, tick);
            CREATE TABLE IF NOT EXISTS cursor (id INTEGER PRIMARY KEY CHECK (id = 1), stream_epoch INTEGER, last_seq INTEGER);
            CREATE TABLE IF NOT EXISTS stream_log (at REAL, event TEXT, detail TEXT);
            INSERT OR IGNORE INTO cursor VALUES (1, NULL, 0);
        """)
        self.db.commit()

    @property
    def cursor(self):
        """(stream_epoch or None, last_seq)"""
        return self.db.execute("SELECT stream_epoch, last_seq FROM cursor").fetchone()

    def note(self, event, detail):
        log(event, detail)
        self.db.execute("INSERT INTO stream_log VALUES (?,?,?)", (time.time(), event, json.dumps(detail)))
        self.db.commit()

    def sync_epoch(self, epoch, latest_seq, min_available_seq=None):
        """Apply protocol.md §4.1 step 4 rules. Returns after_seq to resume from."""
        stored_epoch, last_seq = self.cursor
        if stored_epoch is None:
            self.db.execute("UPDATE cursor SET stream_epoch=?", (epoch,))
            self.db.commit()
        elif epoch != stored_epoch or latest_seq < last_seq:
            # ponytail: no auto cold-recovery (GET /v1/company/state is metered); daemon decides.
            self.note("epoch_reset", {"from": [stored_epoch, last_seq], "to_epoch": epoch, "latest_seq": latest_seq})
            self.db.execute("UPDATE cursor SET stream_epoch=?, last_seq=0", (epoch,))
            self.db.commit()
            return 0
        if min_available_seq is not None and last_seq and last_seq + 1 < min_available_seq:
            self.note("gap_evicted", {"have": last_seq, "min_available_seq": min_available_seq})
        return last_seq

    def put(self, packet):
        """Idempotent insert + atomic cursor advance. Returns True if new."""
        if "seq" not in packet:
            return False
        epoch = self.cursor[0] or 0
        with self.db:
            cur = self.db.execute("INSERT OR IGNORE INTO packets VALUES (?,?,?,?,?,?)",
                                  (epoch, packet["seq"], packet.get("tick"), packet.get("kind"),
                                   json.dumps(packet.get("data")), time.time()))
            self.db.execute("UPDATE cursor SET last_seq=MAX(last_seq, ?)", (packet["seq"],))
        return cur.rowcount == 1

    def count(self, kind=None):
        q, a = ("SELECT COUNT(*) FROM packets WHERE kind=?", (kind,)) if kind else ("SELECT COUNT(*) FROM packets", ())
        return self.db.execute(q, a).fetchone()[0]


def backfill(client, store):
    """Drain GET /v1/company/stream from our cursor. Returns packets newly stored."""
    new = 0
    while True:
        r = client.get("/v1/company/stream", after_seq=store.cursor[1], limit=1000)
        if "stream_epoch" in r:
            store.sync_epoch(r["stream_epoch"], r["latest_seq"], r.get("min_available_seq"))
        new += sum(store.put(p) for p in r.get("packets", []))
        if not r.get("has_more") or not r.get("packets"):
            return new


def handle_frame(msg, client, store, on_packet=None):
    """Dispatch one WS frame. Returns 'hello' / 'lagged' / 'packet' / 'dup' / 'other'."""
    kind = msg.get("kind")
    if kind == "hello" and "seq" not in msg:
        before = store.cursor[1]
        if store.sync_epoch(msg.get("stream_epoch", 0), msg["latest_seq"], msg.get("min_available_seq")) < before:
            backfill(client, store)  # epoch reset: socket opened at old after_seq, replay new epoch from 0
        return "hello"
    if kind == "stream_lagged" and "seq" not in msg:
        store.note("stream_lagged", msg)
        backfill(client, store)
        return "lagged"
    if "seq" in msg:
        if store.put(msg):
            if on_packet:
                on_packet(msg)
            return "packet"
        return "dup"
    store.note("unknown_frame", msg)
    return "other"


async def run_ws(client, store, seconds=None, on_packet=None):
    import websockets
    deadline = time.monotonic() + seconds if seconds else None
    delays, n = (0.5, 1, 2, 5), 0
    ws_base = client.base_url.replace("https://", "wss://").replace("http://", "ws://")
    while deadline is None or time.monotonic() < deadline:
        try:
            ticket = client.ws_ticket()["ticket"]
            qs = urllib.parse.urlencode({"ticket": ticket, "after_seq": store.cursor[1]})
            async with websockets.connect(f"{ws_base}/ws/company/stream?{qs}", max_size=None) as ws:
                n = 0
                while True:
                    left = None if deadline is None else deadline - time.monotonic()
                    if left is not None and left <= 0:
                        return
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=left)
                    except asyncio.TimeoutError:
                        return
                    # ponytail: stream_lagged backfill is sync HTTP inside the loop; fine at 1 tick/s
                    r = handle_frame(json.loads(raw), client, store, on_packet)
                    log(r, raw[:160] if isinstance(raw, str) else "")
        except Exception as e:  # reconnect with capped backoff, fresh ticket each time
            log("ws error:", repr(e))
            await asyncio.sleep(delays[min(n, len(delays) - 1)])
            n += 1


def run_poll(client, store, seconds=None, interval=1.0):
    deadline = time.monotonic() + seconds if seconds else None
    while deadline is None or time.monotonic() < deadline:
        n = backfill(client, store)
        if n:
            log(f"poll +{n} (last_seq={store.cursor[1]})")
        time.sleep(interval)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=None, help="stop after N s (default: forever)")
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--poll", action="store_true", help="force HTTP polling")
    a = ap.parse_args(argv)
    client, store = Client(), Store(a.db)
    backfill(client, store)  # catch up first; WS replay then dedups
    try:
        import websockets  # noqa: F401
        use_ws = not a.poll
    except ImportError:
        use_ws = False
    if use_ws:
        asyncio.run(run_ws(client, store, a.seconds))
    else:
        run_poll(client, store, a.seconds)
    log(f"done: {store.count()} packets, cursor={store.cursor}")


if __name__ == "__main__":
    main()
