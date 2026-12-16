"""Incrementally calculate completed UTC hours; first run backfills stored history."""
import argparse
from datetime import datetime, timedelta, timezone
import os

import psycopg

from ffmc import MAX_GAP, advance, preferred_rain, weather_inputs

HOUR = timedelta(hours=1)
LOCK_ID = 19770850


def hour_floor(value):
    return value.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)


def read_weather(cur, start, end):
    cur.execute("""
        SELECT observed_at, outdoor_temp_f, outdoor_humidity_pct, wind_speed_mph
        FROM weather_observation
        WHERE observed_at >= %s AND observed_at < %s
        ORDER BY observed_at
    """, (start, end))
    return weather_inputs(cur.fetchall(), start, end)


def read_rain(cur, start, end):
    by_source = {}
    for source in ("wh40", "ws90"):
        cur.execute("""
            (SELECT observed_at, yearly_rain_in FROM rain_observation
             WHERE source = %s AND observed_at >= %s AND observed_at <= %s
               AND yearly_rain_in IS NOT NULL
             ORDER BY observed_at DESC LIMIT 1)
            UNION ALL
            (SELECT observed_at, yearly_rain_in FROM rain_observation
             WHERE source = %s AND observed_at > %s AND observed_at <= %s
               AND yearly_rain_in IS NOT NULL)
            ORDER BY observed_at
        """, (source, start - MAX_GAP, start, source, start, end))
        by_source[source] = cur.fetchall()
    return preferred_rain(by_source, start, end)


def run(conn, rebuild=False, now=None):
    # Use a session lock across daily commits to prevent concurrent cron/manual runs.
    # UTC boundaries are unambiguous during station-local DST changes.
    cutoff = hour_floor((now or datetime.now(timezone.utc)) - timedelta(minutes=2))
    with conn.cursor() as cur:
        cur.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_ID,))
        if not cur.fetchone()[0]:
            return 0
        try:
            if rebuild:
                cur.execute("DELETE FROM hourly_ffmc")
            cur.execute("SELECT hour_end, ffmc, consecutive_hours FROM hourly_ffmc ORDER BY hour_end DESC LIMIT 1")
            latest = cur.fetchone()
            if latest:
                start, previous, consecutive = latest
                start = start.astimezone(timezone.utc)
            else:
                cur.execute("SELECT min(observed_at) FROM weather_observation")
                earliest = cur.fetchone()[0]
                if earliest is None:
                    return 0
                start, previous, consecutive = hour_floor(earliest), None, 0
            count = 0
            while start + HOUR <= cutoff:
                end = start + HOUR
                weather = read_weather(cur, start, end)
                rain_mm, source = read_rain(cur, start, end)
                previous, consecutive = advance(previous, consecutive, weather, rain_mm)
                cur.execute("""
                    INSERT INTO hourly_ffmc
                        (hour_end, ffmc, temperature_c, humidity_pct, wind_kmh,
                         rainfall_mm, rain_source, consecutive_hours)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (hour_end) DO UPDATE SET
                        ffmc = EXCLUDED.ffmc, temperature_c = EXCLUDED.temperature_c,
                        humidity_pct = EXCLUDED.humidity_pct, wind_kmh = EXCLUDED.wind_kmh,
                        rainfall_mm = EXCLUDED.rainfall_mm, rain_source = EXCLUDED.rain_source,
                        consecutive_hours = EXCLUDED.consecutive_hours, calculated_at = NOW()
                """, (end, previous, *(weather or (None, None, None)),
                      rain_mm, source, consecutive))
                count += 1
                start = end
                # Bound transaction size during the first historical backfill.
                if count % 24 == 0:
                    conn.commit()
            conn.commit()
            return count
        finally:
            conn.rollback()
            cur.execute("SELECT pg_advisory_unlock(%s)", (LOCK_ID,))
            conn.commit()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rebuild", action="store_true",
                        help="Recompute all FFMC history from retained observations")
    args = parser.parse_args()
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        count = run(conn, args.rebuild)
    if count:
        print(f"FFMC: processed {count} completed hours", flush=True)


if __name__ == "__main__":
    main()
