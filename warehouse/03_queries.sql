-- 5G analytics warehouse — queries.
-- Each block is standalone. Run one at a time in the BigQuery console, or with:
--   ./run_sql.py 03_queries.sql --statement N

-- ===========================================================================
-- 1. What is in the warehouse
-- ===========================================================================
SELECT
  FORMAT_TIMESTAMP('%Y-%m-%d', MIN(setup_ts))          AS first_session,
  FORMAT_TIMESTAMP('%Y-%m-%d', MAX(setup_ts))          AS last_session,
  COUNT(*)                                             AS sessions,
  COUNT(DISTINCT subscriber_id)                        AS subscribers,
  COUNT(DISTINCT gnb_id)                               AS cells,
  ROUND(SUM(dl_bytes + ul_bytes) / POW(1024, 4), 2)    AS total_tb
FROM `YOUR_PROJECT_ID.core_5g.pdu_session_records`;

-- ===========================================================================
-- 2. Nightly network KPI report by region and slice.
--    This is the BigQuery-native version of the Teradata report in
--    ../migration-assistant/sql/5g_network_kpi.sql.
-- ===========================================================================
WITH recent_sessions AS (
  SELECT *
  FROM `YOUR_PROJECT_ID.core_5g.pdu_session_records`
  WHERE setup_ts >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 7 DAY)
    AND duration_sec > 0
)
SELECT
  g.region_nm,
  sl.slice_type,
  COUNT(*)                                                              AS sessions,
  COUNT(DISTINCT rs.subscriber_id)                                      AS subscribers,
  ROUND(SUM(rs.dl_bytes + rs.ul_bytes) / POW(1024, 3), 2)               AS total_gb,
  ROUND(SAFE_DIVIDE(SUM(rs.dl_bytes) * 8 / 1e6, SUM(rs.duration_sec)), 3) AS avg_dl_mbps,
  ROUND(AVG(rs.dl_latency_ms), 2)                                       AS avg_latency_ms,
  ROUND(APPROX_QUANTILES(rs.dl_latency_ms, 100)[OFFSET(95)], 2)         AS p95_latency_ms,
  ROUND(100 * (1 - SAFE_DIVIDE(SUM(rs.handover_failures), NULLIF(SUM(rs.handover_attempts), 0))), 2)
                                                                        AS handover_success_pct,
  ROUND(100 * SAFE_DIVIDE(COUNTIF(rs.release_cause != 'NORMAL_RELEASE'), COUNT(*)), 2)
                                                                        AS abnormal_release_pct
FROM recent_sessions rs
JOIN `YOUR_PROJECT_ID.ran.gnodeb_cells`   g  ON g.gnb_id    = rs.gnb_id
JOIN `YOUR_PROJECT_ID.ref.network_slices` sl ON sl.slice_sst = rs.slice_sst
WHERE g.cell_status = 'ACTIVE'
GROUP BY g.region_nm, sl.slice_type
HAVING COUNT(*) >= 100
ORDER BY g.region_nm, avg_latency_ms DESC;

-- ===========================================================================
-- 3. Worst cells: latency regression against last month's baseline.
--    QUALIFY filters on the window function without a subquery.
-- ===========================================================================
SELECT
  g.region_nm,
  g.gnb_name,
  g.band,
  g.deployment_type,
  sl.slice_type,
  COUNT(*)                                                    AS sessions,
  ROUND(AVG(rs.dl_latency_ms), 2)                             AS avg_latency_ms,
  ROUND(ANY_VALUE(b.baseline_latency_ms), 2)                  AS baseline_ms,
  ROUND(AVG(rs.dl_latency_ms) - ANY_VALUE(b.baseline_latency_ms), 2) AS drift_ms,
  ROUND(100 * SAFE_DIVIDE(
    AVG(rs.dl_latency_ms) - ANY_VALUE(b.baseline_latency_ms),
    ANY_VALUE(b.baseline_latency_ms)), 1)                     AS drift_pct
FROM `YOUR_PROJECT_ID.core_5g.pdu_session_records` rs
JOIN `YOUR_PROJECT_ID.ran.gnodeb_cells`   g  ON g.gnb_id     = rs.gnb_id
JOIN `YOUR_PROJECT_ID.ref.network_slices` sl ON sl.slice_sst  = rs.slice_sst
LEFT JOIN `YOUR_PROJECT_ID.analytics.cell_latency_baseline` b
       ON b.gnb_id = rs.gnb_id AND b.slice_sst = rs.slice_sst
WHERE rs.setup_ts >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 7 DAY)
  AND g.cell_status = 'ACTIVE'
GROUP BY g.region_nm, g.gnb_name, g.band, g.deployment_type, sl.slice_type
HAVING COUNT(*) >= 50
QUALIFY RANK() OVER (ORDER BY drift_pct DESC) <= 15
ORDER BY drift_pct DESC;

-- ===========================================================================
-- 4. SLA compliance per slice — is each slice meeting what it was sold as?
-- ===========================================================================
SELECT
  sl.slice_type,
  sl.slice_nm,
  sl.sla_max_latency_ms,
  sl.sla_min_dl_mbps,
  COUNT(*)                                                      AS sessions,
  ROUND(AVG(rs.dl_latency_ms), 2)                               AS avg_latency_ms,
  ROUND(100 * SAFE_DIVIDE(COUNTIF(rs.dl_latency_ms <= sl.sla_max_latency_ms), COUNT(*)), 2)
                                                                AS latency_sla_met_pct,
  ROUND(SAFE_DIVIDE(SUM(rs.dl_bytes) * 8 / 1e6, SUM(rs.duration_sec)), 3) AS avg_dl_mbps,
  IF(SAFE_DIVIDE(SUM(rs.dl_bytes) * 8 / 1e6, SUM(rs.duration_sec)) >= sl.sla_min_dl_mbps,
     'OK', 'BELOW FLOOR')                                       AS throughput_status,
  CASE
    WHEN 100 * SAFE_DIVIDE(COUNTIF(rs.dl_latency_ms <= sl.sla_max_latency_ms), COUNT(*)) >= 99 THEN 'MEETING'
    WHEN 100 * SAFE_DIVIDE(COUNTIF(rs.dl_latency_ms <= sl.sla_max_latency_ms), COUNT(*)) >= 95 THEN 'AT RISK'
    ELSE 'BREACHED'
  END                                                           AS latency_status
FROM `YOUR_PROJECT_ID.core_5g.pdu_session_records` rs
JOIN `YOUR_PROJECT_ID.ref.network_slices` sl ON sl.slice_sst = rs.slice_sst
WHERE rs.setup_ts >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 7 DAY)
GROUP BY sl.slice_type, sl.slice_nm, sl.sla_max_latency_ms, sl.sla_min_dl_mbps
ORDER BY latency_sla_met_pct;

-- ===========================================================================
-- 5. Daily traffic and latency trend — one row per day, for charting
-- ===========================================================================
SELECT
  DATE(setup_ts)                                        AS day,
  COUNT(*)                                              AS sessions,
  ROUND(SUM(dl_bytes + ul_bytes) / POW(1024, 3), 1)     AS total_gb,
  ROUND(AVG(dl_latency_ms), 2)                          AS avg_latency_ms,
  ROUND(100 * SAFE_DIVIDE(COUNTIF(release_cause != 'NORMAL_RELEASE'), COUNT(*)), 2)
                                                        AS abnormal_pct
FROM `YOUR_PROJECT_ID.core_5g.pdu_session_records`
WHERE setup_ts >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 14 DAY)
GROUP BY day
ORDER BY day;

-- ===========================================================================
-- 6. Busy hour — traffic distribution across the day
-- ===========================================================================
SELECT
  EXTRACT(HOUR FROM setup_ts)                           AS hour_of_day,
  COUNT(*)                                              AS sessions,
  ROUND(SUM(dl_bytes) / POW(1024, 3), 1)                AS dl_gb,
  ROUND(AVG(dl_latency_ms), 2)                          AS avg_latency_ms,
  RPAD('', CAST(COUNT(*) / 400 AS INT64), '#')          AS volume
FROM `YOUR_PROJECT_ID.core_5g.pdu_session_records`
GROUP BY hour_of_day
ORDER BY hour_of_day;

-- ===========================================================================
-- 7. Failure breakdown — which causes, on which kind of cell
-- ===========================================================================
SELECT
  rs.release_cause,
  g.deployment_type,
  COUNT(*)                                              AS failures,
  COUNT(DISTINCT rs.gnb_id)                             AS cells_affected,
  ROUND(100 * COUNT(*) / SUM(COUNT(*)) OVER (), 2)      AS pct_of_failures
FROM `YOUR_PROJECT_ID.core_5g.pdu_session_records` rs
JOIN `YOUR_PROJECT_ID.ran.gnodeb_cells` g ON g.gnb_id = rs.gnb_id
WHERE rs.release_cause != 'NORMAL_RELEASE'
  AND rs.setup_ts >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 7 DAY)
GROUP BY rs.release_cause, g.deployment_type
ORDER BY failures DESC;

-- ===========================================================================
-- 8. Top data-consuming subscribers in the last 7 days
-- ===========================================================================
SELECT
  rs.subscriber_id,
  sl.slice_type,
  COUNT(*)                                              AS sessions,
  ROUND(SUM(rs.dl_bytes + rs.ul_bytes) / POW(1024, 3), 2) AS total_gb,
  ROUND(AVG(rs.dl_latency_ms), 2)                       AS avg_latency_ms
FROM `YOUR_PROJECT_ID.core_5g.pdu_session_records` rs
JOIN `YOUR_PROJECT_ID.ref.network_slices` sl ON sl.slice_sst = rs.slice_sst
WHERE rs.setup_ts >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 7 DAY)
GROUP BY rs.subscriber_id, sl.slice_type
ORDER BY total_gb DESC
LIMIT 15;
