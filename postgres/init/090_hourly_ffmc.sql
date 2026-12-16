CREATE TABLE IF NOT EXISTS hourly_ffmc (
    hour_end TIMESTAMPTZ PRIMARY KEY,
    ffmc DOUBLE PRECISION CHECK (ffmc BETWEEN 0 AND 101),
    temperature_c DOUBLE PRECISION,
    humidity_pct DOUBLE PRECISION,
    wind_kmh DOUBLE PRECISION,
    rainfall_mm DOUBLE PRECISION CHECK (rainfall_mm >= 0),
    rain_source TEXT CHECK (rain_source IN ('wh40', 'ws90')),
    consecutive_hours INTEGER NOT NULL CHECK (consecutive_hours BETWEEN 0 AND 24),
    calculated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
