"""Corrections to a published edition, through an append-only revision table (Run 9, Step A; Varun's decision of 2026-10-26).

A published brief is never edited (`briefs_append_only` in agents/schema.sql). A headline that must change gets a row in `edition_revisions`
instead, and the Weekly Digest page applies the latest row per field over the brief's body, with a note that says when and why, never what
the old text was. A row is written only by `revise`, and only after

  1. the free checks pass: the value has the field's shape, the reason is at most 200 characters, and the headline cap of agents/style_check
     (14 words and 90 characters; the thread two lines of at most 8 words and no figure; at most one figure elsewhere; no number shared
     between the section headlines) holds for the edition with the new value in place; and
  2. the claim gate passes the new value on its own: one grader call (agents/llm.py, booked in the ledger) grades it against every story's
     excerpt, as the week unit of the gate does. The verdict is kept with the row, and the table refuses a row without a passing verdict.

One field is not a headline: `edition.notice` (Run 12), a line of at most 200 characters about the edition as a whole, shown under the title as
"Corrected <date>: <the notice>". It is made only from facts the code reads (`late_notice`): when the brief was published, and the page date stored
with each story's excerpt, against the end of the window on the label. The verdict kept with the row is that check, not a grader's (no model call),
and the table refuses a notice row whose verdict is not a passing code check.

Nothing here updates or deletes a row: the code has no such path and the database has a trigger that refuses both.

    python -m agents.revisions --brief 2026-W44 --field stories.title --value "A headline" --reason "headline shortened" [--dry-run]
    python -m agents.revisions --brief 2026-W44 --field thread.lines --from-recheck evidence/headline-recheck.json --reason "..."
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone

import psycopg

from . import briefs, budget, composer, framer, llm, runs, style_check, weekly

FIELDS = ("thread.lines", "learning.headline", "stories.title", "edition.notice")
REASON_MAX = 200
NOTICE_MAX = 200
NOTICE = "edition.notice"


class RevisionRefused(Exception):
    """The value did not pass the free checks or the claim gate, or is not a revisable field of this brief. Nothing was written.

    `verdict` is the claim gate's verdict when the gate was the reason, so a caller can keep what it said.
    """
    def __init__(self, message: str, verdict: dict | None = None):
        super().__init__(message)
        self.verdict = verdict


# ---------------------------------------------------------------- where a field lives in a brief

def _edition(body: dict) -> dict:
    edition = body.get("edition") if isinstance(body, dict) else None
    if not isinstance(edition, dict):
        raise RevisionRefused("this brief has no composed edition, so it has no section headlines to correct")
    return edition


def current_value(body: dict, field: str):
    edition = _edition(body)
    if field == "thread.lines":
        return list((edition.get("thread") or {}).get("lines") or [])
    if field == "learning.headline":
        return (edition.get("learning") or {}).get("headline", "")
    if field == "stories.title":
        return edition.get("storiesTitle", "")
    if field == NOTICE:
        return edition.get("notice", "")
    raise RevisionRefused(f"{field!r} is not a revisable field (one of {', '.join(FIELDS)})")


def with_value(body: dict, field: str, value) -> dict:
    """A copy of the brief's body with the field's value in place."""
    out = json.loads(json.dumps(body))
    edition = _edition(out)
    if field == "thread.lines":
        edition.setdefault("thread", {})["lines"] = list(value)
    elif field == "learning.headline":
        edition.setdefault("learning", {})["headline"] = value
    elif field == "stories.title":
        edition["storiesTitle"] = value
    elif field == NOTICE:
        edition["notice"] = value
    else:
        raise RevisionRefused(f"{field!r} is not a revisable field (one of {', '.join(FIELDS)})")
    return out


def shape_problem(field: str, value) -> str | None:
    if field == "thread.lines":
        if not (isinstance(value, list) and len(value) == 2 and all(isinstance(x, str) and x.strip() for x in value)):
            return "thread.lines is a list of exactly two non-empty strings"
    elif field in ("learning.headline", "stories.title"):
        if not (isinstance(value, str) and value.strip()):
            return f"{field} is a non-empty string"
    elif field == NOTICE:
        if not (isinstance(value, str) and 1 <= len(value.strip()) <= NOTICE_MAX and value == value.strip() and "\n" not in value and "<" not in value):
            return f"{NOTICE} is one line of plain text, 1 to {NOTICE_MAX} characters"
    else:
        return f"{field!r} is not a revisable field"
    return None


def free_findings(body: dict, field: str, value) -> list[str]:
    """What the headline cap says about the edition with `value` in the field, for that field only. A notice is not a headline: it has no cap but its length."""
    if field == NOTICE:
        return []
    trial = _edition(with_value(body, field, value))
    own = {"thread.lines": ("thread.line.",), "learning.headline": ("learning.headline",), "stories.title": ("stories.title",)}[field]
    return [message for path, message in style_check.headline_findings(trial) if path.startswith(own)]


def verdict_text(value) -> str:
    """The text a verdict is about, as the gate sees it: the plain words, the thread's two lines joined."""
    return style_check.plain(" ".join(value) if isinstance(value, list) else value)


def verdict_passes(verdict, field: str | None = None) -> bool:
    if field == NOTICE and not (isinstance(verdict, dict) and verdict.get("kind") == "code_check"):
        return False                       # a notice is never passed by a grader's word; only the code check below counts
    return (isinstance(verdict, dict) and bool(verdict.get("claims")) and not verdict.get("unsupported_claims") and not verdict.get("grader_errors")
            and all(c.get("supported") and c.get("span_verified") for c in verdict["claims"] if isinstance(c, dict)))


# ---------------------------------------------------------------- the claim gate, on one value

def grade(conn, brief_id: str, run_id: str, value, *, client=None, user_id: str | None = None) -> dict:
    """One grader call: `value` alone against every story's excerpt of the brief's own week. Returns the normalised verdict."""
    art = runs.load_artifact(conn, run_id, "framer")
    wide_day, published, _ = weekly.composer_day(conn, art["raw_day"])
    union = [{"id": e["id"], "source_excerpt": e["excerpt"]} for e in composer.composer_items(wide_day, published)]
    profile = framer.load_json(framer.PROFILE_PATH)
    text = style_check.plain(" ".join(value) if isinstance(value, list) else value)
    part = {"items": [], "thread": {"writing_under_test": text, "_note": "Graded against the union below: a section headline synthesises across stories.",
                                    "ground_truth_excerpt_union": union}, "_grading_note": composer.GRADER_NOTE}
    client = client or llm.build_client()
    raw, _used, _cost = llm.call(client, user_id=user_id or profile["user_id"], phase=composer.CHECK_PHASE, conn=conn, **framer.check_request(part))
    verdict = framer.normalise_verdict(json.loads(raw)["thread"], "\n".join(u["source_excerpt"] for u in union), text)
    return {"text": text, "claims": [{"claim": c.get("claim"), "supported": c.get("supported"), "span_verified": c.get("span_verified")} for c in verdict.get("claims", [])],
            "unsupported_claims": verdict.get("unsupported_claims", []), "grader_errors": verdict.get("grader_errors", []),
            "model": llm.CHECK_MODEL, "checked_at": datetime.now(timezone.utc).isoformat(), "how": "the claim gate on the new value alone"}


# ---------------------------------------------------------------- the notice, checked by code

_NUMBER_WORDS = ["no", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten", "Eleven", "Twelve"]


def _number(n: int, capital: bool = True) -> str:
    word = _NUMBER_WORDS[n] if n < len(_NUMBER_WORDS) else str(n)
    return word if capital else word.lower()


def _day(d) -> str:
    return f"{d:%b} {d.day}"


def story_dates(conn, body: dict) -> list:
    """[(item id, the date stored with its excerpt or None)] for the brief's stories, in their order. The date is the page's own, read by the Reader."""
    from . import excerpts, reader                 # not at the top: reader needs sources, and nothing else here does
    out = []
    for it in body.get("items") or []:
        row = conn.execute("SELECT excerpt_id FROM items WHERE id = %s", (it["id"],)).fetchone()
        text = excerpts.get(conn, row[0]) if row and row[0] else None
        out.append((it["id"], reader.page_date(text) if text else None))
    return out


def late_notice(conn, brief_id: str) -> tuple:
    """(the notice text, the verdict) for an edition published after the week on its label, from the database alone. Raises RevisionRefused if it was not.

    Facts read: the brief's `published_at` (as a Pacific date, as the site says dates) against the end of its window, and each story's stored page date
    against the end of the window (with the Reader's SKEW of slack). The text is built from these numbers and dates, never typed, so it cannot say more
    than the data shows. No model is called.
    """
    from . import reader
    row, body = effective_body(conn, brief_id)
    window = body.get("window") or {}
    try:
        end = datetime.fromisoformat(window["to"])
    except (KeyError, TypeError, ValueError):
        raise RevisionRefused("this brief records no window end to compare against") from None
    published = row[2]
    dates = story_dates(conn, body)
    late = sorted(d for _, d in dates if d is not None and d - end > reader.SKEW)
    undated = sum(1 for _, d in dates if d is None)
    if published - end <= reader.SKEW:
        raise RevisionRefused(f"{brief_id} was published at {published:%Y-%m-%d %H:%M}Z, not after its window ended ({end:%Y-%m-%d %H:%M}Z)")
    if not late:
        raise RevisionRefused(f"none of {brief_id}'s stories is dated after its window ended, so there is nothing to say")
    pub_day = published.astimezone(weekly.PACIFIC).date()
    first, last = late[0].date(), late[-1].date()
    span = _day(first) if first == last else (f"{_day(first)}\u2013{last.day}" if (first.month, first.year) == (last.month, last.year) else f"{_day(first)} \u2013 {_day(last)}")
    text = (f"Published late, on {_day(pub_day)}. {_number(len(late))} of its {_number(len(dates), False)} stories are dated {span}, "
            f"after the week on the label.")
    claims = [
        {"claim": f"published on {_day(pub_day)} (Pacific)", "supported": True, "span_verified": True,
         "evidence": f"briefs.published_at {published.isoformat()}; the window on the label ends {end.isoformat()}"},
        {"claim": f"{len(late)} of {len(dates)} stories are dated {span}, after the window's end", "supported": True, "span_verified": True,
         "evidence": f"page dates stored with the stories' excerpts, after {end.isoformat()} plus {int(reader.SKEW.total_seconds() // 3600)} h of slack: "
                     + ", ".join(f"{d:%Y-%m-%d}" for d in late) + f"; {undated} without a stored date"},
    ]
    verdict = {"kind": "code_check", "text": verdict_text(text), "claims": claims, "unsupported_claims": [], "grader_errors": [], "model": None,
               "checked_at": datetime.now(timezone.utc).isoformat(), "how": "read from the database by agents/revisions.late_notice: no model call"}
    return text, verdict


# ---------------------------------------------------------------- writing a revision

def effective_body(conn, brief_id: str) -> tuple:
    """(brief row, its body with the revisions so far applied); the thing a new revision is a correction of."""
    row = briefs.get(conn, brief_id)
    if row is None:
        raise RevisionRefused(f"there is no brief {brief_id}")
    body = row[1] if isinstance(row[1], dict) else json.loads(row[1])
    return row, apply(body, rows_for(conn, brief_id))[0]


def revise(conn, brief_id: str, field: str, new_value, reason: str, *, client=None, verdict: dict | None = None, dry_run: bool = False) -> dict:
    """Correct one field of a published brief. Writes a row only if the free checks and the claim gate pass; raises RevisionRefused otherwise.

    `verdict` may carry a passing verdict already recorded for exactly this value (Run 8's rechecks of Edition 02): it must name the text it was given for
    and match the new value word for word, and the database refuses a verdict with any claim unsupported or any span unverified. Without a verdict the gate runs.
    With dry_run only the free checks run, and nothing is paid or written.
    """
    reason = (reason or "").strip()
    if not 1 <= len(reason) <= REASON_MAX:
        raise RevisionRefused(f"the reason is {len(reason)} characters; it must be 1 to {REASON_MAX}")
    problem = shape_problem(field, new_value)
    if problem:
        raise RevisionRefused(problem)
    row, body = effective_body(conn, brief_id)
    old_value = current_value(body, field)
    if old_value == new_value:
        raise RevisionRefused("the new value is the current value")
    findings = free_findings(body, field, new_value)
    if findings:
        raise RevisionRefused("the headline cap: " + "; ".join(findings))
    if dry_run:
        return {"brief": brief_id, "field": field, "old": old_value, "new": new_value, "free_checks": "passed", "written": False}
    if verdict is not None and verdict.get("text") != verdict_text(new_value):
        raise RevisionRefused("the recorded verdict is not for this text (a verdict carries the exact words it was given for)")
    if field == NOTICE:
        if verdict is None:
            raise RevisionRefused("a notice needs its code check (revisions.late_notice); the claim gate is not run on it")
        if new_value != late_notice(conn, brief_id)[0]:      # the text is the one the code builds from the database, never typed
            raise RevisionRefused("a notice is the text revisions.late_notice builds from the database; this one is not it")
    gate = verdict if verdict is not None else grade(conn, brief_id, _run_id(conn, brief_id), new_value, client=client)
    if not verdict_passes(gate, field):
        raise RevisionRefused("the claim gate did not pass the new value: " + "; ".join(map(str, gate.get("unsupported_claims") or ["no verified claim"])), verdict=gate)
    with conn.transaction():
        got = conn.execute("INSERT INTO edition_revisions (brief_id, field, old_value, new_value, reason, gate_verdict) "
                           "VALUES (%s, %s, %s::jsonb, %s::jsonb, %s, %s::jsonb) RETURNING id, created_at",
                           (brief_id, field, json.dumps(old_value, ensure_ascii=False), json.dumps(new_value, ensure_ascii=False), reason,
                            json.dumps(gate, ensure_ascii=False))).fetchone()
    return {"brief": brief_id, "field": field, "old": old_value, "new": new_value, "free_checks": "passed", "written": True, "id": got[0], "created_at": got[1]}


def _run_id(conn, brief_id: str) -> str:
    return conn.execute("SELECT run_id FROM briefs WHERE id = %s", (brief_id,)).fetchone()[0]


# ---------------------------------------------------------------- reading them

def rows_for(conn, brief_id: str) -> list:
    """Every revision of a brief, oldest first, as dicts."""
    try:
        cur = conn.execute("SELECT id, brief_id, field, old_value, new_value, reason, gate_verdict, created_at FROM edition_revisions "
                           "WHERE brief_id = %s ORDER BY id ASC", (brief_id,))
    except psycopg.errors.UndefinedTable:       # a database whose schema has not been applied yet has no corrections
        return []
    return [dict(zip(("id", "brief_id", "field", "old_value", "new_value", "reason", "gate_verdict", "created_at"), r)) for r in cur.fetchall()]


def when(created_at) -> str:
    """The date of a correction as a reader in Pacific time sees it ("Oct 26"); the site's weeks and its Friday job run on Pacific time too."""
    local = created_at.astimezone(weekly.PACIFIC)
    return f"{local:%b} {local.day}"


def note(created_at, reason: str) -> str:
    return f"Corrected {when(created_at)}: {reason}"


def apply(body: dict, rows: list) -> tuple:
    """(the body with the latest revision per field in place, the notes by field). With no rows the body is returned as it is, untouched."""
    if not rows:
        return body, {}
    latest: dict = {}
    for r in sorted(rows, key=lambda r: r["id"]):
        latest[r["field"]] = r
    out = json.loads(json.dumps(body))
    notes = {}
    for field, r in latest.items():
        if not isinstance(out.get("edition"), dict):
            continue
        out = with_value(out, field, r["new_value"])
        notes[field] = note(r["created_at"], r["new_value"] if field == NOTICE else r["reason"])      # a notice is its own text; a headline's note is the reason
    if notes:
        out["_corrections"] = notes
    return out, notes


def corrected(conn, row):
    """A (id, body, published_at) row with its revisions applied; the row itself when there are none."""
    if row is None:
        return row
    rows = rows_for(conn, row[0])
    if not rows:
        return row
    body = row[1] if isinstance(row[1], dict) else json.loads(row[1])
    return (row[0], apply(body, rows)[0]) + tuple(row[2:])


def latest_thread_lines(conn) -> dict:
    """{brief id: the latest corrected thread lines}, for the archive's two-line entries."""
    try:
        cur = conn.execute("SELECT DISTINCT ON (brief_id) brief_id, new_value FROM edition_revisions WHERE field = 'thread.lines' ORDER BY brief_id, id DESC")
    except psycopg.errors.UndefinedTable:
        return {}
    return {b: v for b, v in cur.fetchall()}


# ---------------------------------------------------------------- the command line

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--brief", required=True)
    ap.add_argument("--field", required=True, choices=FIELDS)
    ap.add_argument("--late-notice", action="store_true", help="with --field edition.notice: build the notice and its verdict from the database (late_notice)")
    ap.add_argument("--value", help="the new value as text, or as JSON for thread.lines")
    ap.add_argument("--from-recheck", help="a headline-recheck.json whose passing attempt for this field is the value and its recorded claims the verdict")
    ap.add_argument("--reason", required=True)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    verdict = None
    if args.late_notice:
        if args.field != NOTICE:
            print("--late-notice is for --field edition.notice", file=sys.stderr)
            return 1
        with budget.connect() as conn:
            try:
                value, verdict = late_notice(conn, args.brief)
            except RevisionRefused as why:
                print(f"refused, nothing written: {why}", file=sys.stderr)
                return 2
    elif args.from_recheck:
        log = json.load(open(args.from_recheck, encoding="utf-8"))
        key = "thread" if args.field == "thread.lines" else args.field          # scripts/recheck_headlines.py names the thread's field "thread"
        passed = [s for s in (log["fields"].get(key) or {}).get("attempts", []) if s.get("verdict") == "passed"]
        if not passed:
            print("that recheck has no passing attempt for this field", file=sys.stderr)
            return 1
        value = passed[-1]["text"]
        verdict = {"text": verdict_text(value), "claims": passed[-1]["claims"], "unsupported_claims": passed[-1].get("unsupported_claims", []), "grader_errors": [],
                   "model": llm.CHECK_MODEL, "how": f"recorded by the claim gate in {args.from_recheck} before this revision, for exactly this text"}
    elif args.value is None:
        print("give --value or --from-recheck", file=sys.stderr)
        return 1
    elif args.field == "thread.lines":
        value = json.loads(args.value)
    else:
        value = args.value
    with budget.connect() as conn:
        try:
            out = revise(conn, args.brief, args.field, value, args.reason, verdict=verdict, dry_run=args.dry_run)
        except RevisionRefused as why:
            print(f"refused, nothing written: {why}", file=sys.stderr)
            return 2
    print(json.dumps(out, indent=1, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
