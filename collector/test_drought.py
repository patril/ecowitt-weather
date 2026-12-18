import io
import os
import unittest
from datetime import date, datetime, timedelta, timezone
from math import exp
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

from drought import (BASELINE_START, BASELINE_END, accumulated, category, daily_et0,
                     dates, extraterrestrial_radiation, percentile, penman_monteith,
                     preferred_daily_rain, reference_values, validate_baseline)
from drought_job import fetch_baseline, read_baseline_csv, run, station_config


class EvapotranspirationTests(unittest.TestCase):
    def test_fao56_example_18(self):
        # FAO-56 Chapter 4, Uccle (Belgium), 6 July, 100 m elevation.
        et0 = penman_monteith(date(2025, 7, 6), 50.8, 100, 10,
                               12.3, 21.5, 1.409, 2.78, 100.1, 22.07)
        self.assertAlmostEqual(et0, 3.88, delta=0.03)

    def test_polar_radiation_is_finite(self):
        self.assertEqual(extraterrestrial_radiation(date(2025, 12, 21), 85), 0)
        self.assertGreater(extraterrestrial_radiation(date(2025, 6, 21), 85), 40)
        self.assertGreater(extraterrestrial_radiation(date(2025, 12, 21), -85), 40)

    def day(self, local_date, tz):
        local_start = datetime.combine(local_date, datetime.min.time(), tzinfo=tz)
        local_end = datetime.combine(local_date + timedelta(days=1), datetime.min.time(), tzinfo=tz)
        start, end = local_start.astimezone(timezone.utc), local_end.astimezone(timezone.utc)
        rows = [(start + timedelta(minutes=i), 77, 50, 5, 29.92, 180)
                for i in range(0, int((end - start).total_seconds() / 60), 5)]
        return start, end, rows

    def test_daily_weather_conversion_and_integration(self):
        d = date(2026, 6, 1)
        start, end, rows = self.day(d, timezone.utc)
        expected = penman_monteith(d, 25, 0, 2, 25, 25,
                                   0.5 * 0.6108 * exp(17.27 * 25 / (25 + 237.3)),
                                   5 * 0.44704, 29.92 * 3.386389, 180 * 86400 / 1e6)
        self.assertAlmostEqual(daily_et0(rows, start, end, d, 25, 0, 2), expected)

    def test_dst_days_and_missing_weather(self):
        for d, hours in ((date(2026, 3, 8), 23), (date(2026, 11, 1), 25)):
            start, end, rows = self.day(d, ZoneInfo("America/New_York"))
            self.assertEqual((end-start).total_seconds(), hours * 3600)
            self.assertGreater(daily_et0(rows, start, end, d, 40, 0, 2), 0)
            self.assertIsNone(daily_et0(rows[2:], start, end, d, 40, 0, 2))
            self.assertIsNone(daily_et0(rows[:20] + rows[30:], start, end, d, 40, 0, 2))
            self.assertIsNone(daily_et0([], start, end, d, 40, 0, 2))
            invalid = [(t, f, h, w, None, r) for t, f, h, w, _, r in rows]
            self.assertIsNone(daily_et0(invalid, start, end, d, 40, 0, 2))


class RainTests(unittest.TestCase):
    def setUp(self):
        self.start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.end = self.start + timedelta(days=1)

    def rows(self, value):
        return [(self.start + timedelta(minutes=i), value) for i in range(0, 1440, 5)]

    def test_preferred_zero_is_valid_not_fallback(self):
        self.assertEqual(preferred_daily_rain(
            {"wh40": self.rows(0), "ws90": self.rows(1)}, self.start, self.end), (0, "wh40"))

    def test_missing_or_reset_uses_other_gauge(self):
        reset = self.rows(2)
        reset[-1] = reset[-1][0], 0
        for wh40 in ([], reset, self.rows(2)[:-3], self.rows(2)[:5] + self.rows(2)[35:]):
            self.assertEqual(preferred_daily_rain(
                {"wh40": wh40, "ws90": self.rows(1)}, self.start, self.end), (25.4, "ws90"))
        self.assertEqual(preferred_daily_rain({}, self.start, self.end), (None, None))

    def test_counter_not_summed(self):
        rows = [(t, i / (len(self.rows(0)) - 1)) for i, (t, _) in enumerate(self.rows(0))]
        self.assertEqual(preferred_daily_rain({"wh40": rows}, self.start, self.end), (25.4, "wh40"))


class DroughtTests(unittest.TestCase):
    def test_all_category_boundaries(self):
        expected = [(None, None), (0, "D4"), (2, "D4"), (2.01, "D3"),
                    (5, "D3"), (5.01, "D2"), (10, "D2"), (10.01, "D1"),
                    (20, "D1"), (20.01, "D0"), (30, "D0"), (30.01, "None"), (100, "None")]
        for rank, code in expected:
            self.assertEqual(category(rank), code)

    def test_empirical_percentile_and_ties(self):
        ref = list(range(30))
        self.assertEqual(category(percentile(-1, ref)), "D4")
        self.assertEqual(category(percentile(31, ref)), "None")
        self.assertEqual(percentile(4.0, [4.0] * 30), 50)
        self.assertIsNone(percentile(0, ref[:-1]))
        self.assertIsNone(percentile(None, ref))

    def test_window_requires_every_day(self):
        d = date(2026, 1, 1)
        values = {day: -1.0 for day in dates(d - timedelta(days=29), d)}
        self.assertEqual(accumulated(values, d, 30), -30)
        self.assertIsNone(accumulated(values, d, 90))
        values[d] = None
        self.assertIsNone(accumulated(values, d, 30))

    def test_seasonal_comparison_leap_and_year_boundary(self):
        baseline = {d: float(d.month) for d in dates(BASELINE_START, BASELINE_END)}
        for end in (date(2026, 1, 1), date(2024, 2, 29), date(2026, 12, 31)):
            for w in (30, 90):
                refs = reference_values(baseline, end, w)
                self.assertEqual(len(refs), 30)
        self.assertNotEqual(reference_values(baseline, date(2026, 7, 1), 30),
                            reference_values(baseline, date(2026, 1, 1), 30))

    def test_baseline_csv_validates_dates_values_and_duplicates(self):
        rows = [(d, 2.0, 3.0) for d in dates(BASELINE_START, BASELINE_END)]
        valid = validate_baseline(rows)
        self.assertEqual(valid[BASELINE_START], (2.0, 3.0))
        for invalid in (rows[:-1], rows + rows[:1], [(BASELINE_START, float("nan"), 1)]):
            with self.assertRaises(ValueError):
                validate_baseline(invalid)
        stream = io.StringIO("date,precipitation_mm,et0_mm\n" +
                             "\n".join(f"{d},2,3" for d, _, _ in rows))
        self.assertEqual(read_baseline_csv(stream), valid)


class JobTests(unittest.TestCase):
    def test_coordinates_opt_in_and_global_config(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(station_config())
        for lat, lon, tz in ((-33.9, 151.2, "Australia/Sydney"), (0, 0, "UTC")):
            with patch.dict(os.environ, {"STATION_LATITUDE": str(lat),
                            "STATION_LONGITUDE": str(lon), "STATION_TIMEZONE": tz}, clear=True):
                self.assertEqual(station_config()[1:4], (lat, lon, tz))

    @patch("requests.get")
    def test_global_provider_response_and_units(self, get):
        config = ("site", -34, 151, "Australia/Sydney", 35, 3)
        days = list(dates(BASELINE_START, BASELINE_END))
        response = get.return_value
        response.json.return_value = {
            "daily_units": {"precipitation_sum": "mm", "et0_fao_evapotranspiration": "mm"},
            "daily": {"time": [d.isoformat() for d in days],
                      "precipitation_sum": [2.0] * len(days),
                      "et0_fao_evapotranspiration": [3.0] * len(days)},
        }
        self.assertEqual(fetch_baseline(config)[BASELINE_END], (2.0, 3.0))
        params = get.call_args.kwargs["params"]
        self.assertEqual((params["latitude"], params["longitude"], params["timezone"]),
                         (-34, 151, "Australia/Sydney"))
        self.assertEqual(params["models"], "era5")
        response.json.return_value["daily_units"]["precipitation_sum"] = "inch"
        with self.assertRaises(ValueError):
            fetch_baseline(config)

    def test_missing_config_clears_status(self):
        conn = MagicMock()
        cur = conn.cursor.return_value.__enter__.return_value
        cur.fetchone.return_value = (True,)
        self.assertEqual(run(conn, None, now=datetime(2026, 6, 1, 12, tzinfo=timezone.utc)), 0)
        self.assertEqual(cur.execute.call_args.args[1][-4:], (None, None, None, None))

    def test_cached_days_produce_two_current_classifications(self):
        conn = MagicMock()
        cur = conn.cursor.return_value.__enter__.return_value
        cur.fetchone.return_value = (True,)
        current_day = date(2026, 6, 1)
        local = [(d, -3.0) for d in dates(current_day - timedelta(days=90),
                                           current_day - timedelta(days=1))]
        baseline = [(d, -1.0) for d in dates(BASELINE_START, BASELINE_END)]
        cur.fetchall.side_effect = [local, baseline]
        config = ("site", 0, 0, "UTC", 0, 2)
        with patch("drought_job.calculate_day") as calc:
            self.assertEqual(run(conn, config,
                         now=datetime(2026, 6, 1, 12, tzinfo=timezone.utc)), 0)
            calc.assert_not_called()
        self.assertEqual(cur.execute.call_args.args[1][-2:], ("D4", "D4"))

    def test_missing_local_day_affects_only_window_containing_it(self):
        conn = MagicMock()
        cur = conn.cursor.return_value.__enter__.return_value
        cur.fetchone.return_value = (True,)
        current_day = date(2026, 6, 1)
        first = current_day - timedelta(days=90)
        local = [(d, None if d == first else -3.0) for d in dates(first, current_day - timedelta(days=1))]
        baseline = [(d, -1.0) for d in dates(BASELINE_START, BASELINE_END)]
        cur.fetchall.side_effect = [local, baseline]
        config = ("site", 0, 0, "UTC", 0, 2)
        with patch("drought_job.calculate_day") as calc:
            run(conn, config, now=datetime(2026, 6, 1, 12, tzinfo=timezone.utc))
            calc.assert_not_called()
        self.assertEqual(cur.execute.call_args.args[1][-2:], ("D4", None))


if __name__ == "__main__":
    unittest.main()
