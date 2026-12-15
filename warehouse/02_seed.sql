-- 5G analytics warehouse — sample data.
-- Everything is generated in SQL, so there is nothing to upload. Volumes are kept
-- small deliberately: ~150k session rows is enough for every query to return
-- something meaningful while staying far inside the BigQuery free tier.

-- Re-runnable: clear before loading, so running this twice does not double the data.
TRUNCATE TABLE `YOUR_PROJECT_ID.ref.network_slices`;
TRUNCATE TABLE `YOUR_PROJECT_ID.ran.gnodeb_cells`;
TRUNCATE TABLE `YOUR_PROJECT_ID.core_5g.pdu_session_records`;
TRUNCATE TABLE `YOUR_PROJECT_ID.analytics.cell_latency_baseline`;

-- ---------------------------------------------------------------------------
-- Slices (3GPP SST values, with the SLA each one is sold against)
-- ---------------------------------------------------------------------------
INSERT INTO `YOUR_PROJECT_ID.ref.network_slices`
  (slice_sst, slice_nm, slice_type, sla_max_latency_ms, sla_min_dl_mbps, description)
VALUES
  (1, 'embb_consumer',    'eMBB',   60, 1.20,  'Enhanced mobile broadband for consumer handsets'),
  (2, 'urllc_industrial', 'URLLC',  15, 0.18,  'Ultra-reliable low latency for factory automation'),
  (3, 'miot_metering',    'MIoT',  250, 0.008, 'Massive IoT for smart metering and sensors'),
  (4, 'v2x_automotive',   'V2X',    28, 0.50,  'Vehicle-to-everything for connected cars'),
  (5, 'hmtc_enterprise',  'HMTC',   40, 1.20,  'High-performance machine type comms for enterprise');

-- ---------------------------------------------------------------------------
-- Cells: 60 sites across five regions.
-- Every 17th cell is given a degraded profile later on, so the "worst cell"
-- reports have something real to find rather than uniform noise.
-- ---------------------------------------------------------------------------
INSERT INTO `YOUR_PROJECT_ID.ran.gnodeb_cells`
  (gnb_id, gnb_name, region_nm, city, band, carrier_bw_mhz, cell_status,
   deployment_type, latitude, longitude, commissioned_date)
WITH regions AS (
  SELECT * FROM UNNEST([
    STRUCT('Marmara'   AS region_nm, 'Istanbul' AS city, 41.01 AS lat, 28.98 AS lon),
    STRUCT('Ic Anadolu',              'Ankara',           39.93,        32.86),
    STRUCT('Ege',                     'Izmir',            38.42,        27.14),
    STRUCT('Akdeniz',                 'Antalya',          36.90,        30.70),
    STRUCT('Guneydogu',               'Gaziantep',        37.07,        37.38)
  ])
),
numbered AS (
  SELECT
    n,
    MOD(n - 1, 5) AS region_ix,
    r.region_nm, r.city, r.lat, r.lon
  FROM UNNEST(GENERATE_ARRAY(1, 60)) AS n
  JOIN (SELECT *, ROW_NUMBER() OVER () - 1 AS rn FROM regions) r
    ON r.rn = MOD(n - 1, 5)
)
SELECT
  FORMAT('GNB-%04d', n)                                    AS gnb_id,
  FORMAT('%s_%s_%02d', city, IF(MOD(n, 3) = 0, 'IND', 'MAC'), n) AS gnb_name,
  region_nm,
  city,
  CASE MOD(n, 4) WHEN 0 THEN 'n258' WHEN 1 THEN 'n78' WHEN 2 THEN 'n1' ELSE 'n28' END AS band,
  CASE MOD(n, 4) WHEN 0 THEN 400 WHEN 1 THEN 100 WHEN 2 THEN 20 ELSE 10 END           AS carrier_bw_mhz,
  CASE
    WHEN MOD(n, 29) = 0 THEN 'MAINTENANCE'
    WHEN MOD(n, 43) = 0 THEN 'DECOMMISSIONED'
    ELSE 'ACTIVE'
  END                                                      AS cell_status,
  CASE MOD(n, 3) WHEN 0 THEN 'INDOOR' WHEN 1 THEN 'MACRO' ELSE 'SMALL_CELL' END       AS deployment_type,
  ROUND(lat + (MOD(n, 11) - 5) * 0.03, 5)                  AS latitude,
  ROUND(lon + (MOD(n, 7) - 3) * 0.04, 5)                   AS longitude,
  DATE_SUB(CURRENT_DATE(), INTERVAL 200 + MOD(n * 13, 900) DAY) AS commissioned_date
FROM numbered;

-- ---------------------------------------------------------------------------
-- Sessions: 150k rows over the last 30 days.
-- Latency, throughput and failure rates are driven by slice type, by time of
-- day (an evening busy hour), and by whether the cell is a degraded one.
-- ---------------------------------------------------------------------------
INSERT INTO `YOUR_PROJECT_ID.core_5g.pdu_session_records`
  (session_id, subscriber_id, gnb_id, slice_sst, setup_ts, duration_sec, release_cause,
   dl_bytes, ul_bytes, dl_latency_ms, handover_attempts, handover_failures,
   rat_type, pdu_session_type)
WITH cells AS (
  SELECT gnb_id, ROW_NUMBER() OVER (ORDER BY gnb_id) - 1 AS cell_ix, COUNT(*) OVER () AS cell_count
  FROM `YOUR_PROJECT_ID.ran.gnodeb_cells`
),
raw AS (
  SELECT
    n,
    -- Slice mix: eMBB dominates, MIoT is common, URLLC/V2X/HMTC are niche.
    CASE
      WHEN MOD(n, 100) < 55 THEN 1
      WHEN MOD(n, 100) < 75 THEN 3
      WHEN MOD(n, 100) < 87 THEN 2
      WHEN MOD(n, 100) < 95 THEN 4
      ELSE 5
    END AS slice_sst,
    -- Spread over 30 days, with 30% of sessions landing in the 19:00-22:59
    -- busy window so evening hours carry roughly three times the traffic.
    TIMESTAMP_ADD(
      TIMESTAMP_TRUNC(TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 30 DAY), DAY),
      INTERVAL CAST(FLOOR(RAND() * 30) AS INT64) * 1440
             + CASE
                 WHEN RAND() < 0.30 THEN 19 * 60 + CAST(FLOOR(RAND() * 240) AS INT64)
                 ELSE CAST(FLOOR(RAND() * 1440) AS INT64)
               END MINUTE
    ) AS setup_ts,
    MOD(n, (SELECT cell_count FROM cells LIMIT 1)) AS cell_ix,
    RAND() AS r1, RAND() AS r2, RAND() AS r3, RAND() AS r4
  FROM UNNEST(GENERATE_ARRAY(1, 150000)) AS n
),
shaped AS (
  SELECT
    raw.n,
    raw.slice_sst,
    raw.setup_ts,
    c.gnb_id,
    -- A handful of cells are genuinely bad, so degradation reports find them.
    MOD(raw.cell_ix, 17) = 0 AS degraded,
    EXTRACT(HOUR FROM raw.setup_ts) BETWEEN 19 AND 22 AS busy_hour,
    raw.r1, raw.r2, raw.r3, raw.r4
  FROM raw
  JOIN cells c ON c.cell_ix = raw.cell_ix
)
SELECT
  FORMAT('SESS-%09d', n)                                       AS session_id,
  FORMAT('IMSI-286%09d', MOD(n * 7919, 40000))                 AS subscriber_id,
  gnb_id,
  slice_sst,
  setup_ts,
  -- Session length: IoT sessions are short bursts, broadband sessions are long.
  CAST(CASE slice_sst
    WHEN 3 THEN 20 + r1 * 180
    WHEN 2 THEN 300 + r1 * 3000
    ELSE 60 + r1 * 5400
  END AS INT64)                                                AS duration_sec,
  CASE
    WHEN r2 < CASE WHEN degraded THEN 0.11 ELSE 0.025 END THEN
      CASE
        WHEN r3 < 0.4 THEN 'RADIO_LINK_FAILURE'
        WHEN r3 < 0.7 THEN 'HANDOVER_FAILURE'
        WHEN r3 < 0.9 THEN 'UPF_TIMEOUT'
        ELSE 'AUTH_FAILURE'
      END
    ELSE 'NORMAL_RELEASE'
  END                                                          AS release_cause,
  -- Downlink volume by slice, with a busy-hour bump on consumer broadband.
  CAST(CASE slice_sst
    WHEN 1 THEN (20e6 + r1 * 950e6) * IF(busy_hour, 1.4, 1.0)
    WHEN 2 THEN 5e6  + r1 * 90e6
    WHEN 3 THEN 2e3  + r1 * 400e3
    WHEN 4 THEN 20e6 + r1 * 400e6
    ELSE        60e6 + r1 * 900e6
  END AS INT64)                                                AS dl_bytes,
  CAST(CASE slice_sst
    WHEN 1 THEN 3e6  + r2 * 90e6
    WHEN 2 THEN 4e6  + r2 * 70e6
    WHEN 3 THEN 1e3  + r2 * 150e3
    WHEN 4 THEN 10e6 + r2 * 200e6
    ELSE        15e6 + r2 * 300e6
  END AS INT64)                                                AS ul_bytes,
  -- Latency: slice sets the floor, busy hour and degraded cells add to it.
  ROUND(
    CASE slice_sst
      WHEN 1 THEN 18 + r3 * 26
      WHEN 2 THEN 3  + r3 * 6
      WHEN 3 THEN 60 + r3 * 120
      WHEN 4 THEN 8  + r3 * 11
      ELSE        12 + r3 * 16
    END
    * IF(busy_hour, 1.25, 1.0)
    * IF(degraded, 1.9, 1.0)
  , 2)                                                         AS dl_latency_ms,
  CAST(FLOOR(r4 * IF(busy_hour, 6, 3)) AS INT64)               AS handover_attempts,
  CAST(
    FLOOR(r4 * IF(busy_hour, 6, 3))
    * IF(r2 < CASE WHEN degraded THEN 0.25 ELSE 0.05 END, 1, 0)
  AS INT64)                                                    AS handover_failures,
  IF(r4 < 0.93, 'NR', 'EUTRA')                                 AS rat_type,
  CASE WHEN r1 < 0.55 THEN 'IPv4' WHEN r1 < 0.9 THEN 'IPv4v6' ELSE 'IPv6' END AS pdu_session_type
FROM shaped;

-- ---------------------------------------------------------------------------
-- Baseline: last month's per-cell, per-slice averages.
-- Derived from the sessions themselves, shifted back a month and nudged down so
-- the current period shows a plausible regression.
-- ---------------------------------------------------------------------------
INSERT INTO `YOUR_PROJECT_ID.analytics.cell_latency_baseline`
  (gnb_id, slice_sst, baseline_month, baseline_latency_ms, baseline_dl_mbps, sample_sessions)
SELECT
  gnb_id,
  slice_sst,
  DATE_TRUNC(DATE_SUB(CURRENT_DATE(), INTERVAL 1 MONTH), MONTH) AS baseline_month,
  ROUND(AVG(dl_latency_ms) * 0.88, 2)                           AS baseline_latency_ms,
  ROUND(SAFE_DIVIDE(SUM(dl_bytes) * 8 / 1e6, SUM(duration_sec)) * 1.05, 3) AS baseline_dl_mbps,
  COUNT(*)                                                      AS sample_sessions
FROM `YOUR_PROJECT_ID.core_5g.pdu_session_records`
GROUP BY gnb_id, slice_sst;
