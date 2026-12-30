import os
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

os.environ.setdefault("DATABASE_URL", "postgresql://unused")

from daily_weather_job import calculate_and_upsert


class DailyWeatherJobTests(unittest.TestCase):
    def test_summary_query_binds_all_day_bounds_and_dates(self):
        observation_date = date(2026, 12, 26)
        start = datetime(2026, 12, 26, 5, tzinfo=timezone.utc)
        end = start + timedelta(days=1)

        with patch("daily_weather_job.station_day_bounds", return_value=(start, end)), patch(
            "daily_weather_job.psycopg.connect"
        ) as connect:
            conn = connect.return_value.__enter__.return_value
            cur = conn.cursor.return_value.__enter__.return_value

            calculate_and_upsert(observation_date)

            cur.execute.assert_called_once()
            sql, params = cur.execute.call_args.args
            self.assertEqual(sql.count("%s"), len(params))
            self.assertEqual(params, (start, end) * 5 + (observation_date, observation_date))
            conn.commit.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
