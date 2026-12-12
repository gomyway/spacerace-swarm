"""python3 -m tests.test_vehicle — design JSON validates against docs/schema-actions.json; budget sane."""
import json
import os

from design import vehicle as V

SCHEMA = json.load(open(os.path.join(V.ROOT, "docs", "schema-actions.json")))
ACTIONS = {a["kind"]: a for a in SCHEMA["actions"]}
ENUMS, TYPES = SCHEMA["enums"], SCHEMA["types"]


def validate(a):
    spec = ACTIONS[a["kind"]]
    missing = set(spec["required"]) - set(a)
    unknown = set(a) - set(spec["fields"]) - {"kind"}  # server is deny_unknown_fields
    assert not missing and not unknown, (a["kind"], missing, unknown)
    for m in a.get("modules", []):
        assert m in ENUMS["modules"], m
    if "frame" in a:
        assert a["frame"] in ENUMS["modules"] and a["frame"].startswith("frame_"), a["frame"]
    if "commodity" in a:
        assert a["commodity"] in ENUMS["commodities"]
    for s in a.get("stages", []):
        assert set(s) <= set(TYPES["StageSpec"]), set(s) - set(TYPES["StageSpec"])
        assert s["propellant"] in ENUMS["propellants"] and 8 <= s["nozzle_expansion_ratio"] <= 120
    if "fairing" in a:
        assert set(a["fairing"]) <= set(TYPES["FairingSpec"]) and a["fairing"]["diameter_m"] <= 9.5
    for k in ("lox", "lh2", "lch4", "rp1", "xenon"):
        if f"{k}_tonnes" in a:
            assert a[f"{k}_tonnes"] > 0
    if a["kind"] == "spot_trade":
        assert 0 < a["delta_tonnes"] <= 500
    if a["kind"] == "launch_transit" and "launch_azimuth_deg" in a:
        assert V.PAD["min_azimuth_deg"] <= a["launch_azimuth_deg"] <= V.PAD["max_azimuth_deg"]


def main():
    p = V.plan()
    for a in p["actions"] + p["fallback_actions"]:
        validate(a)
    # a bad action must fail validation
    try:
        validate({"kind": "build_assembly", "blueprint_id": "x", "node_id": "y", "bogus": 1})
        raise SystemExit("validator accepted unknown field")
    except AssertionError:
        pass

    st = p["station"]
    assert st["modules"].count("compute_cluster") == 1
    assert st["gen_kw"] * V.DUTY[p["orbit"]["node"]] >= st["draw_kw"]
    assert 238 <= st["t_cold"] and st["t_hot"] <= 335 and st["t_idle_cold"] >= 218
    assert abs(V.t_eq(100.0, 100.0, 0.0) - 309.6) < 0.5  # 9.19e9 = 309.6^4 -> Q == cap
    assert p["orbit"]["collision_pct"] <= 5.0  # never park in a Kessler cascade
    assert 9300 <= p["orbit"]["dv_ms"] <= 9800
    assert sum(b["dv_ms"] for b in p["budget"]) > p["orbit"]["dv_ms"]
    assert 0 < p["payback_ticks"] < 1000
    kit = next(a for a in p["actions"] if a["kind"] == "build_assembly")
    launch = next(a for a in p["actions"] if a["kind"] == "launch_transit")
    assert kit["packed"] and launch["kits"] == [kit["label"]]
    print(f"ok: payload {p['payload_t']:.2f} t -> {p['orbit']['node']}, payback {p['payback_ticks']:.0f} ticks")


if __name__ == "__main__":
    main()
