"""Compute local drought status; explicit baseline import and optional ERA5 gap repair."""
import argparse
import csv
from datetime import date, datetime, time, timedelta, timezone
import json
from math import isfinite
import os
import sys
from zoneinfo import ZoneInfo

from drought import (BASELINE_START, BASELINE_END, WINDOWS, aggregate_archive_day,
                     category, daily_et0, dates, eligible_gap_dates, observed_day,
                     percentile, preferred_daily_rain, reference_values, repaired_window,
                     validate_baseline)

LOCK_ID = 19770851


def station_config():
    lat = os.getenv("STATION_LATITUDE", "")
    lon = os.getenv("STATION_LONGITUDE", "")
    if not lat or not lon:
        return None
    latitude, longitude = float(lat), float(lon)
    elevation = float(os.getenv("STATION_ELEVATION_M") or 0)
    wind_height = float(os.getenv("STATION_WIND_HEIGHT_M") or 2)
    tz = os.getenv("STATION_TIMEZONE", "America/New_York")
    ZoneInfo(tz)
    if not all(isfinite(v) for v in (latitude, longitude, elevation, wind_height)) or not (
            -90 <= latitude <= 90 and -180 <= longitude <= 180
            and -500 <= elevation <= 9000 and 0.5 <= wind_height <= 100):
        raise ValueError("Invalid station coordinates, elevation, or wind height")
    # A changed site, timezone or ET configuration must not reuse derived data.
    key = json.dumps([latitude, longitude, tz, elevation, wind_height], separators=(",", ":"))
    return key, latitude, longitude, tz, elevation, wind_height


def fetch_baseline(config):
    """Explicit opt-in; coordinates are sent to Open-Meteo only by this command."""
    import requests

    _, lat, lon, tz, elevation, _ = config
    response = requests.get("https://archive-api.open-meteo.com/v1/archive", params={
        "latitude": lat, "longitude": lon, "elevation": elevation,
        "start_date": BASELINE_START.isoformat(), "end_date": BASELINE_END.isoformat(),
        "daily": "precipitation_sum,et0_fao_evapotranspiration",
        "timezone": tz, "models": "era5", "precipitation_unit": "mm",
    }, timeout=(10, 120))
    response.raise_for_status()
    data = response.json()
    units = data["daily_units"]
    if units["precipitation_sum"] != "mm" or units["et0_fao_evapotranspiration"] != "mm":
        raise ValueError("Unexpected climate API units")
    daily = data["daily"]
    return validate_baseline((date.fromisoformat(d), p, e) for d, p, e in
                             zip(daily["time"], daily["precipitation_sum"],
                                 daily["et0_fao_evapotranspiration"], strict=True))



def fetch_gap_days(config, missing_days):
    """Fetch recent modeled precipitation and ET only on explicit request."""
    if not missing_days:
        return {}
    import requests

    _, lat, lon, tz, elevation, _ = config
    zone = ZoneInfo(tz)
    first = datetime.combine(min(missing_days), time.min, tzinfo=zone).astimezone(timezone.utc)
    end = datetime.combine(max(missing_days) + timedelta(days=1), time.min,
                           tzinfo=zone).astimezone(timezone.utc)
    # Request through the UTC date containing the final interval endpoint.
    response = requests.get("https://archive-api.open-meteo.com/v1/archive", params={
        "latitude": lat, "longitude": lon, "elevation": elevation,
        "start_date": first.date().isoformat(), "end_date": end.date().isoformat(),
        "hourly": "precipitation,et0_fao_evapotranspiration",
        "timezone": "GMT", "timeformat": "unixtime", "models": "era5",
        "precipitation_unit": "mm",
    }, timeout=(10, 120))
    response.raise_for_status()
    data = response.json()
    units = data["hourly_units"]
    if (data["utc_offset_seconds"] != 0 or units["time"] != "unixtime"
            or units["precipitation"] != "mm" or units["et0_fao_evapotranspiration"] != "mm"):
        raise ValueError("Unexpected gap-repair API units or timezone")
    hourly = data["hourly"]
    values = {}
    for ts, rain, et0 in zip(hourly["time"], hourly["precipitation"],
                             hourly["et0_fao_evapotranspiration"], strict=True):
        if not isinstance(ts, int) or ts % 3600 != 0:
            raise ValueError("Unexpected archive hour timestamp")
        stamp = datetime.fromtimestamp(ts, timezone.utc)
        if stamp in values:
            raise ValueError("Duplicate archive hour")
        values[stamp] = (rain, et0)
    return {d: aggregate_archive_day(values, d, zone) for d in missing_days}


def store_gap_days(cur, key, repairs, existing):
    """Preserve old valid modeled values if a new response is incomplete."""
    count = 0
    for day, (rain, et0) in repairs.items():
        if rain is None and et0 is None:
            continue
        old_rain, old_et0 = existing.get(day, (None, None))
        values = (rain if rain is not None else old_rain,
                  et0 if et0 is not None else old_et0)
        cur.execute("""INSERT INTO drought_gap_fill
                       (station_key, observation_date, precipitation_mm, et0_mm, source)
                       VALUES (%s, %s, %s, %s, 'Open-Meteo ERA5 hourly')
                       ON CONFLICT (station_key, observation_date) DO UPDATE SET
                       precipitation_mm = EXCLUDED.precipitation_mm,
                       et0_mm = EXCLUDED.et0_mm, source = EXCLUDED.source,
                       fetched_at = NOW()""", (key, day, *values))
        existing[day] = values
        count += 1
    return count

def read_baseline_csv(stream):
    return validate_baseline((date.fromisoformat(row["date"]),
                              float(row["precipitation_mm"]), float(row["et0_mm"]))
                             for row in csv.DictReader(stream))


def replace_baseline(cur, key, values, source):
    cur.execute("DELETE FROM drought_climatology WHERE station_key = %s", (key,))
    # COPY keeps the ~11k-day one-time import efficient on the Pi.
    with cur.copy("""COPY drought_climatology
                    (station_key, observation_date, precipitation_mm, et0_mm, source)
                    FROM STDIN""") as copy:
        for d, (p, e) in values.items():
            copy.write_row((key, d, p, e, source))


def calculate_day(cur, config, day):
    key, lat, _, tz, elevation, wind_height = config
    zone = ZoneInfo(tz)
    start = datetime.combine(day, time.min, tzinfo=zone)
    end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=zone)
    cur.execute("""SELECT observed_at, outdoor_temp_f, outdoor_humidity_pct,
                          wind_speed_mph, absolute_pressure_inhg, solar_w_m2
                   FROM weather_observation WHERE observed_at >= %s AND observed_at < %s
                   ORDER BY observed_at""", (start, end))
    et0 = daily_et0(cur.fetchall(), start, end, day, lat, elevation, wind_height)
    cur.execute("""SELECT source, observed_at, daily_rain_in FROM rain_observation
                   WHERE observed_at >= %s AND observed_at < %s
                   ORDER BY observed_at""", (start, end))
    readings = {"wh40": [], "ws90": []}
    for source, t, rain in cur.fetchall():
        readings[source].append((t, rain))
    rain, source = preferred_daily_rain(readings, start, end)
    cur.execute("""INSERT INTO daily_water_balance
                   (station_key, observation_date, et0_mm, rainfall_mm, rain_source)
                   VALUES (%s, %s, %s, %s, %s)
                   ON CONFLICT (station_key, observation_date) DO UPDATE SET
                   et0_mm = EXCLUDED.et0_mm, rainfall_mm = EXCLUDED.rainfall_mm,
                   rain_source = EXCLUDED.rain_source, calculated_at = NOW()""",
                (key, day, et0, rain, source))
    return rain, et0


def run(conn, config, rebuild=False, baseline=None, source=None, now=None, repair=False):
    tz = ZoneInfo(config[3] if config else os.getenv("STATION_TIMEZONE", "America/New_York"))
    yesterday = (now or datetime.now(tz)).astimezone(tz).date() - timedelta(days=1)
    first = yesterday - timedelta(days=max(WINDOWS) - 1)
    key = config[0] if config else None
    ranks = [None, None]
    estimated = [None, None]
    processed = 0
    with conn.cursor() as cur:
        cur.execute("SELECT pg_try_advisory_xact_lock(%s)", (LOCK_ID,))
        if not cur.fetchone()[0]:
            if baseline is not None or rebuild or repair:
                raise RuntimeError("Drought job is running; retry shortly")
            return 0
        if config:
            if baseline is not None:
                replace_baseline(cur, key, baseline, source)
            cur.execute("""SELECT observation_date, rainfall_mm, et0_mm
                           FROM daily_water_balance WHERE station_key = %s
                           AND observation_date BETWEEN %s AND %s""", (key, first, yesterday))
            local = {d: (rain, et0) for d, rain, et0 in cur.fetchall()}
            for day in dates(first, yesterday):
                # Cache older gaps; explicit repair rechecks incomplete days
                # against retained raw data before requesting modeled values.
                if (rebuild or day not in local
                        or ((day == yesterday or repair) and not observed_day(local[day]))):
                    local[day] = calculate_day(cur, config, day)
                    processed += 1
            cur.execute("""SELECT observation_date, precipitation_mm, et0_mm
                           FROM drought_gap_fill WHERE station_key = %s
                           AND observation_date BETWEEN %s AND %s""", (key, first, yesterday))
            archive = {d: (rain, et0) for d, rain, et0 in cur.fetchall()}
            if repair:
                gaps = eligible_gap_dates(local, archive, yesterday)
                if gaps:
                    print(f"Drought: requesting ERA5 estimates for {', '.join(map(str, gaps))}", flush=True)
                    count = store_gap_days(cur, key, fetch_gap_days(config, gaps), archive)
                    print(f"Drought: stored {count} modeled days of {len(gaps)} requested", flush=True)
                else:
                    print("Drought: no unrepaired gaps eligible for ERA5 repair "
                          "(requires >=95% station coverage; dates at least 7 days old)", flush=True)
            cur.execute("""SELECT observation_date, precipitation_mm - et0_mm
                           FROM drought_climatology WHERE station_key = %s""", (key,))
            reference = dict(cur.fetchall())
            for i, window in enumerate(WINDOWS):
                balance, count = repaired_window(local, archive, yesterday, window)
                ranks[i] = percentile(balance, reference_values(reference, yesterday, window))
                estimated[i] = count if ranks[i] is not None else None
        cur.execute("""INSERT INTO drought_status
                       (singleton, station_key, observation_date, percentile_30,
                        percentile_90, estimated_days_30, estimated_days_90, category_30, category_90)
                       VALUES (TRUE, %s, %s, %s, %s, %s, %s, %s, %s)
                       ON CONFLICT (singleton) DO UPDATE SET
                       station_key = EXCLUDED.station_key, observation_date = EXCLUDED.observation_date,
                       percentile_30 = EXCLUDED.percentile_30, percentile_90 = EXCLUDED.percentile_90,
                       estimated_days_30 = EXCLUDED.estimated_days_30,
                       estimated_days_90 = EXCLUDED.estimated_days_90,
                       category_30 = EXCLUDED.category_30, category_90 = EXCLUDED.category_90,
                       calculated_at = NOW()""",
                    (key, yesterday, *ranks, *estimated, *(category(r) for r in ranks)))
    return processed


def main():
    import psycopg

    parser = argparse.ArgumentParser(description=__doc__)
    imports = parser.add_mutually_exclusive_group()
    imports.add_argument("--fetch-climatology", action="store_true",
                         help="One-time ERA5 baseline download via Open-Meteo")
    imports.add_argument("--import-climatology", metavar="CSV",
                         help="Import local mm/day baseline CSV (use - for stdin)")
    imports.add_argument("--repair-gaps", action="store_true",
                         help="Explicitly fetch ERA5 estimates for eligible missing station days")
    parser.add_argument("--source", default="user CSV", help="Provenance of CSV baseline")
    parser.add_argument("--rebuild", action="store_true", help="Recalculate the last 90 completed days")
    args = parser.parse_args()
    config = station_config()
    baseline, source = None, None
    if args.repair_gaps and not config:
        parser.error("Set STATION_LATITUDE and STATION_LONGITUDE before repairing gaps")
    if args.fetch_climatology or args.import_climatology:
        if not config:
            parser.error("Set STATION_LATITUDE and STATION_LONGITUDE before importing climatology")
        if args.fetch_climatology:
            baseline, source = fetch_baseline(config), "Open-Meteo ERA5"
        elif args.import_climatology == "-":
            baseline, source = read_baseline_csv(sys.stdin), args.source
        else:
            with open(args.import_climatology, newline="", encoding="utf-8") as stream:
                baseline, source = read_baseline_csv(stream), args.source
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        count = run(conn, config, args.rebuild, baseline, source, repair=args.repair_gaps)
    if count or baseline is not None:
        print(f"Drought: processed {count} station days; baseline import={baseline is not None}", flush=True)


if __name__ == "__main__":
    main()
