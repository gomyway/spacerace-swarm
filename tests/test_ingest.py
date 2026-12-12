"""python3 -m tests.test_ingest  (unit, no network). --live ingests ~10 s read-only into data/stream.db."""
import sys

from sr.ingest import Store, backfill, handle_frame


def pkt(seq, kind="telemetry_pulse"):
    return {"seq": seq, "tick": seq + 100, "kind": kind, "data": {"tick": seq + 100}}


class FakeClient:
    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def get(self, path, **params):
        self.calls.append(params)
        return self.pages.pop(0)


def page(packets, epoch=0, has_more=False, latest=None, min_av=1):
    return {"stream_epoch": epoch, "latest_seq": latest or (packets[-1]["seq"] if packets else 0),
            "min_available_seq": min_av, "has_more": has_more, "packets": packets}


def main():
    s = Store(":memory:")
    assert s.cursor == (None, 0)

    # backfill pages through has_more and dedups
    fc = FakeClient([page([pkt(1), pkt(2)], has_more=True, latest=3), page([pkt(2), pkt(3)])])
    assert backfill(fc, s) == 3 and s.cursor == (0, 3) and s.count() == 3
    assert [c["after_seq"] for c in fc.calls] == [0, 2]

    # WS frames: hello same epoch, packets, dup
    fc = FakeClient([])
    hello = {"kind": "hello", "stream_epoch": 0, "latest_seq": 3, "min_available_seq": 1}
    assert handle_frame(hello, fc, s) == "hello" and fc.calls == []
    got = []
    assert handle_frame(pkt(4, "action_receipt"), fc, s, got.append) == "packet" and got[0]["seq"] == 4
    assert handle_frame(pkt(4), fc, s) == "dup" and s.cursor == (0, 4)
    assert s.count("action_receipt") == 1

    # stream_lagged -> HTTP backfill from cursor
    fc = FakeClient([page([pkt(5), pkt(6)])])
    lag = {"kind": "stream_lagged", "skipped": 2, "latest_seq": 6, "min_available_seq": 1}
    assert handle_frame(lag, fc, s) == "lagged" and fc.calls[0]["after_seq"] == 4 and s.cursor == (0, 6)

    # epoch reset: new epoch -> cursor 0, replay from 0, old rows kept under old epoch
    fc = FakeClient([page([pkt(1), pkt(2)], epoch=1)])
    assert handle_frame({"kind": "hello", "stream_epoch": 1, "latest_seq": 2, "min_available_seq": 1}, fc, s) == "hello"
    assert fc.calls[0]["after_seq"] == 0 and s.cursor == (1, 2) and s.count() == 8

    # same epoch but latest_seq went backwards -> also reset
    s2 = Store(":memory:")
    s2.sync_epoch(0, 10)
    s2.put(pkt(10))
    assert s2.sync_epoch(0, 3) == 0 and s2.cursor == (0, 0)

    # eviction gap logged
    s3 = Store(":memory:")
    s3.sync_epoch(0, 5)
    s3.put(pkt(5))
    s3.sync_epoch(0, 50, min_available_seq=40)
    assert s3.db.execute("SELECT event FROM stream_log").fetchall() == [("gap_evicted",)]

    if "--live" in sys.argv:
        from sr.ingest import main as ingest_main
        ingest_main(["--seconds", "10"])
        s = Store()
        print("live:", s.count(), "packets; cursor", s.cursor,
              s.db.execute("SELECT kind, COUNT(*) FROM packets GROUP BY kind").fetchall())
    print("test_ingest OK")


if __name__ == "__main__":
    main()
