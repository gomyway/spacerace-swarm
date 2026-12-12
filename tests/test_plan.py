"""python3 -m tests.test_plan — azimuth formula, both dry-run plans, schema validity, LAUNCH-phrase gate."""
import json
import math

from mission import azimuth, plan
from sr.client import validate_actions

LAT = -30.955


def test_azimuth():
    for inc in (40.0, 51.64, 60.0, 97.6, 100.0):
        r = azimuth.solve(LAT, inc)
        assert r["exact"] and -15 <= r["az"] <= 185, r
        # cos(inc) = cos(lat) * sin(az)
        assert abs(math.cos(math.radians(inc)) - math.cos(math.radians(LAT)) * math.sin(math.radians(r["az"]))) < 1e-4
    assert azimuth.solve(LAT, 51.64)["az"] == 46.358
    assert azimuth.solve(LAT, 97.6)["az"] == -8.872        # retrograde SSO: only the -15..0 window works
    assert not azimuth.solve(LAT, 120.0)["exact"]          # needs az -45: outside corridor
    low = azimuth.solve(LAT, 28.5)                          # below |lat|: unreachable directly
    assert not low["exact"] and low["az"] == 90.0 and 320 < low["dv_plane_ms"] < 330, low
    assert abs(azimuth.achieved_inclination(0.0, 90.0)) < 1e-9


def _actions(p):
    return [a for s in p["steps"] for a in s["actions"]]


def test_launch_plan():
    p = plan.build("launch", prop={"lox": 900.0, "lch4": 250.0})
    names = [s["name"] for s in p["steps"]]
    assert names == ["buy_propellant", "refuel_lifter", "design_payload", "build_payload_kit", "upload_software",
                     "bind_flight_software", "launch", "deploy_payload", "start_compute"], names
    for s in p["steps"]:
        validate_actions(s["actions"])
        assert len(s["actions"]) <= 64
    trades = p["steps"][0]["actions"]
    assert all(abs(t["delta_tonnes"]) <= 500 for t in trades)
    assert sum(t["delta_tonnes"] for t in trades if t["commodity"] == "lox") == 900.0
    launch = p["steps"][6]
    assert launch["gate"] == "weather_clear"
    la = launch["actions"][0]
    assert la["kind"] == "launch_transit" and la["weather_override"] is False and -15 <= la["launch_azimuth_deg"] <= 185
    phases = {a["phase"] for a in _actions(p) if a["kind"] == "bind_flight_software"}
    assert phases == {"ascent", "booster_landing", "atmospheric_reentry"}
    assert any(a["kind"] == "upload_site_autonomy" for a in _actions(p))
    assert plan.build("launch", prop={"lox": 900.0, "lch4": 250.0}) == p  # deterministic keys
    assert len({s["key"] for s in p["steps"]}) == len(p["steps"])


def test_return_plan():
    p = plan.build("return", entry_fpa=-5.0)
    for s in p["steps"]:
        validate_actions(s["actions"])
    lt = p["steps"][-1]["actions"][0]
    assert lt["destination_node"] == plan.HOME and lt["entry_fpa_deg"] == -5.0 and "tof_hours" in lt
    assert "launch_azimuth_deg" not in lt
    try:
        plan.build("return", entry_fpa=0.0)
        raise AssertionError("fpa 0 accepted")
    except ValueError:
        pass


class NoPost:
    def __getattr__(self, name):
        raise AssertionError(f"client.{name} called")


def test_refuses_without_phrase():
    out = []
    for typed in ("yes", "launch", "LAUNCH ", ""):
        rc = plan.main(["--execute", "--prop", "lox=1,lch4=1"], ask=lambda _p, t=typed: t, client=NoPost(),
                       out=out.append)
        assert rc != 0, typed
    rc = plan.main(["--execute"], ask=lambda _p: (_ for _ in ()).throw(EOFError()), client=NoPost(), out=out.append)
    assert rc != 0
    assert plan.main([], ask=lambda _p: "LAUNCH", client=NoPost(), out=out.append) == 0  # dry-run never posts
    assert plan.main(["--return", "--json"], client=NoPost(), out=out.append) == 0
    json.loads(out[-2])


def test_execute_with_fake_client():
    class Fake:
        def __init__(self):
            self.tick, self.posted = 100, []

        def whoami(self):
            self.tick += 1
            return {"tick": self.tick, "home_spaceport": {"weather": {"clearance": "clear"}}}

        def post_actions(self, actions, execute=False, key=None):
            assert execute and key
            self.posted.append(key)
            return {"ok": True}

        def get(self, path, **kw):
            return {"events": [{"ok": True, "summary": "fine"}]}

    p = plan.build("return", entry_fpa=-5.0)
    f = Fake()
    assert plan.execute(p, f, ask=lambda _p: "yes", sleep=lambda _s: None, out=lambda *_: None)
    assert f.posted == [s["key"] for s in p["steps"]]
    f2 = Fake()
    assert not plan.execute(p, f2, ask=lambda _p: "no", sleep=lambda _s: None, out=lambda *_: None)
    assert f2.posted == []


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
    print("test_plan OK")
