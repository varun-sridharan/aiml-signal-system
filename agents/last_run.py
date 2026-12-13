"""The newest Friday run, as /health reports it (Run 13, step 4): a failed edition is visible without Railway's log (the free half of bk-failure-alert).

The W50 edition crashed in the Reader on 2026-12-04 and nobody knew for six days, because a failure was written only to Railway's log. /health already says
which edition was published last; this says what the newest *attempt* did: published, failed (and at which stage, and the short named reason), or running.

What it never carries: a secret or any model text. A stage's error is stored as "<ExceptionType>: <message>" and the message can quote an API reply, so the
reason here is the exception's type name and, for a rejected request, its HTTP status; nothing else of the message is shown.
"""

from __future__ import annotations

import re
from datetime import timezone

from . import runs

PUBLISHED, FAILED, RUNNING = "published", "failed", "running"

_TYPE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]{0,60})\s*:")
_HTTP = re.compile(r"(?:HTTP\s*|rejected\s*|\()([45]\d\d)\b")


def short_reason(error: str | None) -> str | None:
    """'ModelRejected (HTTP 400)' or 'GateFailed' from a stored error; None for no error. Never any of the message's own words."""
    if not error:
        return None
    text = " ".join(str(error).split())
    m = _TYPE.match(text)
    if not m:
        return "abandoned" if text == "abandoned" else "failed"
    name = m.group(1)
    code = _HTTP.search(text)
    return f"{name} (HTTP {code.group(1)})" if code and name.startswith("Model") else name


def _iso(when) -> str | None:
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if when is not None else None


def latest(conn) -> dict | None:
    """{week, attempt, status, stage, reason, at} for the run that started last, or None when there is no run.

    published: the run has a brief (`at` is when it was published). failed: its newest stage attempt failed (`stage`, `reason`; `at` is when), or the run
    ended without a brief. running: otherwise (a stage is running, or the run waits between stages; `at` is the newest stage's time, or the run's start).
    """
    row = conn.execute("SELECT r.id, r.started_at, r.status, b.published_at FROM runs r LEFT JOIN briefs b ON b.run_id = r.id "
                       "ORDER BY r.started_at DESC, r.id DESC LIMIT 1").fetchone()
    if row is None:
        return None
    run_id, started, run_status, published = row
    out = {"week": runs.base_week(run_id), "attempt": run_id, "status": RUNNING, "stage": None, "reason": None, "at": _iso(started)}
    if published is not None:
        return dict(out, status=PUBLISHED, at=_iso(published))
    stage = conn.execute("SELECT stage, status, started_at, finished_at, error FROM run_stages WHERE run_id = %s "
                         "ORDER BY started_at DESC, attempt DESC LIMIT 1", (run_id,)).fetchone()
    if stage is not None:
        name, status, s_start, s_end, error = stage
        if status == "failed":
            return dict(out, status=FAILED, stage=name, reason=short_reason(error), at=_iso(s_end or s_start))
        out["at"] = _iso(s_end or s_start)
        if status == "running":
            out["stage"] = name
    if run_status == "done":                               # a run is 'done' only when it published; one that ended without a brief is a failure
        return dict(out, status=FAILED, reason="ended without a published edition")
    return out
