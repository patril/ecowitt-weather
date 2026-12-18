"""Compute local drought status; optional one-time, explicit baseline import."""
import argparse
import csv
from datetime import date, datetime, time, timedelta
import json
from math import isfinite
import os
import sys
from zoneinfo import ZoneInfo

from drought import (BASELINE_START, BASELINE_END, WINDOWS, accumulated, category,
                     daily_et0, dates, percentile, preferred_daily_rain,
                     reference_values, validate_baseline)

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
    return rain - et0 if rain is not None and et0 is not None else None


def run(conn, config, rebuild=False, baseline=None, source=None, now=None):
    tz = ZoneInfo(config[3] if config else os.getenv("STATION_TIMEZONE", "America/New_York"))
    yesterday = (now or datetime.now(tz)).astimezone(tz).date() - timedelta(days=1)
    first = yesterday - timedelta(days=max(WINDOWS) - 1)
    key = config[0] if config else None
    ranks = [None, None]
    processed = 0
    with conn.cursor() as cur:
        cur.execute("SELECT pg_try_advisory_xact_lock(%s)", (LOCK_ID,))
        if not cur.fetchone()[0]:
            if baseline is not None or rebuild:
                raise RuntimeError("Drought job is running; retry shortly")
            return 0
        if config:
            if baseline is not None:
                replace_baseline(cur, key, baseline, source)
            cur.execute("""SELECT observation_date, rainfall_mm - et0_mm
                           FROM daily_water_balance WHERE station_key = %s
                           AND observation_date BETWEEN %s AND %s""", (key, first, yesterday))
            local = dict(cur.fetchall())
            for day in dates(first, yesterday):
                # Cache older days including known gaps; retry the most recent
                # day if incomplete. --rebuild replays corrected old records.
                if rebuild or day not in local or (day == yesterday and local[day] is None):
                    local[day] = calculate_day(cur, config, day)
                    processed += 1
            cur.execute("""SELECT observation_date, precipitation_mm - et0_mm
                           FROM drought_climatology WHERE station_key = %s""", (key,))
            reference = dict(cur.fetchall())
            ranks = [percentile(accumulated(local, yesterday, w),
                                reference_values(reference, yesterday, w)) for w in WINDOWS]
        cur.execute("""INSERT INTO drought_status
                       (singleton, station_key, observation_date, percentile_30,
                        percentile_90, category_30, category_90)
                       VALUES (TRUE, %s, %s, %s, %s, %s, %s)
                       ON CONFLICT (singleton) DO UPDATE SET
                       station_key = EXCLUDED.station_key, observation_date = EXCLUDED.observation_date,
                       percentile_30 = EXCLUDED.percentile_30, percentile_90 = EXCLUDED.percentile_90,
                       category_30 = EXCLUDED.category_30, category_90 = EXCLUDED.category_90,
                       calculated_at = NOW()""",
                    (key, yesterday, *ranks, *(category(r) for r in ranks)))
    return processed


def main():
    import psycopg

    parser = argparse.ArgumentParser(description=__doc__)
    imports = parser.add_mutually_exclusive_group()
    imports.add_argument("--fetch-climatology", action="store_true",
                         help="One-time ERA5 baseline download via Open-Meteo")
    imports.add_argument("--import-climatology", metavar="CSV",
                         help="Import local mm/day baseline CSV (use - for stdin)")
    parser.add_argument("--source", default="user CSV", help="Provenance of CSV baseline")
    parser.add_argument("--rebuild", action="store_true", help="Recalculate the last 90 completed days")
    args = parser.parse_args()
    config = station_config()
    baseline, source = None, None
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
        count = run(conn, config, args.rebuild, baseline, source)
    if count or baseline is not None:
        print(f"Drought: processed {count} station days; baseline import={baseline is not None}", flush=True)


if __name__ == "__main__":
    main()
