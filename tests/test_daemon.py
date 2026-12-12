"""python3 -m tests.test_daemon — offline checks of the daemon packet logic (no network)."""
import io, contextlib
from mission import daemon as D


def pulse(tick, rev, **asm):
    a = {"assembly_id": "asm-1", "node_id": "leo_return", "in_transit": False,
         "link_tier": "high_gain_pass", "battery_kwh": 300.0, "power_ratio": 1.0, "bus_temp_k": 290.0}
    a.update(asm)
    return {"seq": tick, "tick": tick, "kind": "telemetry_pulse",
            "data": {"tick": tick, "cash": 1e6, "orbital_compute_revenue_usd": rev, "assemblies": [a]}}


s = D.new_state()
assert D.handle_packet(s, {"kind": "hello", "stream_epoch": 0, "data": {"stream_epoch": 0}}) == []

# launch outcome
D.handle_packet(s, {"seq": 1, "tick": 1, "kind": "flight_playback", "data": {
    "id": "flt-1", "phase": "ascent", "outcome": "success", "assembly_id": "asm-1",
    "achieved_apoapsis_m": 224800.0, "achieved_periapsis_m": 162400.0}})
assert s["launch"]["outcome"] == "success" and s["last_seq"] == 1

# nominal: no action; revenue tracked
assert D.handle_packet(s, pulse(2, 0.0)) == []
assert D.handle_packet(s, pulse(3, 2700.0)) == []
assert s["compute_rev"] == 2700.0 and s["compute_rev_prev"] == 0.0

# hot -> throttle once, not repeated
acts = D.handle_packet(s, pulse(4, 2700.0, bus_temp_k=350.0))
assert acts == [{"kind": "set_policy", "assembly_id": "asm-1", "duty_cycle": 0.5}], acts
assert D.handle_packet(s, pulse(5, 2700.0, bus_temp_k=352.0)) == []
assert any("hot" in x for x in s["alarms"])
# runaway -> shed load
assert D.handle_packet(s, pulse(6, 2700.0, bus_temp_k=400.0))[0]["duty_cycle"] == 0.0
assert any("RUNAWAY" in x for x in s["alarms"])
# recovered -> back to full
assert D.handle_packet(s, pulse(7, 2700.0))[0]["duty_cycle"] == 1.0
# low battery -> throttle
assert D.handle_packet(s, pulse(8, 2700.0, battery_kwh=5.0))[0]["duty_cycle"] == 0.5
# not in high_gain_pass -> no commands (would go to store-and-forward)
s2 = D.new_state()
assert D.handle_packet(s2, pulse(1, 0.0, link_tier="low_rate_beacon", bus_temp_k=400.0)) == []

# idempotency key deterministic
a = [{"kind": "set_policy", "assembly_id": "asm-1", "duty_cycle": 0.5}]
assert D.idem_key(4, a) == D.idem_key(4, a) == "daemon-t4-asm-1@0.5"

# dry-run never touches network
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    D.submit(a, 4, token=None, execute=False)
assert "DRY-RUN" in buf.getvalue()

line = D.status_line(s)
assert "launch=success 225x162km" in line and "compute_rev=2700.0" in line, line
print("test_daemon OK")
