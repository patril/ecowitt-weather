from datetime import datetime, timedelta, timezone
import unittest

from ffmc import advance, hourly_ffmc, preferred_rain, rain_total, weather_inputs


class HourlyFFMCTest(unittest.TestCase):
    def setUp(self):
        self.start = datetime(2026, 12, 16, 12, tzinfo=timezone.utc)
        self.end = self.start + timedelta(hours=1)

    def rain(self, amount):
        return [(self.start + timedelta(minutes=i), 10 + amount * i / 60)
                for i in range(0, 61, 5)]

    def test_drying_and_wetting(self):
        dry = hourly_ffmc(85, 30, 25, 20, 0)
        self.assertGreater(dry, 85)
        self.assertLess(hourly_ffmc(85, 30, 25, 20, 0.1), dry)
        self.assertLess(hourly_ffmc(85, 30, 25, 20, 5), dry)
        self.assertLess(hourly_ffmc(95, 10, 95, 10, 0), 95)

    def test_saturation_and_limits(self):
        for initial in (0, 85, 101):
            for rain in (0, 100):
                value = hourly_ffmc(initial, 30, 25, 20, rain)
                self.assertTrue(0 <= value <= 101)
        with self.assertRaises(ValueError):
            hourly_ffmc(85, 20, 110, 10, 0)

    def test_prefer_zero_wh40_over_haptic(self):
        total, source = preferred_rain({"wh40": self.rain(0), "ws90": self.rain(1)},
                                       self.start, self.end)
        self.assertEqual((total, source), (0, "wh40"))

    def test_haptic_fallback_and_no_double_counting(self):
        total, source = preferred_rain({"ws90": self.rain(0.1)}, self.start, self.end)
        self.assertEqual(source, "ws90")
        self.assertAlmostEqual(total, 2.54)
        total, source = preferred_rain({"wh40": self.rain(1)[2:], "ws90": self.rain(0.1)},
                                       self.start, self.end)
        self.assertEqual(source, "ws90")
        self.assertAlmostEqual(total, 2.54)

    def test_reset_and_missing_rain(self):
        reset = self.rain(0)
        reset[-1] = (self.end, 0)
        self.assertIsNone(rain_total(reset, self.start, self.end))
        self.assertEqual(preferred_rain({}, self.start, self.end), (None, None))
        self.assertIsNone(rain_total(self.rain(0)[:5], self.start, self.end))

    def test_weather_units_and_gaps(self):
        rows = [(self.start + timedelta(minutes=i), 68, 50, 10)
                for i in range(0, 60, 5)]
        temperature, rh, wind = weather_inputs(rows, self.start, self.end)
        self.assertAlmostEqual(temperature, 20)
        self.assertEqual(rh, 50)
        self.assertAlmostEqual(wind, 16.09344)
        self.assertIsNone(weather_inputs(rows[:3] + rows[5:], self.start, self.end))

    def test_state_restart_and_warmup(self):
        weather = (25, 40, 10)
        previous, hours = advance(None, 0, weather, 0)
        self.assertEqual(hours, 1)
        for _ in range(30):
            previous, hours = advance(previous, hours, weather, 0)
        self.assertEqual(hours, 24)
        self.assertEqual(advance(previous, hours, weather, None), (None, 0))
        self.assertEqual(advance(None, 0, weather, 0),
                         (hourly_ffmc(85, *weather, 0), 1))


if __name__ == "__main__":
    unittest.main()
