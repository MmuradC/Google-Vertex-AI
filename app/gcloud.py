"""Application Default Credentials with a quota project attached.

`gcloud auth application-default login` writes user credentials with no quota
project on them, and google-auth warns about it at import time. Most Vertex
calls work anyway — but the ones billed against a project rather than a model,
`models.list` among them, come back as:

    403 PERMISSION_DENIED … requires a quota project, which is not set by default

The documented fix is a second command,
`gcloud auth application-default set-quota-project <id>`, which is a poor thing
to make someone discover from a 403. Attaching the project we are already
configured for does the same job, in-process, and changes nothing for a service
account or for credentials that already carry one.
"""

from __future__ import annotations

import threading

import google.auth

import config

SCOPES = ["https://www.googleapis.com/auth/cloud-platform"]

_lock = threading.Lock()
_cached = None


def credentials():
    """ADC, with `config.PROJECT` as the quota project if none was set."""
    global _cached
    with _lock:
        if _cached is not None:
            return _cached
        creds, _ = google.auth.default(scopes=SCOPES)
        if (
            config.PROJECT
            and not getattr(creds, "quota_project_id", None)
            and hasattr(creds, "with_quota_project")
        ):
            creds = creds.with_quota_project(config.PROJECT)
        _cached = creds
        return creds


def reset() -> None:
    """Forget the cached credentials — for after a fresh `gcloud auth` login."""
    global _cached
    with _lock:
        _cached = None
