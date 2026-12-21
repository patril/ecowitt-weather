-- Modeled gap repairs are never written to the station observation tables.
CREATE TABLE IF NOT EXISTS drought_gap_fill (
    station_key TEXT NOT NULL,
    observation_date DATE NOT NULL,
    precipitation_mm DOUBLE PRECISION CHECK (precipitation_mm >= 0),
    et0_mm DOUBLE PRECISION CHECK (et0_mm >= 0),
    source TEXT NOT NULL,
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (station_key, observation_date),
    CHECK (precipitation_mm IS NOT NULL OR et0_mm IS NOT NULL)
);

ALTER TABLE drought_status
    ADD COLUMN IF NOT EXISTS estimated_days_30 SMALLINT
        CHECK (estimated_days_30 BETWEEN 0 AND 1),
    ADD COLUMN IF NOT EXISTS estimated_days_90 SMALLINT
        CHECK (estimated_days_90 BETWEEN 0 AND 4);
