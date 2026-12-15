"""BigQuery and Vertex AI access over their REST APIs with Application Default
Credentials — the same approach as ../../warehouse/run_sql.py, so there is no bq CLI
and no client library to install.

Everything that touches Google Cloud lives here. The rest of the server works with
the plain dicts this module returns.
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

import google.auth
import google.auth.exceptions
from google.auth.transport.requests import Request

PROJECT = os.environ.get("GOOGLE_CLOUD_PROJECT", "").strip()
LOCATION = os.environ.get("GOOGLE_CLOUD_LOCATION", "us-central1")

# Where the vector table and any report scratch live. Must be a dataset in the
# same region as the tables being reported on.
INDEX_DATASET = os.environ.get("REPORT_INDEX_DATASET", "analytics")
INDEX_TABLE = os.environ.get("REPORT_INDEX_TABLE", "schema_embeddings")

EMBED_MODEL = os.environ.get("REPORT_EMBED_MODEL", "gemini-embedding-001")
EMBED_DIMS = int(os.environ.get("REPORT_EMBED_DIMS", "768"))

# gemini-embedding-001 takes exactly one instance per request; the older
# text-embedding models take up to 250.
_BATCH_LIMIT = {"gemini-embedding-001": 1}

# A ceiling on every query this server runs, so a careless SELECT * over a large
# fact table cannot run up a bill. BigQuery rejects the job rather than truncating.
MAX_BYTES_BILLED = int(os.environ.get("REPORT_MAX_BYTES_BILLED", str(20 * 1024**3)))

INDEX_FQN = f"{PROJECT}.{INDEX_DATASET}.{INDEX_TABLE}"


class CloudError(RuntimeError):
    """An API call failed. The message carries whatever the service said."""


def require_project() -> str:
    """Return the configured project or raise a clear configuration error."""
    project = os.environ.get("GOOGLE_CLOUD_PROJECT", PROJECT).strip()
    if not project:
        raise CloudError(
            "GOOGLE_CLOUD_PROJECT is not set. Export your Google Cloud project id "
            "before starting this server."
        )
    return project


def _bq_api() -> str:
    return f"https://bigquery.googleapis.com/bigquery/v2/projects/{require_project()}"


def _vertex_api() -> str:
    return (
        f"https://{LOCATION}-aiplatform.googleapis.com/v1"
        f"/projects/{require_project()}/locations/{LOCATION}/publishers/google/models"
    )


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

_credentials = None
_auth_lock = threading.Lock()


def token() -> str:
    """A live access token. Cached, refreshed a minute before it lapses."""
    global _credentials
    with _auth_lock:
        if _credentials is None:
            try:
                _credentials, _ = google.auth.default(
                    scopes=["https://www.googleapis.com/auth/cloud-platform"]
                )
            except google.auth.exceptions.DefaultCredentialsError as err:
                raise CloudError(
                    "No Application Default Credentials. Run:\n"
                    "  gcloud auth application-default login"
                ) from err
        if not _credentials.valid or not _credentials.token:
            _credentials.refresh(Request())
        return _credentials.token


def _call(url: str, payload: dict | None = None, *, timeout: int = 300) -> dict:
    """One REST call. GET when there is no payload, POST when there is."""
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(
        url,
        data=data,
        headers={
            "Authorization": f"Bearer {token()}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as err:
        body = err.read().decode()
        try:
            message = json.loads(body)["error"]["message"]
        except (ValueError, KeyError):
            message = body[:1500] or f"HTTP {err.code}"
        raise CloudError(message) from err
    except urllib.error.URLError as err:
        raise CloudError(f"cannot reach {url.split('/')[2]}: {err.reason}") from err


# ---------------------------------------------------------------------------
# Value decoding
#
# The REST API hands back every scalar as a string inside {"f": [{"v": ...}]}
# envelopes. Decode against the schema so the rest of the server sees real ints,
# floats and bools — Excel needs the difference, and so does any arithmetic.
# ---------------------------------------------------------------------------

_INT_TYPES = {"INTEGER", "INT64"}
_FLOAT_TYPES = {"FLOAT", "FLOAT64", "NUMERIC", "BIGNUMERIC", "DECIMAL"}
_BOOL_TYPES = {"BOOLEAN", "BOOL"}


def _scalar(value: Any, field_type: str) -> Any:
    if value is None:
        return None
    if field_type in _INT_TYPES:
        return int(value)
    if field_type in _FLOAT_TYPES:
        return float(value)
    if field_type in _BOOL_TYPES:
        return value == "true" if isinstance(value, str) else bool(value)
    if field_type == "TIMESTAMP":
        # Seconds since epoch as a string; keep it numeric for the Excel writer.
        return float(value)
    return value


def _decode(value: Any, schema_field: dict) -> Any:
    if schema_field.get("mode") == "REPEATED":
        return [_decode_one(item.get("v"), schema_field) for item in (value or [])]
    return _decode_one(value, schema_field)


def _decode_one(value: Any, schema_field: dict) -> Any:
    if schema_field.get("type") in ("RECORD", "STRUCT"):
        if value is None:
            return None
        sub = schema_field.get("fields", [])
        return {
            f["name"]: _decode(cell.get("v"), f)
            for f, cell in zip(sub, value.get("f", []))
        }
    return _scalar(value, schema_field.get("type", "STRING"))


@dataclass
class QueryResult:
    """One finished query. `rows` are dicts keyed by column name."""

    columns: list[dict] = field(default_factory=list)
    rows: list[dict] = field(default_factory=list)
    total_rows: int = 0
    bytes_processed: int = 0
    cache_hit: bool = False
    job_id: str = ""
    dml_rows: int | None = None

    @property
    def column_names(self) -> list[str]:
        return [c["name"] for c in self.columns]

    @property
    def truncated(self) -> bool:
        return self.total_rows > len(self.rows)


# ---------------------------------------------------------------------------
# Querying
# ---------------------------------------------------------------------------


def list_datasets() -> list[str]:
    """Dataset ids in the project. Uses the REST list call rather than
    region-wide INFORMATION_SCHEMA, which needs grants on every dataset in the
    region — including ones this account may not be able to see."""
    api = _bq_api()
    datasets: list[str] = []
    url = f"{api}/datasets?maxResults=1000"
    while True:
        page = _call(url, timeout=120)
        for entry in page.get("datasets", []):
            datasets.append(entry["datasetReference"]["datasetId"])
        token_ = page.get("nextPageToken")
        if not token_:
            return sorted(datasets)
        url = f"{api}/datasets?maxResults=1000&pageToken={token_}"


def dry_run(sql: str) -> int:
    """Bytes this query would scan, without running it. Also a syntax check —
    an invalid query raises here, before anything is billed."""
    response = _call(
        f"{_bq_api()}/jobs",
        {
            "configuration": {
                "dryRun": True,
                "query": {"query": sql, "useLegacySql": False},
            }
        },
        timeout=120,
    )
    return int(response.get("statistics", {}).get("totalBytesProcessed", 0))


def query(sql: str, *, max_rows: int = 2000, timeout: int = 600) -> QueryResult:
    """Run a query and return decoded rows, paging until `max_rows` are in hand."""
    api = _bq_api()
    job = _call(
        f"{api}/jobs",
        {
            "configuration": {
                "query": {
                    "query": sql,
                    "useLegacySql": False,
                    "maximumBytesBilled": str(MAX_BYTES_BILLED),
                }
            }
        },
        timeout=timeout,
    )
    reference = job["jobReference"]
    job_id = reference["jobId"]
    location = reference.get("location", "US")

    page_size = min(max_rows, 10_000) or 1
    url = (
        f"{api}/queries/{job_id}"
        f"?location={location}&maxResults={page_size}&timeoutMs=60000"
    )

    deadline = time.monotonic() + timeout
    while True:
        # A failed job reports its reason here rather than at submit time.
        page = _call(url, timeout=120)
        if page.get("jobComplete"):
            break
        if time.monotonic() > deadline:
            raise CloudError(f"query {job_id} still running after {timeout}s")
        time.sleep(2)

    if page.get("errors"):
        raise CloudError(page["errors"][0].get("message", "query failed"))

    schema = page.get("schema", {}).get("fields", [])
    result = QueryResult(
        columns=[
            {
                "name": f["name"],
                "type": f.get("type", "STRING"),
                "mode": f.get("mode", "NULLABLE"),
            }
            for f in schema
        ],
        total_rows=int(page.get("totalRows", 0)),
        bytes_processed=int(page.get("totalBytesProcessed", 0)),
        cache_hit=bool(page.get("cacheHit")),
        job_id=job_id,
    )
    if "numDmlAffectedRows" in page:
        result.dml_rows = int(page["numDmlAffectedRows"])

    while True:
        for raw in page.get("rows", []):
            result.rows.append(
                {
                    f["name"]: _decode(cell.get("v"), f)
                    for f, cell in zip(schema, raw.get("f", []))
                }
            )
        token_ = page.get("pageToken")
        if not token_ or len(result.rows) >= max_rows:
            break
        page = _call(f"{url}&pageToken={token_}", timeout=120)

    del result.rows[max_rows:]
    return result


def execute(sql: str) -> QueryResult:
    """Run DDL/DML where no rows come back."""
    return query(sql, max_rows=0)


# ---------------------------------------------------------------------------
# Embeddings
# ---------------------------------------------------------------------------


def embed(texts: Sequence[str], *, task_type: str = "RETRIEVAL_DOCUMENT") -> list[list[float]]:
    """Embed a list of strings with the configured Vertex AI model.

    `task_type` matters: documents going into the index are RETRIEVAL_DOCUMENT,
    the user's question at search time is RETRIEVAL_QUERY. Using one for both
    measurably degrades recall.
    """
    if not texts:
        return []

    url = f"{_vertex_api()}/{EMBED_MODEL}:predict"
    batch_size = _BATCH_LIMIT.get(EMBED_MODEL, 100)
    vectors: list[list[float]] = []

    for start in range(0, len(texts), batch_size):
        chunk = texts[start : start + batch_size]
        payload = {
            "instances": [{"content": t, "task_type": task_type} for t in chunk],
            "parameters": {"outputDimensionality": EMBED_DIMS},
        }
        response = _retry(lambda: _call(url, payload, timeout=180))
        for prediction in response.get("predictions", []):
            vectors.append(prediction["embeddings"]["values"])

    if len(vectors) != len(texts):
        raise CloudError(
            f"{EMBED_MODEL} returned {len(vectors)} embeddings for {len(texts)} inputs"
        )
    return vectors


def _retry(call, attempts: int = 4):
    """Vertex returns 429 under concurrent load; back off rather than fail the run."""
    for attempt in range(attempts):
        try:
            return call()
        except CloudError as err:
            retryable = any(
                s in str(err).lower() for s in ("quota", "429", "resource exhausted", "503")
            )
            if not retryable or attempt == attempts - 1:
                raise
            time.sleep(2**attempt)


# ---------------------------------------------------------------------------
# SQL literal helpers
# ---------------------------------------------------------------------------


def vector_literal(values: Iterable[float]) -> str:
    """A FLOAT64 array literal. Six decimals keeps statements small without
    moving any cosine distance in the fourth significant figure."""
    return "[" + ",".join(f"{v:.6f}" for v in values) + "]"


def quote(value: str) -> str:
    """A single-quoted GoogleSQL string literal."""
    escaped = value.replace("\\", "\\\\").replace("'", "\\'").replace("\n", "\\n")
    return f"'{escaped}'"


def backtick(fqn: str) -> str:
    """Wrap a project.dataset.table name for use in a query."""
    return "`" + fqn.replace("`", "") + "`"
