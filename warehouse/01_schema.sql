-- 5G analytics warehouse — schema.
-- Star schema: one partitioned fact table of PDU session records from the 5G core,
-- two dimensions (RAN topology, network slices) and one pre-aggregated baseline.
-- Dataset names match the ones the Teradata migration query references, so the
-- translated GoogleSQL runs against this without edits.

CREATE SCHEMA IF NOT EXISTS `YOUR_PROJECT_ID.ref`      OPTIONS (location = 'US');
CREATE SCHEMA IF NOT EXISTS `YOUR_PROJECT_ID.ran`      OPTIONS (location = 'US');
CREATE SCHEMA IF NOT EXISTS `YOUR_PROJECT_ID.core_5g`  OPTIONS (location = 'US');
CREATE SCHEMA IF NOT EXISTS `YOUR_PROJECT_ID.analytics` OPTIONS (location = 'US');

-- ---------------------------------------------------------------------------
-- Dimension: network slices (3GPP SST values)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE TABLE `YOUR_PROJECT_ID.ref.network_slices` (
  slice_sst           INT64   NOT NULL OPTIONS (description = '3GPP Slice/Service Type'),
  slice_nm            STRING  NOT NULL OPTIONS (description = 'Internal slice name'),
  slice_type          STRING  NOT NULL OPTIONS (description = 'eMBB, URLLC, MIoT, V2X, HMTC'),
  sla_max_latency_ms  INT64   OPTIONS (description = 'Contractual downlink latency ceiling'),
  sla_min_dl_mbps     FLOAT64 OPTIONS (description = 'Downlink throughput floor, averaged over the whole session lifetime including idle time — not peak'),
  description         STRING
)
OPTIONS (description = 'Network slice catalogue keyed by 3GPP SST.');

-- ---------------------------------------------------------------------------
-- Dimension: RAN topology (gNodeB cells)
-- ---------------------------------------------------------------------------
CREATE OR REPLACE TABLE `YOUR_PROJECT_ID.ran.gnodeb_cells` (
  gnb_id            STRING  NOT NULL OPTIONS (description = 'gNodeB identifier'),
  gnb_name          STRING  NOT NULL,
  region_nm         STRING  NOT NULL,
  city              STRING,
  band              STRING  OPTIONS (description = 'NR band, e.g. n78'),
  carrier_bw_mhz    INT64,
  cell_status       STRING  OPTIONS (description = 'ACTIVE, MAINTENANCE, DECOMMISSIONED'),
  deployment_type   STRING  OPTIONS (description = 'MACRO, SMALL_CELL, INDOOR'),
  latitude          FLOAT64,
  longitude         FLOAT64,
  commissioned_date DATE
)
CLUSTER BY region_nm, gnb_id
OPTIONS (description = 'Physical 5G cell sites and their attributes.');

-- ---------------------------------------------------------------------------
-- Fact: PDU session detail records from the 5G core (SMF/UPF)
-- Partitioned by day so reports over a date range scan only what they need,
-- clustered on the two columns almost every query filters or groups on.
-- ---------------------------------------------------------------------------
CREATE OR REPLACE TABLE `YOUR_PROJECT_ID.core_5g.pdu_session_records` (
  session_id        STRING  NOT NULL,
  subscriber_id     STRING  NOT NULL,
  gnb_id            STRING  NOT NULL,
  slice_sst         INT64   NOT NULL,
  setup_ts          TIMESTAMP NOT NULL,
  duration_sec      INT64,
  release_cause     STRING  OPTIONS (description = 'NORMAL_RELEASE or a failure cause'),
  dl_bytes          INT64,
  ul_bytes          INT64,
  dl_latency_ms     FLOAT64,
  handover_attempts INT64,
  handover_failures INT64,
  rat_type          STRING  OPTIONS (description = 'NR or EUTRA'),
  pdu_session_type  STRING  OPTIONS (description = 'IPv4, IPv6, IPv4v6')
)
PARTITION BY DATE(setup_ts)
CLUSTER BY gnb_id, slice_sst
OPTIONS (description = 'One row per PDU session. Grain: session_id.');

-- ---------------------------------------------------------------------------
-- Aggregate: previous-month latency baseline, for regression detection
-- ---------------------------------------------------------------------------
CREATE OR REPLACE TABLE `YOUR_PROJECT_ID.analytics.cell_latency_baseline` (
  gnb_id              STRING NOT NULL,
  slice_sst           INT64  NOT NULL,
  baseline_month      DATE   NOT NULL OPTIONS (description = 'First day of the month'),
  baseline_latency_ms FLOAT64,
  baseline_dl_mbps    FLOAT64,
  sample_sessions     INT64
)
CLUSTER BY gnb_id
OPTIONS (description = 'Monthly per-cell, per-slice latency baseline.');
