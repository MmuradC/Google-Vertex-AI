-- Teradata: nightly revenue report by region.
-- Uses several constructs that have no direct GoogleSQL equivalent.
CREATE MULTISET VOLATILE TABLE recent_orders AS (
    SEL
        o.order_id,
        o.customer_id,
        o.region_cd,
        o.order_ts,
        o.amount
    FROM sales.orders o
    WHERE o.order_ts >= ADD_MONTHS(CURRENT_DATE, -3)
) WITH DATA PRIMARY INDEX (order_id) ON COMMIT PRESERVE ROWS;

SEL
    r.region_nm,
    COUNT(DISTINCT ro.customer_id) AS customers,
    ZEROIFNULL(SUM(ro.amount))     AS revenue,
    CAST(SUM(ro.amount) AS DECIMAL(18,2)) / NULLIFZERO(COUNT(*)) AS avg_order,
    RANK() OVER (ORDER BY SUM(ro.amount) DESC) AS revenue_rank
FROM recent_orders ro
INNER JOIN ref.regions r
    ON r.region_cd = ro.region_cd
WHERE ro.amount > 0
GROUP BY 1
HAVING SUM(ro.amount) > 10000
QUALIFY revenue_rank <= 20
ORDER BY revenue DESC;
