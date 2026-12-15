"""`.env` values, `${VAR}` references, and keeping both out of the browser.

A server spec never contains a secret. It contains `${GITHUB_TOKEN}`, and the
real value lives in `.env`, which is gitignored and read only by this process.
Three things follow, and all three are enforced here rather than at the edges:

- `expand()` is the only way a reference becomes a value, and it is called in
  exactly one place: `worker.McpWorker._open()`, as the child process is
  launched. Nothing that serialises to JSON ever calls it.
- `report()` is what the browser gets instead — the variable's name and whether
  it resolved. Never its value.
- `redact()` is the backstop. Every event, tool result, captured stderr line and
  exception string goes through it on the way out, because the realistic leak is
  not this app printing a token, it is a misconfigured MCP server echoing its
  own token back in an error message.
"""

from __future__ import annotations

import pathlib
import re
import threading

# `${NAME}` is required; `${NAME?}` is optional and expands to nothing when it
# is not set. The distinction is load-bearing: the Kaggle server searches without
# credentials and only needs them to download, so a missing key must not stop it
# from starting at all.
REFERENCE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(\?)?\}")

# Keys whose value must be a ${VAR} reference rather than a literal.
SECRET_KEY = re.compile(r"(?i)(token|key|secret|password|passwd|credential|dsn|url_auth)")

# Below this length a value is too short to redact safely — "1" or "true" would
# turn every digit in a transcript into a placeholder.
MIN_REDACT = 8


class MissingSecret(KeyError):
    """A `${VAR}` reference with nothing behind it."""

    def __init__(self, name: str):
        super().__init__(name)
        self.name = name

    def __str__(self) -> str:
        return (
            f"{self.name} is referenced but not set. Add a line "
            f"`{self.name}=...` to your .env file."
        )


class EnvResolver:
    def __init__(self, path: pathlib.Path):
        self.path = path
        self._values: dict[str, str] = {}
        self._lock = threading.Lock()
        self.reload()

    # -- loading ------------------------------------------------------------

    def reload(self) -> None:
        values: dict[str, str] = {}
        if self.path.exists():
            for line in self.path.read_text().splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                if line.startswith("export "):
                    line = line[7:]
                key, _, value = line.partition("=")
                key = key.strip()
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                    value = value[1:-1]
                # An empty value counts as unset. `.env.example` ships with the
                # names and no values, and a server launched with an empty token
                # fails in a way that looks like the server being broken.
                if key and value:
                    values[key] = value
        with self._lock:
            self._values = values

    @property
    def names(self) -> list[str]:
        return sorted(self._values)

    def has(self, name: str) -> bool:
        return name in self._values

    def insecure_mode(self) -> str | None:
        """A warning if .env is readable by anyone but its owner."""
        if not self.path.exists():
            return None
        mode = self.path.stat().st_mode & 0o077
        if mode:
            return f"{self.path} is group/world readable — chmod 600 it"
        return None

    # -- references ---------------------------------------------------------

    @staticmethod
    def _walk(value) -> list[tuple[str, bool]]:
        """Every reference as (name, optional)."""
        found: list[tuple[str, bool]] = []

        def walk(node):
            if isinstance(node, str):
                found.extend((name, bool(mark)) for name, mark in REFERENCE.findall(node))
            elif isinstance(node, dict):
                for item in node.values():
                    walk(item)
            elif isinstance(node, (list, tuple)):
                for item in node:
                    walk(item)

        walk(value)
        return found

    @classmethod
    def refs(cls, value) -> list[str]:
        """Variable names referenced anywhere in a string, list or dict."""
        return sorted(dict.fromkeys(name for name, _ in cls._walk(value)))

    @classmethod
    def optional_refs(cls, value) -> set[str]:
        """Names that were written as `${NAME?}` everywhere they appear."""
        seen: dict[str, bool] = {}
        for name, optional in cls._walk(value):
            seen[name] = optional and seen.get(name, True)
        return {name for name, optional in seen.items() if optional}

    def expand(self, value):
        """`${VAR}` to its value. The only path from a reference to a secret."""
        if isinstance(value, dict):
            return {k: self.expand(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.expand(v) for v in value]
        if not isinstance(value, str):
            return value

        def replace(match: re.Match) -> str:
            name, optional = match.group(1), bool(match.group(2))
            if name not in self._values:
                if optional:
                    return ""
                raise MissingSecret(name)
            return self._values[name]

        return REFERENCE.sub(replace, value)

    def report(self, value) -> list[dict]:
        """What the browser is told: the names, and whether each resolved."""
        optional = self.optional_refs(value)
        return [
            {"name": n, "resolved": n in self._values, "optional": n in optional}
            for n in self.refs(value)
        ]

    def missing(self, value) -> list[str]:
        """Only the references that must resolve for the server to start."""
        optional = self.optional_refs(value)
        return [
            n for n in self.refs(value)
            if n not in self._values and n not in optional
        ]

    # -- the backstop -------------------------------------------------------

    def redact(self, text: str) -> str:
        """Replace any real secret that appears in text with its reference.

        Longest first, so a value that contains another value does not leave a
        fragment behind.
        """
        if not text:
            return text
        with self._lock:
            items = sorted(
                ((v, k) for k, v in self._values.items() if len(v) >= MIN_REDACT),
                key=lambda pair: len(pair[0]),
                reverse=True,
            )
        for value, name in items:
            if value in text:
                text = text.replace(value, "${" + name + "}")
        return text

    def redact_event(self, event: dict) -> dict:
        """redact() over every string in a nested structure."""

        def walk(node):
            if isinstance(node, str):
                return self.redact(node)
            if isinstance(node, dict):
                return {k: walk(v) for k, v in node.items()}
            if isinstance(node, list):
                return [walk(v) for v in node]
            return node

        return walk(event)


def looks_like_literal_secret(key: str, value: str) -> bool:
    """True if this key/value pair is a secret typed in rather than referenced.

    Used to reject `{"GITHUB_TOKEN": "ghp_realtokenhere"}` at the API boundary,
    with a 400 telling the caller to put it in .env instead.
    """
    if not isinstance(value, str) or not value:
        return False
    if REFERENCE.fullmatch(value.strip()):
        return False
    return bool(SECRET_KEY.search(key))
