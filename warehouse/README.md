# 5G analytics warehouse (BigQuery)

A working star-schema warehouse for 5G network analytics with generated sample data
and eight analytical queries. Everything is built by SQL and nothing needs to be uploaded.
SQL files use the `YOUR_PROJECT_ID` placeholder; `run_sql.py` replaces it with
`GOOGLE_CLOUD_PROJECT` (or `--project`) before submitting the script.

## Model

```
core_5g.pdu_session_records   fact    150,000 rows   partitioned by DATE(setup_ts)
                                                     clustered by gnb_id, slice_sst
core_5g.session_detail_records fact   500,000 rows   30 columns, 90 days
                                                     clustered by gnb_id, slice_sst, device_vendor
ran.gnodeb_cells              dim          60 rows   clustered by region_nm, gnb_id
ref.network_slices            dim           5 rows
analytics.cell_latency_baseline agg       195 rows   last month's per-cell baseline
analytics.schema_embeddings   index         5 rows   RAG index, built by ../servers/sql-report-mcp
```

The fact grain is one PDU session. Partitioning by day means a 7-day report scans about
1 MB instead of the whole table; clustering on `gnb_id` and `slice_sst` covers the two
columns nearly every query groups on.

Dataset names deliberately match the ones referenced by the Teradata query in
`../examples/migration-assistant/sql/5g_network_kpi.sql`, so the migrated GoogleSQL runs here.

## Build it

```bash
export GOOGLE_CLOUD_PROJECT=your-project-id
VP="../examples/migration-assistant/.venv/bin/python"
$VP run_sql.py 01_schema.sql
$VP run_sql.py 02_seed.sql
$VP run_sql.py 04_wide_fact.sql   # optional: the 500k x 30 evaluation table
```

`run_sql.py` talks to the BigQuery REST API using Application Default Credentials, so
no `bq` CLI is needed. `02_seed.sql` truncates before loading, so it is safe to re-run.

## View it

```bash
$VP run_sql.py 03_queries.sql --statement 2
```

Or paste any block into the console:
<https://console.cloud.google.com/bigquery?project=your-project-id>

| # | Query |
| --- | --- |
| 1 | Warehouse overview — row counts, date range, total traffic |
| 2 | Nightly KPI report by region and slice (throughput, p95 latency, handover, failures) |
| 3 | Worst cells — latency regression vs last month's baseline, using `QUALIFY` |
| 4 | SLA compliance per slice, latency and throughput |
| 5 | Daily traffic and latency trend |
| 6 | Busy hour — traffic distribution across the day |
| 7 | Failure breakdown by cause and cell type |
| 8 | Top data-consuming subscribers |

## What the generated data contains

The traffic model is shaped so the queries find real signal rather than uniform noise:

- **Slice mix** — eMBB 55%, MIoT 20%, URLLC 12%, V2X 8%, HMTC 5%, each with its own
  latency band, session length and data volume.
- **Busy hour** — 30% of sessions land between 19:00 and 22:59, giving those hours ~3.5×
  the traffic and about 12 ms more latency.
- **Degraded cells** — every 17th cell runs at 1.9× latency with 4× the failure rate, so
  query 3 has genuine outliers to rank.
- **Subscribers** — 40,000 of them across 150,000 sessions, so repeat usage is visible.

Total volume is ~52 TB across 30 days and 60 cells. Query cost is trivial: the heaviest
query here scans 8 MB, against a 1 TB/month free tier.

## The wide evaluation table

`04_wide_fact.sql` builds `core_5g.session_detail_records` — 500,000 sessions
over 90 days at 30 columns, with radio conditions and device class that the
narrow fact table does not carry. It exists to evaluate the report pipeline in
`../servers/sql-report-mcp`, so it is deliberately not clean:

| Column | Defect | What should catch it |
| --- | --- | --- |
| `session_id` | ~1,000 ids delivered twice | duplicate check |
| `dl_latency_ms` | 0.08% of rows at 8-30x normal (max is 47x the p99) | outlier rule |
| `jitter_ms` | ~35% null — probes cover part of the estate | keep-with-care |
| `volte_indicator` | ~97% null — voice sessions only | drop |
| `billing_zone` | one value in every row, ETL never filled it | drop |
| `record_status` | TEST, UNKNOWN, INVALID, AMENDED rows mixed in | status filter |

None of these announce themselves. Averaging `dl_latency_ms` straight returns a
number that is roughly a third too high, counting sessions without
de-duplicating overstates them by 0.2%, and neither produces an error.

The traffic model matches `02_seed.sql` — same slice mix, same evening busy
hour, same degraded every-17th cell — so reports over the two fact tables agree.

## Running the migrated Teradata report against it

The whole point of matching the dataset names. The migration service's output needed two
fixes before it would run, and both are worth knowing about:

**1. Type mismatch — the translation does not compile.**

```
No matching signature for operator >= for argument types: TIMESTAMP, DATE
```

Teradata's `CURRENT_DATE - 7` was translated to `date_sub(current_date(), interval 7 DAY)`,
which returns a DATE, but `setup_ts` is a TIMESTAMP. The translator had no metadata file
describing the source schema, so it could not know the column type. Wrapping it in
`TIMESTAMP(...)` fixes it.

**2. Semantic mismatch — it compiles but returns wrong numbers.**

The legacy query joins the baseline on `baseline_month = ADD_MONTHS(CURRENT_DATE, -1)`,
which is *the same day last month*. This warehouse stores `baseline_month` as the first
day of the month, which is the correct convention for a monthly aggregate. The join
silently matches nothing, `ZEROIFNULL` turns the missing baseline into 0, and
`latency_drift_ms` comes out equal to `avg_latency_ms` — a plausible-looking number that
is entirely wrong.

That second one is the more dangerous kind: no error, no warning, just a bad report. It
is also the kind of thing a syntax translator cannot catch, because both sides are valid
SQL. Generate a metadata file and diff results against the source system before trusting
any migrated report.

## Tear it down

The wide evaluation table on its own, leaving the rest of the warehouse alone:

```sql
DROP TABLE `YOUR_PROJECT_ID.core_5g.session_detail_records`;
```

Everything:

```sql
DROP SCHEMA `YOUR_PROJECT_ID.core_5g`   CASCADE;
DROP SCHEMA `YOUR_PROJECT_ID.ran`       CASCADE;
DROP SCHEMA `YOUR_PROJECT_ID.ref`       CASCADE;
DROP SCHEMA `YOUR_PROJECT_ID.analytics` CASCADE;
```
