"""Coolant-loop leak isolation in gnc/compute_site.py (server alert: 'switch coolant_loop=2 to isolate onto Loop-B')."""
import os
from sr.vmcheck import run

SRC = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "gnc", "compute_site.py")).read()


def main():
    mem = {}
    # (loop_a_kpa, loop_b_kpa, expected) per tick: A leaks at 15.6 kPa/tick, then repaired, then B fails, then both.
    seq = [(250, 250, "dual"), (250, 250, "dual"), (234.4, 250, "loop_b"), (218.8, 250, "loop_b"),
           (218.8, 250, "loop_b"), (0, 250, "loop_b"), (250, 250, "dual"), (250, 100, "loop_a"), (100, 100, "dual")]
    for la, lb, want in seq:
        out = run(SRC, "step_site", {"loop_a_kpa": la, "loop_b_kpa": lb, "bus_temp_k": 300, "battery_pct": 80}, mem)
        assert out["coolant_loop"] == want, (la, lb, out["coolant_loop"], want)
    assert run(SRC, "step_site", {"bus_temp_k": 300}, {})["coolant_loop"] == "dual"  # missing keys
    print("OK")


if __name__ == "__main__":
    main()
