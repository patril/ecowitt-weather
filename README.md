# Ecowitt Weather Stack

A small Raspberry Pi weather-data stack for the Ecowitt GW3000:

- Raspberry Pi OS + Docker on the **microSD card**
- PostgreSQL and Grafana persistent data on a **USB/thumb drive**
- Python collector polling the GW3000 local HTTP API
- Mock GW3000 service for off-network development
- Grafana automatically provisioned with PostgreSQL as its default datasource
- Source-controlled Grafana weather dashboard provisioned automatically at startup
- nginx reverse proxy publishing the dashboard at `http://weather.local/`
- Daily solar-energy integration from stored irradiance observations
- Real-time solar sky-condition estimation from station coordinates and irradiance
- Pushover notifications for nearby WH57 lightning strikes
- Containerized cron scheduler for daily solar-energy calculations

## Dashboard screenshots

The Grafana dashboards provide live weather conditions, daily solar-energy measurements, historical station records, and a dedicated kiosk view. Screenshots can be added to `docs/images/` using the filenames below.

### Current Conditions

![Current Conditions dashboard](docs/images/current-conditions.png)

### Weather Kiosk

![Weather Kiosk dashboard](docs/images/weather-kiosk.png)

### Station Records

![Station Records dashboard](docs/images/station-records.png)

### Daily Solar Energy

![Daily Solar Energy dashboard](docs/images/daily-solar-energy.png)

## Hardware/storage layout

```text
Raspberry Pi 4 Model B (2 GB)
├── microSD
│   ├── Raspberry Pi OS 64-bit
│   ├── Docker / Compose
│   └── this project
│
└── USB 3 thumb drive (ext4)
    └── /mnt/weather-data
        ├── postgres/
        └── grafana/
```

The Compose project uses bind mounts rather than Docker named volumes. The `scripts/start.sh`
wrapper refuses to start if `/mnt/weather-data` is not actually mounted, preventing a failed
USB mount from silently putting PostgreSQL data onto the microSD card.

The initial target is a Raspberry Pi 4 Model B with 2 GB RAM. PostgreSQL is configured with a modest
64 MB `shared_buffers` setting. This is enough for the expected weather workload, and the persistent
storage is independent of the Pi so the computer can be replaced later without redesigning the stack.

## Laptop development

On a development machine, use a normal local directory for persistent data rather than pretending
that the Pi's USB mount exists:

```text
DATA_ROOT=./data
USE_MOCK_GW3000=true
STATION_TIMEZONE=America/New_York
STATION_LATITUDE=YOUR_LATITUDE
STATION_LONGITUDE=YOUR_LONGITUDE
```

The station coordinates are used for solar geometry, clear-sky irradiance and the optional drought
calculations described below. They are not hard-coded in the application.
If they are omitted, the dashboard reports the sky condition as `Unavailable` and drought as `No Data`.

Prepare the bind-mounted directories:

```bash
./scripts/setup-data.sh
```

Then start the stack:

```bash
docker compose up -d --build
```

The mock GW3000 is published at:

```bash
curl http://localhost:8081/get_livedata_info
```

Grafana is served through nginx on host port 80. The production hostname is `weather.local`.
For local development, add a temporary hosts-file entry for `weather.local` pointing at the development machine if needed.

When testing against the physical gateway while on the home LAN, set:

```text
USE_MOCK_GW3000=false
ECOWITT_REAL_URL=http://192.168.4.131/get_livedata_info
```

The GW3000 address should remain reserved in Eero.

## Raspberry Pi deployment

The Pi deployment is intentionally straightforward: the microSD contains replaceable software;
the USB drive contains the persistent database and Grafana state.

### 1. Install Raspberry Pi OS

Use **64-bit Raspberry Pi OS Lite** on the microSD card. The Pi is a headless server, so the desktop
environment is unnecessary. Enable SSH during imaging if you want to administer it remotely.

After the first boot:

```bash
sudo apt update
sudo apt full-upgrade -y
sudo reboot
```

Set the Pi hostname so mDNS advertises it as `weather.local`:

```bash
sudo hostnamectl set-hostname weather
sudo reboot
```

Verify after reboot:

```bash
hostname
systemctl status avahi-daemon
```

Set and verify the station timezone:

```bash
sudo timedatectl set-timezone America/New_York
timedatectl
```

### 2. Install Docker Engine and Compose

Use Docker Engine with the Compose plugin rather than the Snap package. For 64-bit Raspberry Pi OS,
Docker's supported Debian `arm64` installation is appropriate. Follow Docker's current Debian
installation instructions, then verify:

```bash
docker --version
docker compose version
sudo systemctl status docker
```

Enable Docker to start automatically whenever the Pi boots:

```bash
sudo systemctl enable --now docker
```

Verify both the boot setting and current state:

```bash
systemctl is-enabled docker
systemctl is-active docker
```

Both commands should report success (`enabled` and `active`).

If you choose to run Docker without `sudo`, add your user to the `docker` group and log out/back in:

```bash
sudo usermod -aG docker "$USER"
```

> Membership in the `docker` group effectively grants root-level control of the host. On this
> dedicated Pi that is a deliberate administrative choice.

### 3. Clone the project

For example:

```bash
cd ~
git clone https://github.com/patril/ecowitt-weather.git
cd ecowitt-weather
```

### 4. Mount the USB data drive permanently

Format the intended USB drive as ext4, then find its UUID:

```bash
lsblk -f
```

Create the mount point:

```bash
sudo mkdir -p /mnt/weather-data
```

Add an `/etc/fstab` entry using the drive's actual UUID:

```text
UUID=YOUR-USB-UUID /mnt/weather-data ext4 defaults,noatime,nofail,x-systemd.device-timeout=10 0 2
```

Then verify the mount:

```bash
sudo mount -a
findmnt /mnt/weather-data
```

`findmnt` should show the USB device as the source for `/mnt/weather-data`.

`nofail` lets the Pi itself boot if the USB drive is absent. The supplied `scripts/start.sh` still
refuses to launch the weather stack until `/mnt/weather-data` is really mounted.

### 5. Configure `.env` for the Pi

Create `.env` in the project directory. At minimum configure the data root, passwords, station URL,
timezone, and station coordinates:

```text
DATA_ROOT=/mnt/weather-data
POSTGRES_DB=weather
POSTGRES_USER=weather
POSTGRES_PASSWORD=CHOOSE_A_PASSWORD
GRAFANA_ADMIN_USER=admin
GRAFANA_ADMIN_PASSWORD=CHOOSE_A_DIFFERENT_PASSWORD
USE_MOCK_GW3000=false
ECOWITT_REAL_URL=http://192.168.4.131/get_livedata_info
STATION_TIMEZONE=America/New_York
STATION_LATITUDE=YOUR_LATITUDE
STATION_LONGITUDE=YOUR_LONGITUDE
POLL_SECONDS=30
DAILY_ENERGY_MAX_GAP_SECONDS=300
PUSHOVER_USER_KEY=YOUR_PUSHOVER_USER_KEY
PUSHOVER_API_TOKEN=YOUR_PUSHOVER_APPLICATION_API_TOKEN
LIGHTNING_ALERT_RADIUS_MILES=10
```

Use decimal degrees for the coordinates; west longitudes and south latitudes are negative. Do not
commit `.env`.

For Pushover, `PUSHOVER_USER_KEY` is the user key shown on your Pushover account dashboard.
Register an application in Pushover and put its API token in `PUSHOVER_API_TOKEN`. If either
credential is omitted, lightning notifications are disabled. `LIGHTNING_ALERT_RADIUS_MILES`
defaults to 10 miles when omitted.

Nearby lightning notifications use the title `Nearby Lightning` and the message
`Lightning struck within {distance} miles.`. They use normal Pushover priority and do not override
your Pushover default notification sound. Notifications are limited to one every five minutes.
The collector also remembers the most recently seen strike so the GW3000's repeated report of one
strike does not generate duplicate alerts. Both pieces of alert state are intentionally in memory
and reset when the collector container restarts.

### 6. Prepare the persistent directories

After the USB drive is mounted:

```bash
./scripts/prepare-usb.sh
```

This creates the PostgreSQL and Grafana directories with the ownership expected by their containers.

### 7. Start the stack

Use the guarded start script:

```bash
./scripts/start.sh
```

Then verify all services:

```bash
docker compose ps
```

You should see PostgreSQL, the collector, Grafana, nginx, the mock service, and the daily-energy scheduler.
The mock remains running but is ignored when `USE_MOCK_GW3000=false`.

All long-running services in `docker-compose.yml` use `restart: unless-stopped`. Once the stack has
been created by `./scripts/start.sh`, Docker remembers the containers and automatically restarts them
when the Docker daemon starts after a Pi reboot. There is no separate systemd unit or boot-time
`docker compose up` command required for the Compose project.

This also means an intentional `docker stop` is respected. To remove the containers entirely, use
`docker compose down`; after that, run `./scripts/start.sh` again to recreate the project before
expecting it to return on later reboots.

Test the complete boot path once after initial setup:

```bash
sudo reboot
```

After reconnecting to the Pi:

```bash
systemctl is-active docker
docker compose ps
```

Docker should be active and the weather services should be running without manually starting Compose.

Useful logs:

```bash
docker compose logs -f collector
docker compose logs -f daily-energy-scheduler
docker compose logs -f nginx
```

Browse to:

```text
http://weather.local/
```

nginx is the only dashboard-facing service published to the LAN. Grafana listens on port 3000 only
inside the private Compose network, and PostgreSQL is also intentionally **not exposed to the LAN**.

### 8. First database initialization vs. later upgrades

On a brand-new USB data directory, PostgreSQL automatically runs the SQL files under
`postgres/init/` when it initializes the database.

When updating an existing installation after pulling a version that adds a schema migration, run:

```bash
bash scripts/run-migrations.sh
```

Do this before running code that depends on the new schema.

## Database schema

### `weather_observation`

Stores the main WS90/GW3000 observations, including outdoor temperature/humidity, feels-like,
dew point, wind speed/gust/direction, daily maximum wind, solar radiation, UV, indoor readings,
and barometric pressure. The complete GW3000 payload is also retained in `raw_json`.

### `rain_observation`

Stores WH40 tipping-bucket (`source='wh40'`) and WS90 piezo (`source='ws90'`) readings separately:
event rain, rain rate, daily/weekly/monthly/yearly totals, battery information, and WS90 diagnostic
voltage/firmware fields when present.

The GW3000 response currently also contains rain IDs `0x7C` and `0x7D`. They are deliberately not
assigned semantic columns yet; the values remain preserved in `raw_json` until their definitions
are confirmed.

### `lightning_observation`

Stores the WH57's most recently reported strike time, distance, cumulative count, and battery level.
The gateway's strike time has no timezone offset, so it is stored as a PostgreSQL `TIMESTAMP`
(local station time) rather than pretending it is UTC.

### `daily_solar_energy`

Stores the trapezoidal integration of each station-local day's irradiance readings. `energy_wh_m2`
is in Wh/m²; divide by 1000 for kWh/m²/day. The row also stores sample count, detected sampling gaps,
the largest gap, a completeness flag, and calculation time.

Intervals longer than the configured maximum gap (five minutes by default) are **not** interpolated.
The partial energy is retained, but `is_complete=false`, so missing data cannot silently masquerade
as a precise daily total.

The date query uses half-open timestamp bounds in `STATION_TIMEZONE` (default `America/New_York`),
including correct 23- and 25-hour DST days.

### `sky_condition_observation`

Stores the collector's current solar sky-condition estimate plus the clear-sky index, short-window
variability, and expected clear-sky irradiance used to derive it. The public dashboard displays only
the condition tag. The estimator uses station coordinates, solar geometry, the Haurwitz clear-sky
model, and the most recent five minutes of irradiance; wind and region-specific weather assumptions
are deliberately excluded. At night or very low solar elevation it reports `Night / low sun` rather
than guessing cloud cover.

## Containerized daily-energy schedule

No host crontab is required. `docker-compose.yml` includes a `daily-energy-scheduler` service built
from the same Python source as the collector. The image contains Debian cron, and cron runs in the
foreground as the container's main process.

The scheduler calculates **yesterday** twice each station-local night:

```text
00:05  primary calculation
03:00  recovery/recalculation
```

The second run is intentional. The database write is an upsert, so recalculation is harmless, while
a brief reboot or database outage around midnight is less likely to leave a missing day.

The scheduler uses `STATION_TIMEZONE`, so the schedule follows local Eastern time including DST.
The default maximum accepted sampling gap is 300 seconds and can be changed in `.env`:

```text
DAILY_ENERGY_MAX_GAP_SECONDS=300
```

Inspect scheduler activity with:

```bash
docker compose logs daily-energy-scheduler
```

Calculate and upsert yesterday manually at any time:

```bash
bash scripts/calculate-yesterday.sh
```

Or calculate a specific station-local date:

```bash
docker compose run --rm --no-deps collector python daily_energy_job.py 2026-08-25
```

## Hourly Fine Fuel Moisture Code (FFMC)

The Current Conditions dashboard includes an FFMC gauge beside surface HDWI.
FFMC estimates the moisture of fine dead surface fuels, not soil moisture or
live vegetation. The hourly Van Wagner (1977) method uses temperature, relative
humidity, sustained wind and hourly rainfall, together with the previous hour's
FFMC. See [Canadian CFFDRS hourly FFMC documentation](https://search.r-project.org/CRAN/refmans/cffdrs/html/hffmc.html).
Station wind is used as measured; it may differ from the standard exposed
10 m wind used by the reference model. This is an informational station estimate,
not an official fire danger rating or a prediction of whether a fire will occur.

- The job runs every five minutes and processes only completed UTC hours, with
  a two-minute ingestion delay. UTC avoids ambiguous or missing DST hours.
- The first run replays retained observations; subsequent runs resume from the
  latest stored hour, including after a reboot. The `hourly_ffmc` table stores
  FFMC, weather inputs in SI units, rainfall, selected gauge and consecutive
  valid hours. Missing hours are stored with a null FFMC.
- Temperature, RH and sustained wind are averaged from the valid samples in
  each hour. A gap greater than five minutes invalidates the hour.
- Rainfall is the change in the yearly accumulation counter across the hour.
  WH40 (including WH40H) is preferred, even if it records zero; WS90 is used
  only if WH40 cannot provide a valid full-hour accumulation. The gauges are
  never added together. Negative counter changes (including a yearly reset)
  invalidate that gauge for the hour; neither a reset nor an outage is assumed
  to be dry weather. Rain near hour boundaries is subject to sampling resolution.
- A missing input breaks the moisture-state chain. The next valid hour starts
  at FFMC 85, with 24 consecutive valid hours required before displaying the
  result. This is a conservative project warm-up policy rather than an official
  CFFDRS requirement. The gauge also suppresses data older than 75 minutes.
- FFMC has a 0–101 scale. Green below 85, yellow 85–89.9 and red from 90
  are exploratory display bands, not validated local fire-danger categories.

For existing deployments, apply the migration before rebuilding the collector
and scheduler images:

```bash
bash scripts/run-migrations.sh
docker compose up -d --build
```

The scheduler automatically catches up. To calculate pending hours manually,
or rebuild all derived FFMC history after correcting old observations:

```bash
docker compose exec daily-energy-scheduler python ffmc_job.py
docker compose exec daily-energy-scheduler python ffmc_job.py --rebuild
```

The rebuild deletes only derived FFMC rows and commits in 24-hour batches; raw
weather and rain observations are unchanged. An interrupted run resumes from its
latest committed hour. A database advisory lock prevents overlapping runs.

Run the FFMC unit tests with:

```bash
docker compose run --rm --no-deps collector python -m unittest -v test_ffmc
```

## Local drought conditions

The Current Conditions dashboard displays **30-day and 90-day local drought conditions**
beside HDWI and FFMC. The indicator uses the U.S. Drought Monitor's
[example historical percentile thresholds](https://droughtmonitor.unl.edu/About/AbouttheData/DroughtClassification.aspx):
None (>30th percentile), D0 (20–30), D1 (10–20), D2 (5–10), D3 (2–5), D4 (≤2),
with the lower endpoint exclusive except D4. It is a **local climatic water-balance
indicator**, not an official USDM classification, a measurement of soil moisture,
or a parametrically fitted SPEI.

Daily reference evapotranspiration (ET₀) follows
[FAO-56 Penman-Monteith](https://www.fao.org/4/X0490E/x0490e08.htm), using
temperature, humidity, sustained wind, absolute (station) pressure, integrated
shortwave radiation, station latitude and estimated net radiation. The soil heat
flux is assumed negligible over a day. Wind is normalized to 2 m, and the daily
equation is adjusted approximately for DST day length. Configure station location
and sensor height in the existing .env file:

```dotenv
STATION_LATITUDE=YOUR_LATITUDE
STATION_LONGITUDE=YOUR_LONGITUDE
STATION_TIMEZONE=YOUR_IANA_TIMEZONE
STATION_ELEVATION_M=0
STATION_WIND_HEIGHT_M=2
```

Elevation (metres above sea level) and anemometer height (metres above ground)
default to 0 and 2 respectively; set these to the actual installation values.
No coordinates are inferred from a deployment's region. The gateway's daily
rain counter must reset at station-local midnight.

For existing deployments, apply the idempotent migration, rebuild, and explicitly
seed the station-specific reference dataset:

```bash
bash scripts/run-migrations.sh
docker compose up -d --build
docker compose exec daily-energy-scheduler python drought_job.py --fetch-climatology
```

The last command sends the configured station coordinates, timezone and elevation
to [Open-Meteo's Historical Weather API](https://open-meteo.com/en/docs/historical-weather-api)
to download ERA5 daily precipitation and reference ET₀ once (1990-10-04 through
2020-12-31, including the lead-in for the 90-day window). ERA5 is global; no
Florida-specific threshold or provider is required. Check the API's applicable
[terms and limits](https://open-meteo.com/en/terms) before use; this convenience
command targets personal/non-commercial use. The underlying ERA5 grid is much
coarser than a personal station and its ET₀ calculation and exposure can differ.
These comparisons are estimates, especially where localized rain, snow, terrain
or shelter affect readings. Open-Meteo daily data use a fixed UTC offset across
the requested range (not historical DST day boundaries); the resulting hourly
boundary difference is another approximation. Data: ERA5 via Open-Meteo (CC BY 4.0).

Alternatively, import a provider-neutral CSV, with exactly one row per date over
the same baseline interval and header `date,precipitation_mm,et0_mm`. Use
representative station-local calendar days, water-equivalent precipitation and
grass-reference ET₀. Validate the location, time zone, source and units before
importing. Replacement is atomic; a malformed or incomplete import is rejected.

```bash
docker compose exec -T daily-energy-scheduler python drought_job.py --import-climatology - --source "My climate dataset" < climate.csv
```

The normal job does not call an external API. It runs hourly at :15, caches daily
observations in `daily_water_balance`, and publishes the latest status in
`drought_status`. It automatically calculates the last 90 completed station-local
days on first run; later runs add missed days and retry an incomplete yesterday.
`drought_climatology` holds the imported observations separately. Each station
configuration (including height, elevation and timezone) has its own key, so
changing configuration requires a fresh baseline import. On initial installation
with no baseline, the ET₀ and observed water-balance data still accumulate if
coordinates and sensors are available.

Each day requires valid weather observations within five minutes of each edge,
with at most 30 minutes between valid readings. Short gaps are interpolated;
larger gaps or invalid required sensor fields result in a missing ET₀.
Rain uses a single gauge's nondecreasing daily counter (WH40/WH40H preferred,
WS90 fallback), with samples within five minutes of the edges and gaps no
longer than two hours. A reported zero is valid; missing/reset counters are not
treated as zero. Precipitation near midnight may be affected by polling
resolution. A liquid-rain gauge cannot reliably measure frozen precipitation,
so classifications in snowy climates require representative water-equivalent
measurements; this model does not account for snowpack storage or snowmelt.

For each window, the measured daily balances (rain − ET₀) are summed and compared
with the same-length window ending on the equivalent month/day of each reference
year (February 29 maps to February 28 in non-leap years). Percentile is
100 × (number lower + 0.5 × ties + 0.5)/(reference count + 1).
No distribution fit or region-specific cutoffs are assumed. Thirty complete
reference years and a water balance for every day of the selected window are required.
Without an explicit gap repair, every day must be fully observed. Missing usable
observations, missing climatology, unconfigured coordinates or stale status display
`No Data`, not `None` (normal/wet). With 30 annual samples,
extreme percentiles are coarse estimates, not precise return periods.

After correcting raw observations or to recalculate manually:

```bash
docker compose exec daily-energy-scheduler python drought_job.py --rebuild
```

This replaces only the last 90 days of derived local water balance for the
configured station; raw observations and imported climate history are unchanged.
A database transaction advisory lock prevents overlapping calculations. The
baseline is validated before import and persisted for offline daily use.

### Repairing isolated station outages

An outage during a storm is not necessarily random, so replacing missing days
with zero rain or a climatological median can bias the drought calculation.
After applying the schema migration and rebuilding the scheduler, run the
optional repair command for missing days in the current rolling windows:

```bash
docker compose exec daily-energy-scheduler python drought_job.py --repair-gaps
```

The command rechecks incomplete local days against retained raw observations
before using ERA5. It requires at least 95% fully measured days in the window
(at most one out of 30, or four out of 90, can be estimated), and only repairs
dates at least seven days old to allow for ERA5's typical publication lag.
It sends the configured station coordinates and elevation to Open-Meteo
to retrieve hourly ERA5 precipitation and reference ET₀ for the eligible
gap date range. Hour-ending UTC values are aggregated using the station's
historical local-day boundaries, including DST. Fractional-hour timezone
boundaries are prorated. Only requested missing dates are stored.

The modeled values are kept separately in `drought_gap_fill` with their source
and retrieval timestamp. They are never written into the raw observations,
`daily_water_balance` or baseline. A valid local rainfall or ET₀ measurement
always wins over its modeled counterpart, including measured zero rainfall.
Rebuilding the station calculations or restoring raw readings therefore
automatically supersedes any now-unnecessary estimates.

Each window must still have a complete effective water balance after repair,
and must meet the 95% fully measured-day threshold. Grafana appends `(est.)`
to any classification that used modeled values. The exact number of days
containing estimates is stored in `drought_status.estimated_days_30` and
`estimated_days_90` (zero for fully measured classifications, null when unavailable).

Normal scheduled calculations remain offline and reuse the cached repair data.
Repeat the command when a future eligible outage occurs. ERA5 is a gridded
reanalysis estimate, not a replacement for actual station measurements; it may
miss the intensity of localized convective storms and its ET₀ formulation and
exposure can differ. The provenance label remains important.

## Tests

The calculation and alert tests use Python's standard `unittest` module:

```bash
docker compose run --rm --no-deps collector python -m unittest discover -v
```

They cover solar-energy units, irregular sampling, missing-data gaps, empty/single-reading days,
station-local DST boundaries, clear-sky calculation, variable-cloud detection, nighttime behavior,
missing station coordinates, nearby-lightning radius handling, duplicate suppression, Pushover
message contents, and the five-minute alert cooldown.

## Useful commands

```bash
# See service status
docker compose ps

# Follow weather collection
docker compose logs -f collector

# Follow daily scheduler
docker compose logs -f daily-energy-scheduler

# Follow reverse proxy
docker compose logs -f nginx

# Confirm Pi USB storage is mounted
findmnt /mnt/weather-data

# Apply schema changes to an existing database
bash scripts/run-migrations.sh

# Stop the stack
docker compose down
```

## License

This project is licensed under the [MIT License](LICENSE). Copyright (c) 2026 Patrick Riley.
