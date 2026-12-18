-- Daily local station water balance and separately sourced climate reference.
CREATE TABLE IF NOT EXISTS daily_water_balance (
    station_key TEXT NOT NULL,
    observation_date DATE NOT NULL,
    et0_mm DOUBLE PRECISION,
    rainfall_mm DOUBLE PRECISION,
    rain_source TEXT CHECK (rain_source IN ('wh40', 'ws90')),
    calculated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (station_key, observation_date),
    CHECK (et0_mm >= 0),
    CHECK (rainfall_mm >= 0)
);

CREATE TABLE IF NOT EXISTS drought_climatology (
    station_key TEXT NOT NULL,
    observation_date DATE NOT NULL,
    precipitation_mm DOUBLE PRECISION NOT NULL CHECK (precipitation_mm >= 0),
    et0_mm DOUBLE PRECISION NOT NULL CHECK (et0_mm >= 0),
    source TEXT NOT NULL,
    PRIMARY KEY (station_key, observation_date)
);

CREATE TABLE IF NOT EXISTS drought_status (
    singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (singleton),
    station_key TEXT,
    observation_date DATE NOT NULL,
    percentile_30 DOUBLE PRECISION CHECK (percentile_30 BETWEEN 0 AND 100),
    percentile_90 DOUBLE PRECISION CHECK (percentile_90 BETWEEN 0 AND 100),
    category_30 TEXT CHECK (category_30 IN ('None','D0','D1','D2','D3','D4')),
    category_90 TEXT CHECK (category_90 IN ('None','D0','D1','D2','D3','D4')),
    calculated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
