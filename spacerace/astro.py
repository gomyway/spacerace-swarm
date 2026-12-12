"""Launch geometry helpers (/docs/physics section 2). Standard library only."""
import math


def launch_azimuth(lat_deg, incl_deg):
    """Direct-ascent launch azimuth in degrees: asin(cos(incl) / cos(lat)).

    Raises ValueError when the inclination is below |lat| (not reachable by direct ascent).
    """
    if incl_deg < abs(lat_deg):
        raise ValueError(f'inclination {incl_deg} deg < |latitude| {abs(lat_deg)} deg')
    ratio = math.cos(math.radians(incl_deg)) / math.cos(math.radians(lat_deg))
    return math.degrees(math.asin(max(-1.0, min(1.0, ratio))))
