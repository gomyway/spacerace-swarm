"""Shared-signature local sims; each part lives in its own module (see CONTRACT.md)."""
try:
    from spacerace.sim.ascent import run_ascent, load_step  # noqa: F401
except ImportError:
    pass
try:
    from spacerace.sim.landing import run_booster_landing  # noqa: F401
except ImportError:
    pass
try:
    from spacerace.sim.reentry import run_reentry  # noqa: F401
except ImportError:
    pass
