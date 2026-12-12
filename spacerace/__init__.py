"""ancientscience Space Race ground segment (Mountain View swarm hackathon, 2026-12-12)."""

# Team spending hold (Leo, issue #5). Every script that can spend refuses while True: scripts/fly.py,
# scripts/launch_compute_sat.py, scripts/meo_compute.py. Only Leo lifts it.
HOLD = False  # Leo, 2026-12-12 ~14:40 PT: lifted ONLY for Pramod to build beam-kit-lb1 and refuel zerog-lifter-1; back to True after their receipts
