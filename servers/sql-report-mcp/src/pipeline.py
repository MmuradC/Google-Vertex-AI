"""The middle stages of the pipeline: understand the prompt, inspect the schema,
profile columns for feature selection, propose cleaning rules, run the query.

Nothing here calls a language model. These are the deterministic steps the model
driving the MCP client needs done for it — the parsing it would otherwise guess
at, the profiling it cannot see, and the guardrails it should not be trusted to
apply to itself.
"""

from __future__ import annotations

import os
import re
import threading
import time
from dataclasses import dataclass, field

from bqcore import bq
import catalog

# Result sets held for the Excel step, newest last.
_CACHE: dict[str, "Report"] = {}
_CACHE_LIMIT = 12
_CACHE_LOCK = threading.Lock()
_HANDLE_SEQ = 0

# A schema read is a few free INFORMATION_SCHEMA queries, but not free in time.
_SCHEMA_TTL = 300.0
_schema_cache: tuple[float, dict[str, catalog.Table]] | None = None


@dataclass
class Report:
    """A query that has run, waiting to be written out."""

    handle: str
    prompt: str
    sql: str
    result: bq.QueryResult
    created: float = field(default_factory=time.time)


# ---------------------------------------------------------------------------
# Schema access
# ---------------------------------------------------------------------------


def schema(refresh: bool = False) -> dict[str, catalog.Table]:
    """Every table in the warehouse, keyed by fully-qualified name."""
    global _schema_cache
    if not refresh and _schema_cache and time.time() - _schema_cache[0] < _SCHEMA_TTL:
        return _schema_cache[1]
    tables = {t.fqn: t for t in catalog.harvest()}
    _schema_cache = (time.time(), tables)
    return tables


def resolve(name: str) -> catalog.Table:
    """Accept `table`, `dataset.table` or the full name, and return the table.

    This is the only way a caller-supplied identifier reaches a query, so an
    unknown name fails here rather than being interpolated into SQL.
    """
    tables = schema()
    cleaned = name.strip().strip("`")

    if cleaned in tables:
        return tables[cleaned]

    matches = [
        table
        for fqn, table in tables.items()
        if fqn.endswith(f".{cleaned}") or f"{table.dataset}.{table.name}" == cleaned
    ]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        known = ", ".join(sorted(f"{t.dataset}.{t.name}" for t in tables.values())[:20])
        raise ValueError(f"unknown table {name!r}. Known tables: {known}")
    ambiguous = ", ".join(t.fqn for t in matches)
    raise ValueError(f"{name!r} is ambiguous — could be {ambiguous}")


def resolve_column(table: catalog.Table, column: str) -> catalog.Column:
    for candidate in table.columns:
        if candidate.name == column.strip().strip("`"):
            return candidate
    names = ", ".join(c.name for c in table.columns)
    raise ValueError(f"{table.fqn} has no column {column!r}. Columns: {names}")


# ---------------------------------------------------------------------------
# Stage 3 — understanding the prompt
# ---------------------------------------------------------------------------

# Deliberately narrow. These are the phrasings whose SQL is unambiguous; anything
# subtler is left to the model rather than being guessed at here.
#
# The Turkish alternatives end in `\w*` rather than `\b` on purpose: Turkish
# agglutinates, so the noun a report asks about arrives as "günün", "haftalık",
# "ayında" rather than the bare stem, and a trailing word boundary matches none
# of them. Where a bare stem is also the prefix of an unrelated common word
# ("dün" in "dünya"), the suffixes are spelled out instead.
_WINDOWS: list[tuple[str, str, str]] = [
    (r"\blast (\d+) days?\b|\bson (\d+) g[üu]n\w*", "{col} >= TIMESTAMP(DATE_SUB(CURRENT_DATE(), INTERVAL {n} DAY))", "last {n} days"),
    (r"\blast (\d+) weeks?\b|\bson (\d+) hafta\w*", "{col} >= TIMESTAMP(DATE_SUB(CURRENT_DATE(), INTERVAL {n} WEEK))", "last {n} weeks"),
    (r"\blast (\d+) months?\b|\bson (\d+) ay\w*", "{col} >= TIMESTAMP(DATE_SUB(CURRENT_DATE(), INTERVAL {n} MONTH))", "last {n} months"),
    (r"\byesterday\b|\bd[üu]n(k[üu])?\b", "DATE({col}) = DATE_SUB(CURRENT_DATE(), INTERVAL 1 DAY)", "yesterday"),
    (r"\btoday\b|\bbug[üu]n(k[üu])?\b", "DATE({col}) = CURRENT_DATE()", "today"),
    (r"\blast week\b|\bge[çc]en hafta\w*", "{col} >= TIMESTAMP(DATE_SUB(CURRENT_DATE(), INTERVAL 1 WEEK))", "last week"),
    (r"\blast month\b|\bge[çc]en ay\w*", "DATE({col}) BETWEEN DATE_TRUNC(DATE_SUB(CURRENT_DATE(), INTERVAL 1 MONTH), MONTH) AND LAST_DAY(DATE_SUB(CURRENT_DATE(), INTERVAL 1 MONTH))", "last calendar month"),
    (r"\bthis month\b|\bbu ay\w*", "DATE({col}) >= DATE_TRUNC(CURRENT_DATE(), MONTH)", "this month so far"),
    (r"\bthis year\b|\bbu y[ıi]l\w*", "DATE({col}) >= DATE_TRUNC(CURRENT_DATE(), YEAR)", "this year so far"),
]

_AGGREGATIONS: list[tuple[str, str]] = [
    (r"\bp95\b|\b95th\b|\by[üu]zde 95\b", "APPROX_QUANTILES(x, 100)[OFFSET(95)]"),
    (r"\bp99\b|\b99th\b", "APPROX_QUANTILES(x, 100)[OFFSET(99)]"),
    (r"\bmedian\b|\bortanca\b|\bmedyan\b", "APPROX_QUANTILES(x, 2)[OFFSET(1)]"),
    (r"\baverage\b|\bavg\b|\bmean\b|\bortalama\b", "AVG(x)"),
    (r"\btotal\b|\bsum\b|\btoplam\b", "SUM(x)"),
    (r"\bcount\b|\bhow many\b|\bsay[ıi]s[ıi]\b|\bka[çc]\b|\badet\b", "COUNT(*)"),
    (r"\bdistinct\b|\bunique\b|\bbenzersiz\b|\btekil\b", "COUNT(DISTINCT x)"),
    (r"\bmax(imum)?\b|\bhighest\b|\ben y[üu]ksek\b|\bmaksimum\b", "MAX(x)"),
    (r"\bmin(imum)?\b|\blowest\b|\ben d[üu][şs][üu]k\b", "MIN(x)"),
    (r"\brate\b|\bratio\b|\bpercent\b|\boran[ıi]?\b|\by[üu]zde\b", "SAFE_DIVIDE(SUM(a), SUM(b))"),
]

_TOP_N = re.compile(r"\b(?:top|first|en (?:[çc]ok|fazla|y[üu]ksek)|ilk)\s+(\d+)\b", re.I)
_BARE_N = re.compile(r"\b(\d+)\s+(?:rows?|sat[ıi]r)\b", re.I)


def understand(prompt: str) -> dict:
    """Pull out what can be read off the prompt without guessing.

    Everything returned is evidence, not a decision: the model still chooses the
    metrics and dimensions. What this removes is the busywork it gets wrong —
    silently dropping a "last 7 days" that the user did say, or inventing a
    LIMIT the user did not.
    """
    text = prompt.lower()
    findings: dict = {"prompt": prompt}

    windows = []
    for pattern, template, label in _WINDOWS:
        match = re.search(pattern, text, re.I)
        if not match:
            continue
        number = next((g for g in match.groups() if g and g.isdigit()), None)
        windows.append(
            {
                "matched": match.group(0).strip(),
                "predicate": template.replace("{n}", number or ""),
                "means": label.replace("{n}", number or ""),
            }
        )
    findings["time_window"] = windows[0] if windows else None
    if len(windows) > 1:
        findings["other_time_windows"] = windows[1:]

    findings["aggregations"] = [
        {"matched": re.search(p, text, re.I).group(0).strip(), "sql": sql}
        for p, sql in _AGGREGATIONS
        if re.search(p, text, re.I)
    ]

    limit = _TOP_N.search(prompt) or _BARE_N.search(prompt)
    findings["row_limit"] = int(limit.group(1)) if limit else None

    findings["unresolved"] = [
        label
        for label, present in (
            ("metric — what is being measured", bool(findings["aggregations"])),
            ("time window", bool(windows)),
        )
        if not present
    ]
    return findings


# ---------------------------------------------------------------------------
# Stage 5 — schema inspection
# ---------------------------------------------------------------------------


def _join_hints(tables: list[catalog.Table]) -> list[dict]:
    """Columns of the same name and type in more than one table. A shared name
    is a strong hint, not proof — the model still has to agree the join means
    something."""
    by_column: dict[tuple[str, str], list[str]] = {}
    for table in tables:
        for column in table.columns:
            by_column.setdefault((column.name, column.data_type), []).append(table.fqn)

    hints = []
    for (name, data_type), owners in sorted(by_column.items()):
        if len(owners) > 1:
            hints.append({"column": name, "type": data_type, "tables": owners})
    return hints


def inspect(names: list[str], *, sample_values: bool = True) -> dict:
    """Full schema for the chosen tables, plus the domain values behind the
    low-cardinality columns.

    The sample values are the point. A model that cannot see that `release_cause`
    holds `NORMAL_RELEASE` will filter on `'SUCCESS'`, get an empty result, and
    have no way to tell that from a genuinely empty report.
    """
    tables = [resolve(name) for name in names]
    payload: dict = {
        "tables": [
            {
                "fqn": table.fqn,
                "description": table.description,
                "rows": table.row_count,
                "bytes": table.size_bytes,
                "partitioned_by": table.partition_columns,
                "clustered_by": table.cluster_columns,
                "columns": [
                    {
                        "name": column.name,
                        "type": column.data_type,
                        "required": not column.nullable,
                        "description": column.description,
                    }
                    for column in table.columns
                ],
            }
            for table in tables
        ],
        "join_hints": _join_hints(tables),
    }

    if sample_values:
        for table, entry in zip(tables, payload["tables"]):
            try:
                entry["domains"] = domains(table)
            except bq.CloudError as err:
                entry["domains_error"] = str(err)
    return payload


# Above this, a column is an identifier or a measure rather than a category, and
# listing its values tells the model nothing it can filter on.
_CATEGORY_MAX_DISTINCT = 40

# Profiling reads every row of the table, which is fine for a fact table of this
# size and ruinous for one a thousand times larger. Past this, sample instead.
_FULL_SCAN_LIMIT = int(os.environ.get("REPORT_PROFILE_SCAN_LIMIT", str(2 * 1024**3)))


def _source(table: catalog.Table) -> tuple[str, str | None]:
    """The FROM clause to profile this table with, and a caveat if it sampled."""
    reference = bq.backtick(table.fqn)
    if table.size_bytes <= _FULL_SCAN_LIMIT or not table.size_bytes:
        return reference, None
    percent = max(1, min(50, round(_FULL_SCAN_LIMIT / table.size_bytes * 100)))
    return (
        f"{reference} TABLESAMPLE SYSTEM ({percent} PERCENT)",
        f"profiled on a {percent}% sample — {table.size_bytes / 1024**3:.1f} GiB "
        f"is too large to scan whole; counts are estimates",
    )


def domains(table: catalog.Table) -> dict:
    """Distinct values of the categorical columns, and the range of the dates.

    One query per table: every column is profiled in the same scan.
    """
    categorical = [
        c for c in table.columns if c.data_type in ("STRING", "BOOL", "BOOLEAN")
    ]
    temporal = [
        c
        for c in table.columns
        if c.data_type in ("DATE", "DATETIME", "TIMESTAMP")
    ]
    if not categorical and not temporal:
        return {}

    selects = []
    for column in categorical:
        name = f"`{column.name}`"
        selects.append(
            f"APPROX_COUNT_DISTINCT({name}) AS `d__{column.name}`, "
            f"ARRAY_AGG(DISTINCT CAST({name} AS STRING) IGNORE NULLS "
            f"  ORDER BY CAST({name} AS STRING) LIMIT {_CATEGORY_MAX_DISTINCT}) "
            f"  AS `v__{column.name}`"
        )
    for column in temporal:
        name = f"`{column.name}`"
        selects.append(
            f"CAST(MIN({name}) AS STRING) AS `lo__{column.name}`, "
            f"CAST(MAX({name}) AS STRING) AS `hi__{column.name}`"
        )

    source, caveat = _source(table)
    row = bq.query(f"SELECT {', '.join(selects)} FROM {source}", max_rows=1).rows
    if not row:
        return {}
    row = row[0]

    result: dict = {"_sampled": caveat} if caveat else {}
    for column in categorical:
        distinct = row.get(f"d__{column.name}") or 0
        entry: dict = {"distinct": distinct}
        if 0 < distinct <= _CATEGORY_MAX_DISTINCT:
            entry["values"] = row.get(f"v__{column.name}") or []
        else:
            entry["note"] = (
                f"{distinct:,} distinct values — too many to list, but still fine "
                "to GROUP BY or to filter on a value you already know"
            )
        result[column.name] = entry
    for column in temporal:
        result[column.name] = {
            "min": row.get(f"lo__{column.name}"),
            "max": row.get(f"hi__{column.name}"),
        }
    return result


# ---------------------------------------------------------------------------
# Stage 7 — feature selection
# ---------------------------------------------------------------------------

# A column this empty cannot carry a report, whatever it is called.
_NULL_REJECT = 0.95
_NULL_WARN = 0.30


def profile(table_name: str, columns: list[str] | None = None) -> dict:
    """Measure the candidate columns so the choice between them is evidence-based.

    Null rate, distinct count and — for numerics — the quartiles that the
    cleaning stage needs to bound outliers. One scan for the whole table.
    """
    table = resolve(table_name)
    chosen = (
        [resolve_column(table, c) for c in columns] if columns else list(table.columns)
    )
    if not chosen:
        return {"table": table.fqn, "columns": []}

    selects = ["COUNT(*) AS row_total"]
    numeric: set[str] = set()
    for column in chosen:
        name = f"`{column.name}`"
        selects.append(f"COUNTIF({name} IS NULL) AS `n__{column.name}`")
        selects.append(f"APPROX_COUNT_DISTINCT({name}) AS `d__{column.name}`")
        if column.data_type in ("INT64", "FLOAT64", "NUMERIC", "BIGNUMERIC"):
            numeric.add(column.name)
            selects.append(f"APPROX_QUANTILES({name}, 100) AS `q__{column.name}`")

    source, caveat = _source(table)
    row = bq.query(f"SELECT {', '.join(selects)} FROM {source}", max_rows=1).rows[0]
    total = row["row_total"] or 0

    report = []
    for column in chosen:
        nulls = row.get(f"n__{column.name}") or 0
        distinct = row.get(f"d__{column.name}") or 0
        null_rate = nulls / total if total else 0.0

        entry = {
            "column": column.name,
            "type": column.data_type,
            "description": column.description,
            "null_rate": round(null_rate, 4),
            "distinct": distinct,
        }

        if column.name in numeric:
            quantiles = row.get(f"q__{column.name}") or []
            if len(quantiles) >= 101:
                entry["min"] = quantiles[0]
                entry["p25"] = quantiles[25]
                entry["median"] = quantiles[50]
                entry["p75"] = quantiles[75]
                entry["p99"] = quantiles[99]
                entry["max"] = quantiles[100]

        if null_rate >= _NULL_REJECT:
            entry["verdict"] = "drop"
            entry["why"] = f"{null_rate:.0%} null — nothing to report on"
        elif distinct <= 1 and total:
            entry["verdict"] = "drop"
            entry["why"] = "single value across every row — carries no information"
        elif null_rate >= _NULL_WARN:
            entry["verdict"] = "keep with care"
            entry["why"] = (
                f"{null_rate:.0%} null — an AVG silently skips those rows, "
                "so say whether they should count as zero"
            )
        elif distinct == total and total > 100:
            entry["verdict"] = "keep as identifier"
            entry["why"] = "unique per row — a key, not a dimension or a measure"
        else:
            entry["verdict"] = "keep"

        report.append(entry)

    measured = {"table": table.fqn, "rows": total, "columns": report}
    if caveat:
        measured["sampled"] = caveat
    return measured


# ---------------------------------------------------------------------------
# Stage 8 — cleaning
# ---------------------------------------------------------------------------


def cleaning_plan(table_name: str, columns: list[str] | None = None) -> dict:
    """Cleaning rules derived from what the data actually looks like.

    Returned as SQL fragments with a stated reason each, for the model to apply
    or reject. Nothing is applied here — a rule that drops rows has to be a
    visible decision, not something a tool did quietly on the way past.
    """
    measured = profile(table_name, columns)
    table = resolve(table_name)
    total = measured["rows"]
    rules: list[dict] = []

    for entry in measured["columns"]:
        name = entry["column"]
        if entry["verdict"] == "drop":
            rules.append(
                {
                    "kind": "exclude_column",
                    "column": name,
                    "reason": entry["why"],
                    "sql": f"-- leave `{name}` out of the SELECT list",
                }
            )
            continue

        if entry["null_rate"] >= _NULL_WARN:
            rules.append(
                {
                    "kind": "null_handling",
                    "column": name,
                    "reason": f"{entry['null_rate']:.0%} of rows are null",
                    "sql": f"IFNULL(`{name}`, 0) AS `{name}`",
                    "alternative": f"`{name}` IS NOT NULL  -- if those rows should not count at all",
                }
            )

        # An outlier bound is only meaningful when the tail is genuinely far
        # from the body of the distribution.
        #
        # Measured as differences, never as a ratio of max to p99. A ratio test
        # inverts on a column that is entirely negative — signal strength in dBm
        # runs about -72 to -119, and `max > p99 * 3` reads -72 > -217 as a
        # heavy tail on a perfectly well-behaved column, then proposes a clip
        # that would discard 99% of the rows.
        if "p99" in entry and entry.get("max") is not None:
            p99, maximum, median = entry["p99"], entry["max"], entry["median"]
            spread = p99 - median
            excess = maximum - p99

            if spread > 0:
                heavy = excess > 2 * spread
                margin = f"{excess / spread:,.0f}x the p50-p99 spread"
            else:
                # No dispersion in the body at all: every value up to the p99 is
                # the same. Anything above it is a tail, but a 0/1 flag is not
                # worth a rule.
                heavy = excess > 0 and entry["distinct"] > 2
                margin = "and the body of the distribution is a single value"

            if heavy:
                rules.append(
                    {
                        "kind": "outlier",
                        "column": name,
                        "reason": (
                            f"max {maximum:,.2f} sits {excess:,.2f} above the p99 "
                            f"{p99:,.2f} — {margin}, so a plain AVG follows the "
                            f"handful of extreme rows rather than the typical one"
                        ),
                        "sql": f"`{name}` <= {p99}  -- clip at p99",
                        "alternative": f"APPROX_QUANTILES(`{name}`, 100)[OFFSET(50)]  -- or report the median instead",
                    }
                )

    # A status-like column with an obviously non-live value is worth surfacing.
    try:
        table_domains = domains(table)
    except bq.CloudError:
        table_domains = {}

    for column in table.columns:
        if column.data_type != "STRING":
            continue
        if not re.search(r"status|state|is_|flag|type", column.name, re.I):
            continue
        values = table_domains.get(column.name, {}).get("values") or []
        dead = [
            v
            for v in values
            if re.fullmatch(
                r"(?i)(decommissioned|inactive|deleted|retired|disabled|test|unknown)", v
            )
        ]
        if dead and len(values) > len(dead):
            listed = ", ".join(bq.quote(v) for v in dead)
            rules.append(
                {
                    "kind": "status_filter",
                    "column": column.name,
                    "reason": f"`{column.name}` includes {', '.join(dead)} rows",
                    "sql": f"`{column.name}` NOT IN ({listed})",
                    "alternative": "-- keep them if the report is meant to cover the whole estate",
                }
            )

    grain = [c.name for c in table.columns if re.fullmatch(r"(?i)(.+_)?id", c.name)]
    if grain:
        rules.append(
            {
                "kind": "duplicates",
                "column": grain[0],
                "reason": f"`{grain[0]}` looks like the grain of this table",
                "sql": (
                    f"QUALIFY ROW_NUMBER() OVER (PARTITION BY `{grain[0]}` "
                    f"ORDER BY `{grain[0]}`) = 1  -- only if duplicates are real"
                ),
                "check": (
                    f"SELECT COUNT(*) - COUNT(DISTINCT `{grain[0]}`) AS duplicate_rows "
                    f"FROM {bq.backtick(table.fqn)}"
                ),
            }
        )

    return {
        "table": table.fqn,
        "rows": total,
        "rules": rules,
        "note": (
            "Nothing has been applied. Each rule is a choice with a consequence "
            "for the numbers — decide, and say in the report which ones you took."
        ),
    }


# ---------------------------------------------------------------------------
# Stage 9 — running it
# ---------------------------------------------------------------------------

_WRITES = re.compile(
    r"^\s*(INSERT|UPDATE|DELETE|MERGE|TRUNCATE|DROP|CREATE|ALTER|GRANT|REVOKE)\b",
    re.I | re.M,
)


def run(prompt: str, sql: str, *, max_rows: int = 5000) -> Report:
    """Validate, cost and execute a report query, then hold the rows for export.

    The dry run is not just a cost check — it is the only syntax check that
    happens before anything is billed, and it catches the wrong-table and
    wrong-column mistakes that this pipeline is most prone to.
    """
    if _WRITES.search(sql):
        raise ValueError(
            "this server runs SELECT only — the statement asks to modify data"
        )

    scanned = bq.dry_run(sql)
    if scanned > bq.MAX_BYTES_BILLED:
        raise ValueError(
            f"query would scan {scanned / 1024**3:.1f} GiB, over the "
            f"{bq.MAX_BYTES_BILLED / 1024**3:.1f} GiB ceiling. Narrow the time "
            f"range or the columns, or raise REPORT_MAX_BYTES_BILLED."
        )

    result = bq.query(sql, max_rows=max_rows)

    with _CACHE_LOCK:
        global _HANDLE_SEQ
        _HANDLE_SEQ += 1
        report = Report(
            handle=f"report_{_HANDLE_SEQ}", prompt=prompt, sql=sql, result=result
        )
        _CACHE[report.handle] = report
        for stale in sorted(_CACHE, key=lambda h: _CACHE[h].created)[:-_CACHE_LIMIT]:
            del _CACHE[stale]

    return report


def fetch(handle: str) -> Report:
    with _CACHE_LOCK:
        if handle not in _CACHE:
            known = ", ".join(sorted(_CACHE)) or "none"
            raise ValueError(f"no result named {handle!r}. Held right now: {known}")
        return _CACHE[handle]


def held() -> list[Report]:
    """Results still available to export, newest first."""
    with _CACHE_LOCK:
        return sorted(_CACHE.values(), key=lambda r: r.created, reverse=True)
