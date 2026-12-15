"""Deciding whether a statement only reads.

`sql-report-mcp`'s pipeline has its own copy of this test (`pipeline._WRITES`),
anchored per line. This one strips comments and string literals first, because
the servers here take SQL straight from a chat message rather than from a
pipeline that has already dry-run it — and `-- DROP TABLE` in a comment must not
be refused while `/* note */ DROP TABLE` must be.
"""

from __future__ import annotations

import re

WRITE_KEYWORDS = frozenset(
    {
        "insert", "update", "delete", "merge", "truncate", "drop", "alter",
        "create", "replace", "grant", "revoke", "call", "export", "load",
        "begin", "commit", "rollback", "execute",
    }
)

_LINE_COMMENT = re.compile(r"--[^\n]*")
_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.S)
_STRING = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"")


def strip_noise(sql: str) -> str:
    """Comments and string literals gone, so keyword tests see only code."""
    sql = _BLOCK_COMMENT.sub(" ", sql)
    sql = _LINE_COMMENT.sub(" ", sql)
    return _STRING.sub("''", sql)


def writes(sql: str) -> str | None:
    """The write keyword that disqualifies this SQL, or None if it only reads.

    Every `;`-separated statement is checked, so a read followed by a write in
    one script is still refused.
    """
    for statement in strip_noise(sql).split(";"):
        words = statement.split()
        if not words:
            continue
        first = words[0].lower()
        # `WITH x AS (...) SELECT` and `(SELECT ...)` are reads.
        if first in ("with", "select", "(", "(select"):
            continue
        if first in WRITE_KEYWORDS:
            return first.upper()
    return None


def require_read_only(sql: str) -> None:
    """Raise unless every statement only reads."""
    found = writes(sql)
    if found:
        raise ValueError(
            f"this tool runs reads only — the statement starts with {found}. "
            "Use run_warehouse_script for the schema and seed scripts."
        )
