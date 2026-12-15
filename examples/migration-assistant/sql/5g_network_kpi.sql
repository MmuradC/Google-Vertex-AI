-- Teradata: nightly 5G RAN performance report by cell and network slice.
-- Sources: PDU session detail records from the 5G core (SMF/UPF), joined to RAN
-- topology and the previous month's baseline for regression detection.
CREATE MULTISET VOLATILE TABLE recent_sessions AS (
    SEL
        s.session_id,
        s.subscriber_id,
        s.gnb_id,
        s.slice_sst,
        s.setup_ts,
        s.duration_sec,
        s.release_cause,
        s.dl_bytes,
        s.ul_bytes,
        s.dl_latency_ms,
        s.handover_attempts,
        s.handover_failures
    FROM core_5g.pdu_session_records s
    WHERE s.setup_ts >= CURRENT_DATE - 7
      AND s.duration_sec > 0
) WITH DATA PRIMARY INDEX (session_id) ON COMMIT PRESERVE ROWS;

SEL
    g.region_nm,
    g.gnb_name,
    OREPLACE(sl.slice_nm, '_', ' ')                      AS slice_label,
    CASE rs.slice_sst
        WHEN 1 THEN 'eMBB'
        WHEN 2 THEN 'URLLC'
        WHEN 3 THEN 'mMTC'
        ELSE 'other'
    END                                                  AS slice_type,
    COUNT(*)                                             AS sessions,
    COUNT(DISTINCT rs.subscriber_id)                     AS subscribers,
    CAST(ZEROIFNULL(SUM(rs.dl_bytes + rs.ul_bytes)) / 1000000000 AS DECIMAL(18,2))
                                                         AS total_gb,
    CAST(SUM(rs.dl_bytes) * 8.0 / 1000000
         / NULLIFZERO(SUM(rs.duration_sec)) AS DECIMAL(18,3))
                                                         AS avg_dl_mbps,
    CAST(AVG(rs.dl_latency_ms) AS DECIMAL(18,2))         AS avg_latency_ms,
    MAX(rs.dl_latency_ms)                                AS peak_latency_ms,
    CAST(100.0 * (1 - ZEROIFNULL(SUM(rs.handover_failures))
         / NULLIFZERO(SUM(rs.handover_attempts))) AS DECIMAL(5,2))
                                                         AS handover_success_pct,
    CAST(100.0 * SUM(CASE WHEN rs.release_cause <> 'NORMAL_RELEASE' THEN 1 ELSE 0 END)
         / NULLIFZERO(COUNT(*)) AS DECIMAL(5,2))         AS abnormal_release_pct,
    CAST(AVG(rs.dl_latency_ms) - ZEROIFNULL(AVG(b.baseline_latency_ms)) AS DECIMAL(18,2))
                                                         AS latency_drift_ms,
    RANK() OVER (PARTITION BY g.region_nm ORDER BY AVG(rs.dl_latency_ms) DESC)
                                                         AS worst_latency_rank
FROM recent_sessions rs
INNER JOIN ran.gnodeb_cells g
    ON g.gnb_id = rs.gnb_id
INNER JOIN ref.network_slices sl
    ON sl.slice_sst = rs.slice_sst
LEFT OUTER JOIN analytics.cell_latency_baseline b
    ON b.gnb_id = rs.gnb_id
   AND b.slice_sst = rs.slice_sst
   AND b.baseline_month = ADD_MONTHS(CURRENT_DATE, -1)
WHERE g.cell_status = 'ACTIVE'
GROUP BY 1, 2, 3, 4
HAVING COUNT(*) >= 100
QUALIFY worst_latency_rank <= 10
ORDER BY g.region_nm, worst_latency_rank;
