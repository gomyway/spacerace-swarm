"""Track agents tests: standard library only, no network, no LLM. Run: python3 -m unittest tests.test_agents"""
import json
import socket
import unittest
from unittest import mock

from spacerace import db, missions, strategist


def pkt(seq, kind, payload=None):
    return {"stream_epoch": 0, "seq": seq, "tick": seq, "kind": kind, "payload": payload or {}}


class MissionsTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect()
        self.seq = [pkt(i + 1, missions.VERIFY[s]) for i, s in enumerate(missions.STATES[1:])]

    def add(self, mid):
        self.conn.execute("INSERT INTO missions (mission_id, state) VALUES (?, 'PLANNED')", (mid,))

    def test_kinds_distinct(self):
        self.assertEqual(len(set(missions.VERIFY.values())), 6)

    def test_every_single_drop_stalls(self):
        for k in range(6):
            mid = f"m{k}"
            self.add(mid)
            got = missions.advance(self.conn, mid, self.seq[:k] + self.seq[k + 1:])
            self.assertEqual(got, missions.STATES[k], f"drop {missions.STATES[k + 1]}")
            row = self.conn.execute("SELECT state, history FROM missions WHERE mission_id=?", (mid,)).fetchone()
            self.assertEqual(row["state"], missions.STATES[k])
            self.assertEqual(len(json.loads(row["history"])), k)

    def test_full_and_out_of_order_and_incremental(self):
        self.add("a")
        self.assertEqual(missions.advance(self.conn, "a", list(reversed(self.seq))), "DEPLOYED")
        hist = json.loads(self.conn.execute("SELECT history FROM missions WHERE mission_id='a'").fetchone()[0])
        self.assertEqual([h["to"] for h in hist], missions.STATES[1:])
        # wrong order by seq stalls: LAUNCHED's packet before AWAITING_WEATHER's
        self.add("b")
        bad = [pkt(1, "order_fill"), pkt(2, "action_receipt"), pkt(3, "telemetry_pulse")]
        self.assertEqual(missions.advance(self.conn, "b", bad), "AWAITING_WEATHER")
        # a later call only counts packets after the last verified one
        self.assertEqual(missions.advance(self.conn, "b", bad + [pkt(4, "action_receipt")]), "LAUNCHED")


class StrategistTest(unittest.TestCase):
    def test_propose_stub(self):
        conn = db.connect()
        conn.execute("INSERT INTO missions (mission_id, state) VALUES ('m1', 'PLANNED')")

        def llm(prompt):
            return "ok:\n" + json.dumps([{"kind": "fuel", "params": {"assembly_id": "asm_starter_lifter_1"}},
                                         {"kind": "launch_transit", "params": {}}])
        with mock.patch.object(socket, "socket", side_effect=AssertionError("network")):
            ids = strategist.propose(conn, llm)
            strategist.propose(conn, lambda p: "[]")
        self.assertEqual(len(ids), 1)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM decisions_log").fetchone()[0], 2)
        rows = conn.execute("SELECT kind, status FROM directives").fetchall()
        self.assertEqual([tuple(r) for r in rows], [("spot_trade", "proposed")])
        self.assertTrue(all(r[0] in strategist.KINDS for r in conn.execute("SELECT kind FROM directives")))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM action_batches").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
