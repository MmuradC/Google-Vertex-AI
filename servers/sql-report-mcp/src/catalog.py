"""Schema harvest and the RAG vector table.

Stage 4 of the pipeline. Every table in the warehouse becomes one document —
its description plus the name, type and description of every column — which is
embedded once and stored in a BigQuery table. Retrieval is a `VECTOR_SEARCH`
against that table with the user's prompt embedded at query time.

Indexing at table grain rather than column grain is deliberate: what the next
stage needs to decide is *which tables to query*, and folding the column
vocabulary into the table's document still lets a prompt like "handover
failures" find the fact table that has a `handover_failures` column.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from bqcore import bq

# Datasets that hold BigQuery's own machinery rather than user data.
SKIP_DATASETS = {"INFORMATION_SCHEMA"}

# Rows per INSERT statement. Each row carries a 768-float array of about 7 KB
# as text, and BigQuery caps a query at 1 MB.
_INSERT_CHUNK = 80


@dataclass
class Column:
    name: str
    data_type: str
    description: str | None = None
    nullable: bool = True
    is_partitioning: bool = False
    cluster_position: int | None = None

    def render(self) -> str:
        bits = [f"{self.name} ({self.data_type}"]
        if not self.nullable:
            bits.append(", required")
        bits.append(")")
        line = "".join(bits)
        if self.is_partitioning:
            line += " [partition key]"
        if self.cluster_position:
            line += f" [cluster {self.cluster_position}]"
        if self.description:
            line += f" — {self.description}"
        return line


@dataclass
class Table:
    dataset: str
    name: str
    table_type: str = "BASE TABLE"
    description: str | None = None
    row_count: int = 0
    size_bytes: int = 0
    columns: list[Column] = field(default_factory=list)

    @property
    def fqn(self) -> str:
        return f"{bq.PROJECT}.{self.dataset}.{self.name}"

    @property
    def partition_columns(self) -> list[str]:
        return [c.name for c in self.columns if c.is_partitioning]

    @property
    def cluster_columns(self) -> list[str]:
        clustered = [c for c in self.columns if c.cluster_position]
        return [c.name for c in sorted(clustered, key=lambda c: c.cluster_position or 0)]

    def document(self) -> str:
        """The full rendering, shown to the model as the schema summary."""
        lines = [
            f"Table: {self.fqn}",
            f"Dataset: {self.dataset}",
        ]
        if self.table_type != "BASE TABLE":
            lines.append(f"Type: {self.table_type}")
        if self.description:
            lines.append(f"Description: {self.description}")
        lines.append(f"Rows: {self.row_count:,}")
        if self.partition_columns:
            lines.append(f"Partitioned by: {', '.join(self.partition_columns)}")
        if self.cluster_columns:
            lines.append(f"Clustered by: {', '.join(self.cluster_columns)}")
        lines.append("Columns:")
        lines.extend(f"- {c.render()}" for c in self.columns)
        return "\n".join(lines)

    def embedding_text(self) -> str:
        """What actually gets embedded — deliberately not `document()`.

        Row counts, partition keys and type annotations are what the model needs
        once a table is chosen, but in an embedding they are noise: every table
        carries them, so they pull all the vectors toward a common centre and
        bury the few tokens that distinguish one table from another. This keeps
        the meaning-bearing text — the descriptions and the column names — and
        drops the bookkeeping.
        """
        parts = [f"{self.dataset} {self.name}".replace("_", " ")]
        if self.description:
            parts.append(self.description)
        for column in self.columns:
            words = column.name.replace("_", " ")
            parts.append(f"{words}: {column.description}" if column.description else words)
        return "\n".join(parts)

    def lexical_text(self) -> str:
        """Everything a prompt token could legitimately match on."""
        pieces = [self.dataset, self.name, self.description or ""]
        pieces += [f"{c.name} {c.description or ''}" for c in self.columns]
        return " ".join(pieces).lower()


# ---------------------------------------------------------------------------
# Harvest
# ---------------------------------------------------------------------------


def _unquote(option_value: str | None) -> str | None:
    """TABLE_OPTIONS stores option_value as a SQL literal, quotes and all."""
    if not option_value:
        return None
    text = option_value.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        try:
            return json.loads(text) if text[0] == '"' else text[1:-1]
        except ValueError:
            return text[1:-1]
    return text


def _union(datasets: list[str], template: str) -> str:
    """INFORMATION_SCHEMA is dataset-scoped, so fan one query across datasets.
    These views are free to query, whatever the number of datasets."""
    return "\nUNION ALL\n".join(template.format(ds=ds) for ds in datasets)


def harvest(datasets: list[str] | None = None) -> list[Table]:
    """Read the live schema. Three INFORMATION_SCHEMA queries, all free."""
    if datasets is None:
        datasets = [d for d in bq.list_datasets() if d not in SKIP_DATASETS]
    if not datasets:
        return []

    tables: dict[str, Table] = {}

    rows = bq.query(
        _union(
            datasets,
            """
            SELECT t.table_schema, t.table_name, t.table_type,
                   (SELECT o.option_value
                      FROM `{{p}}.{ds}.INFORMATION_SCHEMA.TABLE_OPTIONS` o
                     WHERE o.table_name = t.table_name
                       AND o.option_name = 'description') AS description
              FROM `{{p}}.{ds}.INFORMATION_SCHEMA.TABLES` t
            """,
        ).replace("{p}", bq.PROJECT),
        max_rows=10_000,
    ).rows

    for row in rows:
        table = Table(
            dataset=row["table_schema"],
            name=row["table_name"],
            table_type=row["table_type"],
            description=_unquote(row["description"]),
        )
        # The index describes the warehouse; it is not part of it.
        if table.fqn == bq.INDEX_FQN:
            continue
        tables[table.fqn] = table

    column_rows = bq.query(
        _union(
            datasets,
            """
            SELECT c.table_schema, c.table_name, c.column_name, c.ordinal_position,
                   c.data_type, c.is_nullable, c.is_partitioning_column,
                   c.clustering_ordinal_position,
                   (SELECT p.description
                      FROM `{{p}}.{ds}.INFORMATION_SCHEMA.COLUMN_FIELD_PATHS` p
                     WHERE p.table_name = c.table_name
                       AND p.field_path = c.column_name) AS description
              FROM `{{p}}.{ds}.INFORMATION_SCHEMA.COLUMNS` c
            """,
        ).replace("{p}", bq.PROJECT)
        + "\nORDER BY table_schema, table_name, ordinal_position",
        max_rows=100_000,
    ).rows

    for row in column_rows:
        table = tables.get(f"{bq.PROJECT}.{row['table_schema']}.{row['table_name']}")
        if table is None:
            continue
        table.columns.append(
            Column(
                name=row["column_name"],
                data_type=row["data_type"],
                description=row["description"],
                nullable=row["is_nullable"] == "YES",
                is_partitioning=row["is_partitioning_column"] == "YES",
                cluster_position=row["clustering_ordinal_position"],
            )
        )

    # Row counts. __TABLES__ carries them without scanning anything; the
    # region-level TABLE_STORAGE view needs grants this may not have.
    for dataset in datasets:
        try:
            sizes = bq.query(
                f"SELECT table_id, row_count, size_bytes "
                f"FROM `{bq.PROJECT}.{dataset}.__TABLES__`",
                max_rows=10_000,
            ).rows
        except bq.CloudError:
            continue
        for row in sizes:
            table = tables.get(f"{bq.PROJECT}.{dataset}.{row['table_id']}")
            if table:
                table.row_count = row["row_count"] or 0
                table.size_bytes = row["size_bytes"] or 0

    return sorted(tables.values(), key=lambda t: (t.dataset, t.name))


# ---------------------------------------------------------------------------
# The vector table
# ---------------------------------------------------------------------------

_COLUMNS = (
    "object_id, dataset_id, table_id, table_type, description, row_count, "
    "column_count, doc_text, lexical_text, embedding, embed_model, indexed_at"
)

_CREATE = f"""
CREATE OR REPLACE TABLE {bq.backtick(bq.INDEX_FQN)} (
  object_id    STRING  NOT NULL OPTIONS (description = 'project.dataset.table'),
  dataset_id   STRING  NOT NULL,
  table_id     STRING  NOT NULL,
  table_type   STRING,
  description  STRING,
  row_count    INT64,
  column_count INT64,
  doc_text     STRING  OPTIONS (description = 'Full schema rendering, shown on a hit'),
  lexical_text STRING  OPTIONS (description = 'Lowercased match surface for keyword scoring'),
  embedding    ARRAY<FLOAT64> OPTIONS (description = 'Vertex AI embedding of the table'),
  embed_model  STRING,
  indexed_at   TIMESTAMP
)
OPTIONS (description = 'RAG index over this warehouse schema, one row per table.')
"""


def build_index(datasets: list[str] | None = None) -> dict:
    """Harvest the schema, embed one document per table, replace the index."""
    tables = harvest(datasets)
    if not tables:
        return {"tables": 0, "datasets": datasets or [], "table": bq.INDEX_FQN}

    vectors = bq.embed(
        [t.embedding_text() for t in tables], task_type="RETRIEVAL_DOCUMENT"
    )

    bq.execute(_CREATE)

    for start in range(0, len(tables), _INSERT_CHUNK):
        chunk = list(zip(tables[start : start + _INSERT_CHUNK], vectors[start:]))
        values = ",\n".join(
            "({}, {}, {}, {}, {}, {}, {}, {}, {}, {}, {}, CURRENT_TIMESTAMP())".format(
                bq.quote(table.fqn),
                bq.quote(table.dataset),
                bq.quote(table.name),
                bq.quote(table.table_type),
                bq.quote(table.description) if table.description else "NULL",
                table.row_count,
                len(table.columns),
                bq.quote(table.document()),
                bq.quote(table.lexical_text()),
                bq.vector_literal(vector),
                bq.quote(bq.EMBED_MODEL),
            )
            for table, vector in chunk
        )
        bq.execute(
            f"INSERT INTO {bq.backtick(bq.INDEX_FQN)} ({_COLUMNS})\nVALUES\n{values}"
        )

    return {
        "tables": len(tables),
        "datasets": sorted({t.dataset for t in tables}),
        "table": bq.INDEX_FQN,
        "model": bq.EMBED_MODEL,
        "dims": bq.EMBED_DIMS,
    }


def index_status() -> dict:
    """What is in the index right now, or why there is nothing."""
    try:
        result = bq.query(
            f"SELECT COUNT(*) AS tables, "
            f"       COUNT(DISTINCT dataset_id) AS datasets, "
            f"       ANY_VALUE(embed_model) AS model, "
            f"       ARRAY_LENGTH(ANY_VALUE(embedding)) AS dims, "
            f"       FORMAT_TIMESTAMP('%Y-%m-%d %H:%M:%S', MAX(indexed_at)) AS indexed_at "
            f"FROM {bq.backtick(bq.INDEX_FQN)}"
        )
    except bq.CloudError as err:
        if "not found" in str(err).lower():
            return {"exists": False, "table": bq.INDEX_FQN}
        raise
    row = result.rows[0] if result.rows else {}
    return {"exists": bool(row.get("tables")), "table": bq.INDEX_FQN, **row}


# How much of the blended score comes from the embedding. The remainder is
# literal token overlap, which is what rescues prompts naming a column outright
# ("handover failures") — those are exactly the prompts where a dense vector
# over a whole table is least discriminating.
VECTOR_WEIGHT = 0.7

_STOPWORDS = {
    "the", "and", "for", "with", "from", "per", "all", "any", "show", "list",
    "give", "get", "report", "table", "data", "rows", "each", "that", "this",
    "which", "what", "how", "most", "top", "over", "into", "have", "has", "was",
    "are", "were", "been", "by", "of", "in", "on", "to", "a", "an",
}


# Shortest prefix two words may share and still count as the same term. Four
# characters keeps "latency"/"latencies" together without letting "cell" match
# "cellular" — long enough to be meaningful, short enough to survive plurals.
_MIN_STEM = 4


def _tokens(text: str) -> set[str]:
    """Content words, with `_` treated as a separator so `handover_failures`
    contributes `handover` and `failures` independently."""
    cleaned = "".join(c if c.isalnum() else " " for c in text.lower())
    return {t for t in cleaned.split() if len(t) >= 3 and t not in _STOPWORDS}


def _same_term(one: str, other: str) -> bool:
    """Prefix match in both directions, which is what handles the plurals that
    a naive substring test gets wrong in one direction only: a prompt saying
    "subscribers" has to find the column `subscriber_id`, and one saying
    "handover" has to find `handover_failures`."""
    if one == other:
        return True
    if min(len(one), len(other)) < _MIN_STEM:
        return False
    return one.startswith(other) or other.startswith(one)


def _lexical_score(prompt_tokens: set[str], text_tokens: set[str]) -> float:
    """Fraction of the prompt's content words that name something in the table."""
    if not prompt_tokens:
        return 0.0
    hits = sum(
        1 for token in prompt_tokens if any(_same_term(token, t) for t in text_tokens)
    )
    return hits / len(prompt_tokens)


def search(prompt: str, top_k: int = 5, *, candidates: int | None = None) -> list[dict]:
    """Tables most likely to answer the prompt.

    Hybrid: `VECTOR_SEARCH` over-fetches on cosine distance, then the candidates
    are re-ranked by a blend of that distance and literal token overlap. Pure
    vector search over table-level documents reliably ranks a small dimension
    table above the fact table that holds the column being asked for.
    """
    vector = bq.embed([prompt], task_type="RETRIEVAL_QUERY")[0]
    pool = candidates or max(top_k * 3, 10)

    result = bq.query(
        f"""
        SELECT base.object_id    AS object_id,
               base.dataset_id   AS dataset_id,
               base.table_id     AS table_id,
               base.description  AS description,
               base.row_count    AS row_count,
               base.column_count AS column_count,
               base.doc_text     AS doc_text,
               base.lexical_text AS lexical_text,
               distance
          FROM VECTOR_SEARCH(
                 TABLE {bq.backtick(bq.INDEX_FQN)}, 'embedding',
                 (SELECT {bq.vector_literal(vector)} AS embedding),
                 top_k => {int(pool)},
                 distance_type => 'COSINE')
        """,
        max_rows=pool,
    )

    prompt_tokens = _tokens(prompt)
    hits = []
    for row in result.rows:
        vector_score = 1.0 - float(row["distance"])
        lexical = _lexical_score(prompt_tokens, _tokens(row.pop("lexical_text") or ""))
        row["vector_score"] = round(vector_score, 4)
        row["lexical_score"] = round(lexical, 4)
        row["score"] = round(
            VECTOR_WEIGHT * vector_score + (1 - VECTOR_WEIGHT) * lexical, 4
        )
        hits.append(row)

    hits.sort(key=lambda h: h["score"], reverse=True)
    return hits[:top_k]
