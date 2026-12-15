-- 5G analytics warehouse — wide session-detail fact.
--
-- 500,000 rows, 30 columns, 90 days. Built to evaluate the report pipeline in
-- ../sql-report-mcp, which means it is not clean data. A mediation feed in
-- production arrives with redelivered records, columns the ETL never filled,
-- probes that only cover part of the estate and a latency distribution with a
-- tail — so this one does too. Six defects are deliberate:
--
--   session_id       ~1,000 ids delivered twice          -> duplicate check
--   dl_latency_ms    0.08% of rows at 8-30x normal       -> outlier rule
--   jitter_ms        ~35% null (probe coverage)          -> keep-with-care
--   volte_indicator  ~97% null (voice sessions only)     -> drop
--   billing_zone     one value in every row              -> drop
--   record_status    TEST / UNKNOWN / INVALID rows       -> status filter
--
-- A report written off this table without dealing with them is wrong in a way
-- that still looks plausible, which is the point of evaluating with it.
--
-- Depends on 01_schema.sql and 02_seed.sql having run: the cell dimension is
-- joined from ran.gnodeb_cells so the degraded-cell signal lines up with the
-- rest of the warehouse.

CREATE OR REPLACE TABLE `YOUR_PROJECT_ID.core_5g.session_detail_records` (
  session_id         STRING    NOT NULL OPTIONS (description = 'PDU session record identifier. The intended grain, but the mediation feed redelivers: a small number of ids appear on two rows.'),
  subscriber_id      STRING    NOT NULL OPTIONS (description = 'Pseudonymised subscriber IMSI'),
  gnb_id             STRING    NOT NULL OPTIONS (description = 'Serving gNodeB cell. Joins ran.gnodeb_cells.'),
  slice_sst          INT64     NOT NULL OPTIONS (description = '3GPP Slice/Service Type. Joins ref.network_slices.'),
  tac                INT64     OPTIONS (description = 'Tracking area code of the serving cell'),
  dnn                STRING    OPTIONS (description = 'Data network name the session attached to: internet, ims, iot or enterprise'),
  qos_5qi            INT64     OPTIONS (description = '5G QoS Identifier of the default bearer'),
  device_vendor      STRING    OPTIONS (description = 'Handset or IoT module manufacturer'),
  device_model       STRING    OPTIONS (description = 'Handset or IoT module model'),
  rat_type           STRING    OPTIONS (description = 'Radio access technology: NR or EUTRA'),
  pdu_session_type   STRING    OPTIONS (description = 'IPv4, IPv6 or IPv4v6'),
  roaming_flag       BOOL      OPTIONS (description = 'True when served to an inbound roaming subscriber'),
  setup_ts           TIMESTAMP NOT NULL OPTIONS (description = 'Session establishment time. Partition key — filter on this or a query reads all 90 days.'),
  release_ts         TIMESTAMP OPTIONS (description = 'Session release time'),
  duration_sec       INT64     OPTIONS (description = 'Session lifetime in seconds'),
  dl_bytes           INT64     OPTIONS (description = 'Downlink volume in bytes'),
  ul_bytes           INT64     OPTIONS (description = 'Uplink volume in bytes'),
  dl_throughput_mbps FLOAT64   OPTIONS (description = 'Downlink throughput averaged over the whole session lifetime including idle time, megabits per second — not peak'),
  ul_throughput_mbps FLOAT64   OPTIONS (description = 'Uplink throughput averaged over the session lifetime'),
  dl_latency_ms      FLOAT64   OPTIONS (description = 'Mean downlink packet latency. Heavy tailed — a small share of sessions sit one to two orders of magnitude above the rest, so an unbounded AVG on this column is misleading.'),
  jitter_ms          FLOAT64   OPTIONS (description = 'Downlink packet delay variation. Only the probe-instrumented part of the estate reports it, so roughly a third of rows are null.'),
  packet_loss_pct    FLOAT64   OPTIONS (description = 'Downlink packet loss as a percentage of packets sent'),
  rsrp_dbm           FLOAT64   OPTIONS (description = 'Reference signal received power at setup, dBm. Less negative is better.'),
  sinr_db            FLOAT64   OPTIONS (description = 'Signal to interference plus noise ratio at setup, dB. Higher is better.'),
  handover_attempts  INT64     OPTIONS (description = 'Inter-cell handover attempts during the session'),
  handover_failures  INT64     OPTIONS (description = 'Handover attempts that failed'),
  release_cause      STRING    OPTIONS (description = 'NORMAL_RELEASE, or the fault that ended the session'),
  record_status      STRING    OPTIONS (description = 'Mediation status. VALID is production; TEST, UNKNOWN, INVALID and AMENDED rows are present and should be excluded from most reports.'),
  volte_indicator    STRING    OPTIONS (description = 'Voice bearer type, populated only for sessions carrying voice — null for about 97% of rows'),
  billing_zone       STRING    OPTIONS (description = 'Billing zone. The mediation layer was never configured to populate it, so every row reads DEFAULT.')
)
PARTITION BY DATE(setup_ts)
CLUSTER BY gnb_id, slice_sst, device_vendor
OPTIONS (description = 'Wide PDU session detail records from the 5G core: 500k sessions over 90 days at one row per session. Carries the data-quality defects of a real mediation feed — duplicate ids, an unpopulated column, a mostly-null column, heavy-tailed latency and non-production record statuses.');

-- ---------------------------------------------------------------------------
-- 500k sessions over 90 days.
--
-- The shape is driven by the same three things as the narrow fact table —
-- slice type, an evening busy hour, and whether the serving cell is degraded —
-- so reports over the two tables agree with each other, plus radio conditions
-- and device class, which only exist here.
-- ---------------------------------------------------------------------------
INSERT INTO `YOUR_PROJECT_ID.core_5g.session_detail_records`
  (session_id, subscriber_id, gnb_id, slice_sst, tac, dnn, qos_5qi,
   device_vendor, device_model, rat_type, pdu_session_type, roaming_flag,
   setup_ts, release_ts, duration_sec, dl_bytes, ul_bytes,
   dl_throughput_mbps, ul_throughput_mbps, dl_latency_ms, jitter_ms,
   packet_loss_pct, rsrp_dbm, sinr_db, handover_attempts, handover_failures,
   release_cause, record_status, volte_indicator, billing_zone)
WITH cells AS (
  SELECT
    gnb_id,
    region_nm,
    ROW_NUMBER() OVER (ORDER BY gnb_id) - 1 AS cell_ix,
    COUNT(*)     OVER ()                    AS cell_count
  FROM `YOUR_PROJECT_ID.ran.gnodeb_cells`
),
devices AS (
  -- Handsets first, IoT modules last, so the index split below maps device
  -- class onto slice: MIoT sessions come from modules, not phones.
  SELECT
    vendor, model, is_module,
    ROW_NUMBER() OVER () - 1 AS dev_ix,
    COUNT(*)     OVER ()     AS dev_count
  FROM UNNEST([
    STRUCT('Samsung'         AS vendor, 'Galaxy S24 Ultra' AS model, FALSE AS is_module),
    STRUCT('Samsung',                   'Galaxy S23 FE',             FALSE),
    STRUCT('Samsung',                   'Galaxy A55',                FALSE),
    STRUCT('Apple',                     'iPhone 15 Pro',             FALSE),
    STRUCT('Apple',                     'iPhone 14',                 FALSE),
    STRUCT('Apple',                     'iPhone SE 3',               FALSE),
    STRUCT('Xiaomi',                    'Redmi Note 13',             FALSE),
    STRUCT('Xiaomi',                    '14 Ultra',                  FALSE),
    STRUCT('Huawei',                    'P60 Pro',                   FALSE),
    STRUCT('Oppo',                      'Reno 11',                   FALSE),
    STRUCT('Vivo',                      'X100',                      FALSE),
    STRUCT('Google',                    'Pixel 8',                   FALSE),
    STRUCT('Quectel',                   'RM520N-GL',                 TRUE),
    STRUCT('Quectel',                   'BG95-M3',                   TRUE),
    STRUCT('Telit',                     'FN990A28',                  TRUE),
    STRUCT('Sierra Wireless',           'EM9191',                    TRUE),
    STRUCT('Fibocom',                   'FM160-EAU',                 TRUE),
    STRUCT('Teltonika',                 'RUTX50',                    TRUE)
  ])
),
raw AS (
  SELECT
    n,
    -- Slice mix, matching 02_seed.sql: eMBB dominates, MIoT common, the rest niche.
    CASE
      WHEN MOD(n, 100) < 55 THEN 1
      WHEN MOD(n, 100) < 75 THEN 3
      WHEN MOD(n, 100) < 87 THEN 2
      WHEN MOD(n, 100) < 95 THEN 4
      ELSE 5
    END AS slice_sst,
    -- 90 days, with 30% of sessions in the 19:00-22:59 busy window.
    TIMESTAMP_ADD(
      TIMESTAMP_TRUNC(TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 90 DAY), DAY),
      INTERVAL CAST(FLOOR(RAND() * 90) AS INT64) * 1440
             + CASE
                 WHEN RAND() < 0.30 THEN 19 * 60 + CAST(FLOOR(RAND() * 240) AS INT64)
                 ELSE CAST(FLOOR(RAND() * 1440) AS INT64)
               END MINUTE
    ) AS setup_ts,
    -- 7 and 13 are coprime with the cell and device counts, so both cycle evenly.
    MOD(n * 7,  (SELECT cell_count FROM cells  LIMIT 1)) AS cell_ix,
    MOD(n * 13, (SELECT dev_count  FROM devices LIMIT 1)) AS dev_ix,
    RAND() AS r1, RAND() AS r2, RAND() AS r3, RAND() AS r4, RAND() AS r5,
    RAND() AS r6, RAND() AS r7, RAND() AS r8, RAND() AS r9
  FROM UNNEST(GENERATE_ARRAY(1, 500000)) AS n
),
shaped AS (
  SELECT
    raw.*,
    c.gnb_id,
    c.region_nm,
    d.vendor, d.model, d.is_module,
    MOD(raw.cell_ix, 17) = 0                          AS degraded,
    EXTRACT(HOUR FROM raw.setup_ts) BETWEEN 19 AND 22  AS busy_hour,
    -- Session length: IoT bursts are short, broadband sessions long.
    CAST(CASE raw.slice_sst
      WHEN 3 THEN 20  + raw.r1 * 180
      WHEN 2 THEN 300 + raw.r1 * 3000
      ELSE        60  + raw.r1 * 5400
    END AS INT64)                                      AS duration_sec
  FROM raw
  JOIN cells   c ON c.cell_ix = raw.cell_ix
  JOIN devices d ON d.dev_ix  = raw.dev_ix
),
measured AS (
  SELECT
    shaped.*,
    CAST(CASE slice_sst
      WHEN 1 THEN (20e6 + r1 * 950e6) * IF(busy_hour, 1.4, 1.0)
      WHEN 2 THEN 5e6  + r1 * 90e6
      WHEN 3 THEN 2e3  + r1 * 400e3
      WHEN 4 THEN 20e6 + r1 * 400e6
      ELSE        60e6 + r1 * 900e6
    END AS INT64)                                      AS dl_bytes,
    CAST(CASE slice_sst
      WHEN 1 THEN 3e6  + r2 * 90e6
      WHEN 2 THEN 4e6  + r2 * 70e6
      WHEN 3 THEN 1e3  + r2 * 150e3
      WHEN 4 THEN 10e6 + r2 * 200e6
      ELSE        15e6 + r2 * 300e6
    END AS INT64)                                      AS ul_bytes,
    -- Latency: slice sets the floor, busy hour and degraded cells add to it,
    -- and 0.08% of sessions take a spike that a plain AVG will not survive.
    ROUND(
      CASE slice_sst
        WHEN 1 THEN 18 + r3 * 26
        WHEN 2 THEN 3  + r3 * 6
        WHEN 3 THEN 60 + r3 * 120
        WHEN 4 THEN 8  + r3 * 11
        ELSE        12 + r3 * 16
      END
      * IF(busy_hour, 1.25, 1.0)
      * IF(degraded,  1.90, 1.0)
      * IF(r5 < 0.0008, 8 + r6 * 22, 1.0)
    , 2)                                               AS dl_latency_ms
  FROM shaped
)
SELECT
  -- Every 500th record repeats the previous id: the feed redelivers, and a
  -- report that does not de-duplicate double-counts those sessions.
  FORMAT('SDR-%09d', IF(MOD(n, 500) = 0, n - 1, n))    AS session_id,
  FORMAT('IMSI-286%09d', MOD(n * 7919, 120000))        AS subscriber_id,
  gnb_id,
  slice_sst,
  1000 + MOD(cell_ix, 12)                              AS tac,
  CASE
    WHEN slice_sst = 3 THEN 'iot.mnc286.mcc286.gprs'
    WHEN r7 < 0.12     THEN 'ims'
    WHEN r7 < 0.17     THEN 'enterprise.apn'
    ELSE                    'internet'
  END                                                  AS dnn,
  CASE slice_sst
    WHEN 1 THEN IF(r7 < 0.12, 5, 9)
    WHEN 2 THEN 82
    WHEN 3 THEN 9
    WHEN 4 THEN 83
    ELSE        6
  END                                                  AS qos_5qi,
  vendor                                               AS device_vendor,
  model                                                AS device_model,
  IF(r4 < 0.93, 'NR', 'EUTRA')                         AS rat_type,
  CASE WHEN r1 < 0.55 THEN 'IPv4' WHEN r1 < 0.90 THEN 'IPv4v6' ELSE 'IPv6' END AS pdu_session_type,
  r8 < 0.023                                           AS roaming_flag,
  setup_ts,
  TIMESTAMP_ADD(setup_ts, INTERVAL duration_sec SECOND) AS release_ts,
  duration_sec,
  dl_bytes,
  ul_bytes,
  ROUND(SAFE_DIVIDE(dl_bytes * 8, duration_sec * 1e6), 4) AS dl_throughput_mbps,
  ROUND(SAFE_DIVIDE(ul_bytes * 8, duration_sec * 1e6), 4) AS ul_throughput_mbps,
  dl_latency_ms,
  -- Jitter only exists where a probe is deployed, which is about two thirds
  -- of the estate. The nulls are missing measurement, not zero jitter.
  IF(r9 < 0.35, NULL, ROUND(dl_latency_ms * (0.05 + r6 * 0.14), 2)) AS jitter_ms,
  ROUND(
    (0.02 + r2 * 0.55) * IF(degraded, 4.5, 1.0) * IF(busy_hour, 1.6, 1.0)
  , 3)                                                 AS packet_loss_pct,
  ROUND(-72 - r3 * 38 - IF(degraded, 9, 0), 1)         AS rsrp_dbm,
  ROUND(26 - r4 * 27 - IF(degraded, 6, 0), 1)          AS sinr_db,
  CAST(FLOOR(r4 * IF(busy_hour, 6, 3)) AS INT64)       AS handover_attempts,
  CAST(
    FLOOR(r4 * IF(busy_hour, 6, 3))
    * IF(r2 < CASE WHEN degraded THEN 0.25 ELSE 0.05 END, 1, 0)
  AS INT64)                                            AS handover_failures,
  CASE
    WHEN r2 < CASE WHEN degraded THEN 0.11 ELSE 0.025 END THEN
      CASE
        WHEN r3 < 0.40 THEN 'RADIO_LINK_FAILURE'
        WHEN r3 < 0.70 THEN 'HANDOVER_FAILURE'
        WHEN r3 < 0.90 THEN 'UPF_TIMEOUT'
        ELSE                'AUTH_FAILURE'
      END
    ELSE 'NORMAL_RELEASE'
  END                                                  AS release_cause,
  -- Non-production records the mediation layer passes through untouched.
  CASE
    WHEN r5 < 0.018 THEN 'TEST'
    WHEN r5 < 0.028 THEN 'UNKNOWN'
    WHEN r5 < 0.036 THEN 'INVALID'
    WHEN r5 < 0.040 THEN 'AMENDED'
    ELSE                 'VALID'
  END                                                  AS record_status,
  IF(r7 < 0.03, IF(r6 < 0.55, 'VONR', 'VOLTE'), NULL)  AS volte_indicator,
  'DEFAULT'                                            AS billing_zone
FROM measured;
