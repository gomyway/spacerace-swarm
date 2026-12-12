"""sr.lake: dedup by content, events catch-up saved, flights exported from both sources. Offline."""
import json, os, sqlite3, tempfile
from sr import lake, ingest


class FakeClient:
    def __init__(self):
        self.paths = []

    def whoami(self):
        return {"tick": 100}

    def get(self, path, **kw):
        self.paths.append(path)
        if path == "/v1/company/events":
            return {"recent_flights": [{"flight_id": "fl-2", "outcome": "orbit"}], "events": []}
        return {"path": path}


def main():
    d = tempfile.mkdtemp()
    db = lake.open_lake(os.path.join(d, "lake.db"))
    c = FakeClient()
    _, n1 = lake.poll_once(c, db, with_catalog=True)
    _, n2 = lake.poll_once(c, db)
    assert n1 == len(lake.PUBLIC) + 2 and n2 == 0, (n1, n2)  # unchanged bodies are not stored twice
    assert not any(p in ("/v1/company/telemetry", "/v1/company/state") for p in c.paths)  # never metered
    s = ingest.Store(os.path.join(d, "stream.db"))
    s.sync_epoch(1, 0)
    s.put({"seq": 1, "tick": 99, "kind": "flight_playback", "data": {"flight_id": "fl-1", "outcome": "orbit"}})
    s.put({"seq": 2, "tick": 99, "kind": "telemetry_pulse", "data": {}})
    fl = lake.flights(os.path.join(d, "stream.db"), os.path.join(d, "lake.db"))
    assert set(fl) == {"fl-1", "fl-2"}, fl
    print("OK")


if __name__ == "__main__":
    main()
