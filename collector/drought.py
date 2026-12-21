"""Daily FAO-56 reference ET and a nonparametric climatic water-balance percentile.

All water depths are mm, temperatures Celsius, radiation MJ/m²/day,
wind m/s and pressure kPa after converting the raw station observations.
"""
from datetime import date, datetime, time, timedelta, timezone
from math import acos, cos, exp, isfinite, log, pi, sin, tan

BASELINE_START = date(1990, 10, 4)  # 89 days before 1991-01-01
BASELINE_END = date(2020, 12, 31)
REFERENCE_YEARS = range(1991, 2021)
WINDOWS = (30, 90)
MIN_LOCAL_PERCENT = 95
ARCHIVE_DELAY_DAYS = 7
HOUR = timedelta(hours=1)
EDGE_GAP = timedelta(minutes=5)
WEATHER_GAP = timedelta(minutes=30)
RAIN_GAP = timedelta(hours=2)


def dates(start, end):
    """Inclusive series; never silently skip a calendar day."""
    return (start + timedelta(days=i) for i in range((end - start).days + 1))


def saturation_pressure(t):
    return 0.6108 * exp(17.27 * t / (t + 237.3))


def extraterrestrial_radiation(day, latitude):
    # FAO-56 Eq. 21, including polar day/night.
    j = day.timetuple().tm_yday
    phi = latitude * pi / 180
    delta = 0.409 * sin(2 * pi * j / 365 - 1.39)
    dr = 1 + 0.033 * cos(2 * pi * j / 365)
    ws = acos(max(-1.0, min(1.0, -tan(phi) * tan(delta))))
    return max(0.0, 24 * 60 / pi * 0.0820 * dr *
               (ws * sin(phi) * sin(delta) + cos(phi) * cos(delta) * sin(ws)))


def penman_monteith(day, latitude, elevation, wind_height, tmin, tmax,
                     ea, wind, pressure, solar):
    """FAO-56 daily grass-reference ET (Eq. 6, 11–40); G=0."""
    temperature = (tmin + tmax) / 2
    es = (saturation_pressure(tmin) + saturation_pressure(tmax)) / 2
    slope = 4098 * saturation_pressure(temperature) / (temperature + 237.3) ** 2
    gamma = 0.000665 * pressure
    u2 = wind * 4.87 / log(67.8 * wind_height - 5.42)
    rso = (0.75 + 2e-5 * elevation) * extraterrestrial_radiation(day, latitude)
    # Bound the empirical cloudiness factor; use its lower limit during polar night.
    relative_solar = max(0.3, min(1.0, solar / rso)) if rso > 0 else 0.3
    longwave = (4.903e-9 * ((tmax + 273.16)**4 + (tmin + 273.16)**4) / 2
                * (0.34 - 0.14 * ea**0.5) * (1.35 * relative_solar - 0.35))
    rn = 0.77 * solar - longwave
    return max(0.0, (0.408 * slope * rn
                     + gamma * 900 / (temperature + 273) * u2 * max(0.0, es - ea))
               / (slope + gamma * (1 + 0.34 * u2)))


def covered(times, start, end, max_gap):
    return (len(times) >= 2 and start <= times[0] <= start + EDGE_GAP
            and end - EDGE_GAP <= times[-1] < end
            and all(timedelta(0) < b - a <= max_gap for a, b in zip(times, times[1:])))


def daily_et0(rows, start, end, day, latitude, elevation, wind_height):
    """Integrate valid station weather over a complete local day (UTC timestamps)."""
    samples = []
    for t, fahrenheit, rh, mph, inhg, irradiance in rows:
        if not all(v is not None and isfinite(v) for v in
                   (fahrenheit, rh, mph, inhg, irradiance)):
            continue
        c = (fahrenheit - 32) * 5 / 9
        pressure = inhg * 3.386389
        if not (-80 <= c <= 60 and 0 <= rh <= 100 and 0 <= mph <= 250
                and 20 <= pressure <= 110 and 0 <= irradiance <= 1600):
            continue
        samples.append((t.astimezone(timezone.utc), c, saturation_pressure(c) * rh / 100,
                        mph * 0.44704, pressure, irradiance))
    start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
    if not covered([s[0] for s in samples], start, end, WEATHER_GAP):
        return None
    # Trapezoidal integration, with the very short boundary gaps held constant.
    padded = [(start, *samples[0][1:]), *samples, (end, *samples[-1][1:])]
    integrated = [0.0] * 4
    for a, b in zip(padded, padded[1:]):
        seconds = (b[0] - a[0]).total_seconds()
        for i in range(4):
            integrated[i] += (a[i + 2] + b[i + 2]) * seconds / 2
    duration = (end - start).total_seconds()
    ea, wind, pressure = (i / duration for i in integrated[:3])
    # The daily equation assumes a 24-hour day. Normalize solar to that
    # duration and scale the estimate back on 23/25-hour DST days.
    solar = integrated[3] / 1e6 * 86400 / duration
    return penman_monteith(day, latitude, elevation, wind_height,
                           min(s[1] for s in samples), max(s[1] for s in samples),
                           ea, wind, pressure, solar) * duration / 86400


def preferred_daily_rain(by_source, start, end):
    """Use one gauge's station-local daily accumulation, not summed counters."""
    start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
    for source in ("wh40", "ws90"):
        rows = [(t.astimezone(timezone.utc), v) for t, v in by_source.get(source, [])
                if v is not None and isfinite(v) and v >= 0]
        if not covered([t for t, _ in rows], start, end, RAIN_GAP):
            continue
        values = [v for _, v in rows]
        if any(b < a for a, b in zip(values, values[1:])):
            continue  # do not assume a mid-day reset means no rainfall
        return values[-1] * 25.4, source
    return None, None


def accumulated(balance, end, window):
    vals = [balance.get(d) for d in dates(end - timedelta(days=window - 1), end)]
    return sum(vals) if all(v is not None and isfinite(v) for v in vals) else None



def valid_depth(value):
    return isinstance(value, (int, float)) and isfinite(value) and value >= 0


def observed_day(values):
    """A fully measured day needs both valid precipitation and reference ET."""
    return all(valid_depth(v) for v in values)


def station_coverage(local, end, window):
    valid = sum(observed_day(local.get(d, (None, None)))
                for d in dates(end - timedelta(days=window - 1), end))
    return valid * 100 >= window * MIN_LOCAL_PERCENT


def effective_day(local, archive):
    """Prefer measured values independently; a measured zero is not missing."""
    return tuple(a if valid_depth(a) else b if valid_depth(b) else None
                 for a, b in zip(local, archive))


def repaired_window(local, archive, end, window):
    """Return (water balance, estimated-day count), or (None, None).

    Require >=95% fully observed days AND a usable pair of inputs for every
    day; no partial-window normalization or zero-filling.
    """
    if not station_coverage(local, end, window):
        return None, None
    total, estimated = 0.0, 0
    for d in dates(end - timedelta(days=window - 1), end):
        measured = local.get(d, (None, None))
        rain, et0 = effective_day(measured, archive.get(d, (None, None)))
        if rain is None or et0 is None:
            return None, None
        total += rain - et0
        estimated += not observed_day(measured)
    return total, estimated


def eligible_gap_dates(local, archive, end):
    """Only repair gaps in windows that meet the measured-coverage threshold."""
    cutoff = end + timedelta(days=1 - ARCHIVE_DELAY_DAYS)
    result = set()
    for window in WINDOWS:
        if station_coverage(local, end, window):
            for d in dates(end - timedelta(days=window - 1), min(end, cutoff)):
                measured = local.get(d, (None, None))
                if not observed_day(effective_day(measured, archive.get(d, (None, None)))):
                    result.add(d)
    return sorted(result)


def aggregate_archive_day(hourly, day, zone):
    """Aggregate preceding-hour ERA5 amounts to a station-local calendar day.

    UTC timestamps preserve historical DST. For a fractional-hour timezone,
    prorate the two boundary intervals; require continuous valid coverage
    separately for each variable.
    """
    start = datetime.combine(day, time.min, tzinfo=zone).astimezone(timezone.utc)
    end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=zone).astimezone(timezone.utc)
    if end <= start:
        return None, None
    hour_end = start.replace(minute=0, second=0, microsecond=0) + HOUR
    sums = [0.0, 0.0]
    complete = [True, True]
    while hour_end - HOUR < end:
        overlap = min(hour_end, end) - max(hour_end - HOUR, start)
        fraction = overlap.total_seconds() / 3600
        for i, v in enumerate(hourly.get(hour_end, (None, None))):
            if valid_depth(v):
                sums[i] += v * fraction
            else:
                complete[i] = False
        hour_end += HOUR
    return tuple(v if ok else None for v, ok in zip(sums, complete))

def reference_values(baseline, end, window):
    # Match month/day, including leap day (use Feb 28 in non-leap years).
    result = []
    for year in REFERENCE_YEARS:
        try:
            match = date(year, end.month, end.day)
        except ValueError:  # February 29 in a non-leap reference year
            match = date(year, 2, 28)
        value = accumulated(baseline, match, window)
        if value is not None:
            result.append(value)
    return result


def percentile(value, reference):
    """Smoothed empirical lower-tail rank; ties receive their midpoint."""
    if value is None or len(reference) < len(REFERENCE_YEARS):
        return None
    less = sum(v < value for v in reference)
    tied = sum(v == value for v in reference)
    return 100 * (less + tied / 2 + 0.5) / (len(reference) + 1)


def category(rank):
    """USDM example percentile thresholds, not an official USDM assessment."""
    if rank is None:
        return None
    for limit, code in ((2, "D4"), (5, "D3"), (10, "D2"), (20, "D1"), (30, "D0")):
        if rank <= limit:
            return code
    return "None"


def validate_baseline(rows):
    """Reject truncated, duplicate or invalid imports before replacing the baseline."""
    result = {}
    for day, rain, et0 in rows:
        if day in result or not all(v is not None and isfinite(v) and v >= 0 for v in (rain, et0)):
            raise ValueError(f"Duplicate or invalid climate data on {day}")
        result[day] = (rain, et0)
    if set(result) != set(dates(BASELINE_START, BASELINE_END)):
        raise ValueError(f"Baseline must contain every date {BASELINE_START} through {BASELINE_END}")
    return result
