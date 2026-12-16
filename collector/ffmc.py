"""Hourly Fine Fuel Moisture Code (Van Wagner 1977; hourly CFFDRS update).

Inputs are degrees Celsius, relative humidity percent, wind km/h and rain mm.
See https://search.r-project.org/CRAN/refmans/cffdrs/html/hffmc.html
"""
from datetime import timedelta
from math import exp, isfinite, sqrt
from statistics import mean

INITIAL_FFMC = 85.0
WARMUP_HOURS = 24
MAX_GAP = timedelta(minutes=5)
COEFFICIENT = 250 * 59.5 / 101


def hourly_ffmc(previous, temp_c, rh, wind_kmh, rain_mm):
    """Advance one hour; unlike daily FFMC, apply all positive rainfall."""
    if not all(isfinite(v) for v in (previous, temp_c, rh, wind_kmh, rain_mm)):
        raise ValueError("FFMC inputs must be finite")
    if not (0 <= previous <= 101 and 0 <= rh <= 100
            and wind_kmh >= 0 and rain_mm >= 0 and -80 <= temp_c <= 60):
        raise ValueError("FFMC input out of range")

    moisture = COEFFICIENT * (101 - previous) / (59.5 + previous)
    if rain_mm > 0:
        extra = 0.0015 * max(0, moisture - 150) ** 2 * sqrt(rain_mm)
        moisture += (42.5 * rain_mm * exp(-100 / (251 - moisture))
                     * (1 - exp(-6.93 / rain_mm)) + extra)
        moisture = min(250, moisture)

    adjustment = 0.18 * (21.1 - temp_c) * (1 - exp(-0.115 * rh))
    drying_eq = 0.942 * rh ** 0.679 + 11 * exp((rh - 100) / 10) + adjustment
    wetting_eq = 0.618 * rh ** 0.753 + 10 * exp((rh - 100) / 10) + adjustment

    def approach(equilibrium, humidity_fraction):
        rate = (0.424 * (1 - humidity_fraction ** 1.7)
                + 0.0694 * sqrt(wind_kmh) * (1 - humidity_fraction ** 8))
        rate *= 0.0579 * exp(0.0365 * temp_c)
        return equilibrium + (moisture - equilibrium) * 10 ** (-rate)

    if moisture > drying_eq:
        moisture = approach(drying_eq, rh / 100)
    elif moisture < wetting_eq:
        moisture = approach(wetting_eq, (100 - rh) / 100)
    moisture = min(250, max(0, moisture))
    return min(101, max(0, 59.5 * (250 - moisture) / (COEFFICIENT + moisture)))


def covered(times, start, end):
    """Require valid samples at both edges and no gaps over five minutes."""
    return bool(times and abs(times[0] - start) <= MAX_GAP
                and end - times[-1] <= MAX_GAP
                and all(b - a <= MAX_GAP for a, b in zip(times, times[1:])))


def weather_inputs(rows, start, end):
    """Return hourly mean station temperature, RH and sustained wind in SI units."""
    valid = [(t, f, rh, mph) for t, f, rh, mph in rows
             if all(v is not None and isfinite(v) for v in (f, rh, mph))
             and -112 <= f <= 140 and 0 <= rh <= 100 and mph >= 0]
    if not covered([r[0] for r in valid], start, end):
        return None
    return ((mean(r[1] for r in valid) - 32) * 5 / 9,
            mean(r[2] for r in valid), mean(r[3] for r in valid) * 1.609344)


def rain_total(rows, start, end):
    """Use one gauge's cumulative yearly counter, including a start baseline.

    Reject counter resets rather than invent rainfall. A zero delta is valid.
    """
    if not rows or rows[0][0] > start:
        return None
    if not covered([r[0] for r in rows], start, end):
        return None
    values = [r[1] for r in rows]
    if any(v is None or not isfinite(v) or v < 0 for v in values):
        return None
    if any(b < a for a, b in zip(values, values[1:])):
        return None
    return (values[-1] - values[0]) * 25.4


def preferred_rain(by_source, start, end):
    for source in ("wh40", "ws90"):
        total = rain_total(by_source.get(source, []), start, end)
        if total is not None:
            return total, source
    return None, None


def advance(previous, consecutive, weather, rain_mm):
    """Break the state chain on missing inputs; warm up after reseeding."""
    if weather is None or rain_mm is None:
        return None, 0
    return hourly_ffmc(INITIAL_FFMC if previous is None else previous,
                       *weather, rain_mm), min(WARMUP_HOURS, consecutive + 1)
