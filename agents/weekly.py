"""The weekly run: Reader, then the Framer, then the gates, then publish.

    python -m agents.weekly                    # this ISO week: start it, or resume its latest attempt
    python -m agents.weekly --week 2026-W42
    python -m agents.weekly --stop-after reader   # stop cleanly after a stage (resume demo)
    python -m agents.weekly --week 2026-W43 --new-attempt                       # a fresh attempt, 2026-W43-r2, from the Reader
    python -m agents.weekly --week 2026-W43 --reuse-reader 2026-W43             # ...reframing what that attempt's Reader found
    python -m agents.weekly --week 2026-W43 --status                            # every attempt at the week
    python -m agents.weekly --week 2026-W50 --as-of 2026-12-05T03:01:20Z   # a manual run as of that UTC time (the Reader's window, the brief's date); not with --scheduled
    python -m agents.weekly --scheduled        # the Friday job: runs only in Friday 19:00-19:59 Pacific, once per week, resuming (docs/go-live.md)

Each stage is checkpointed in the `runs` tables (agents/runs.py). A rerun of an attempt loads
every stage that already finished and continues at the first that did not, so a failed
Framer does not re-fetch the sources or pay for the Reader again. A finished stage is never
redone, so a week whose gates failed is reframed as a NEW attempt (-r2, -r3), which may adopt
the earlier attempt's Reader output. A week publishes at most one edition. The Framer and its gates
are the ones that shipped (agents/framer.py), ported without change; this module only
feeds them verified items from the database and stores what they produce.

`--scheduled` is the one entrypoint for the Railway cron service Varun creates (docs/go-live.md). The old Weekly Digest keeps running in parallel
(decision 2026-10-17) until he switches it off.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import sys
import time
from urllib.parse import urlsplit
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

try:
    from . import briefs, budget, composer, composer_cited, counts, excerpts, framer, gates, items, leakage, llm, rank, reader, repair, runs, style_check
except ImportError:  # pragma: no cover
    import briefs
    import budget
    import composer
    import composer_cited
    import counts
    import excerpts
    import framer
    import gates
    import items
    import leakage
    import llm
    import rank
    import reader
    import repair
    import runs
    import style_check

MAX_BRIEF_ITEMS = 7        # the golden week's size: about five minutes of reading
MAX_PER_COMPANY = rank.MAX_STORIES_PER_COMPANY   # one company cannot be the edition (it was three Microsoft ERP posts and three arXiv papers)
MAX_PER_CLUSTER = rank.MAX_PER_CLUSTER           # nor can one interest cluster (agents, models, enterprise)
MAX_DO_THIS = 2
LEAD_MAX_CHARS = 700       # what the Framer is shown of an article: its opening sentences, not the page
LEAD_MAX_SENTENCES = 4     # the contract says 1-3 factual sentences; the golden excerpts run 248-393 characters
LEAD_MIN_PARAGRAPH_CHARS = 80
# The composing pass writes features of 300 to 500 words, which a 700-character opening cannot support. It is shown more of
# each page, and its faithfulness gate is graded against exactly that text.
COMPOSER_EXCERPT_CHARS = 6000
COMPOSER_EXCERPT_SENTENCES = 60

# Where a practitioner can act on what they read; items from these on a core topic are DO THIS.
PRACTICE_DOMAINS = {"github.blog", "blog.modelcontextprotocol.io"}
# ...and only on topics a practitioner can try. A GitHub post that merely mentions "agents" matches the
# core multi-agent topic through a generic word, and must not take one of the two DO THIS slots.
PRACTICE_TOPICS = {"MCP architecture", "agentic coding", "harness engineering"}
CORE_TOPICS_USER = "varun"


class AlreadyPublished(RuntimeError):
    """The week already has its edition; a second attempt may not publish another."""


class GateFailed(RuntimeError):
    """The brief failed a hard gate and was not published."""


GATES = ("claims", "citations")
DEFAULT_GATE = "claims"      # Run 4 Step D: the citation gate was measured beside this one; the decision is in plan/plan.md


def gate_mode() -> str:
    """Which faithfulness gate the run uses: GATE=claims (the claim-by-claim grader) or GATE=citations (the writer cites, code and a model check)."""
    mode = os.environ.get("GATE", DEFAULT_GATE).strip().lower()
    if mode not in GATES:
        raise ValueError(f"GATE={mode!r} is not one of {', '.join(GATES)}")
    return mode


def week_key(now: datetime) -> str:
    year, week, _ = now.isocalendar()
    return f"{year}-W{week:02d}"


# The Friday job (Run 6, Step B). Two UTC cron entries, Saturday 02:00 and 03:00, one of which is Friday 19:00 Pacific whichever side of daylight
# saving the year is on; the job runs only when the Pacific clock says Friday between 19:00 and 19:59, so the other entry does nothing.
PACIFIC = ZoneInfo("America/Los_Angeles")
SCHEDULE_WEEKDAY = 4          # Friday
SCHEDULE_HOUR = 19


def pacific(now: datetime) -> datetime:
    return now.astimezone(PACIFIC)


def in_friday_window(now: datetime) -> bool:
    local = pacific(now)
    return local.weekday() == SCHEDULE_WEEKDAY and local.hour == SCHEDULE_HOUR


def scheduled_week(now: datetime) -> str:
    """The ISO week of the Monday after the Pacific date: the week the Friday edition is for.

    A Friday's edition is the one a reader opens at the start of the next week, so it is keyed by that week (Fri 2026-10-30 is 2026-W45, Fri
    2026-11-06 is 2026-W46). Keyed by the Friday's own week it collided with Edition 02, which a manual run had published as 2026-W44 on a
    Sunday evening; no later key can collide, because every Friday's key is the week after its own. The key is only a name: the Reader's
    window and the brief's date come from the run time (`now`), never from the key's Monday.
    """
    local = pacific(now).date()
    monday = local + timedelta(days=7 - local.weekday())           # the next Monday, strictly after `local` (a Friday: three days on)
    return week_key(datetime(monday.year, monday.month, monday.day))


RESUME_WAIT_S = 300                  # a failed stage is tried once more, this long after it failed (Run 10, step 3d)
RUN_SPEND_CAP_USD = Decimal("4")     # a run's model spend, reserved worst cases included, stays under this; the job does not resume past it
# Stops that resuming cannot mend: the ledger, a published week, a stage another process holds, a refused run, and a gates stage that failed
# on the framer's stored answer (it replays the same answer; the remedy is a new attempt, which is a person's call).
NOT_RESUMED = (budget.BudgetExceeded, budget.LedgerUnavailable, AlreadyPublished, runs.StageBusy, runs.RunRefused)


def scheduled(now: datetime, *, connect=None, build_client=None, run=None, out=print, sleep=None, clock=None) -> int:
    """The Friday job (see _scheduled), with every stage's start and end written to `out` as it happens (agents/runs.py)."""
    runs.emit = out
    try:
        return _scheduled(now, connect=connect, build_client=build_client, run=run, out=out, sleep=sleep, clock=clock)
    finally:
        runs.emit = None


RESUMABLE_REJECTIONS = ("408", "409")     # a request timeout and a conflict are the two 4xx a second try can mend


def no_resume_reason(error: BaseException) -> str | None:
    """Why resuming cannot help, when the API rejected the request itself (a 4xx other than 408 and 409): the same request would be rejected
    the same way. None for everything else."""
    if isinstance(error, llm.ModelRejected):
        code = next(iter(re.findall(r"\d{3}", str(error.stop_reason or ""))), "4xx")
        if code not in RESUMABLE_REJECTIONS:
            return f"the API rejected the request (HTTP {code}), and a resume would send the same request"
    return None


def parse_as_of(text: str) -> datetime:
    """`--as-of`: an ISO 8601 time with its zone ("2026-12-05T03:01:20Z" or "+00:00"), as a UTC datetime. A time without a zone is refused."""
    try:
        when = datetime.fromisoformat(text.strip().replace("Z", "+00:00").replace("z", "+00:00"))
    except ValueError:
        raise ValueError(f"--as-of wants an ISO 8601 UTC time like 2026-12-05T03:01:20Z, not {text!r}") from None
    if when.tzinfo is None:
        raise ValueError(f"--as-of needs a zone (end it with Z): {text!r}")
    return when.astimezone(timezone.utc)


def failure_line(week: str, run_id: str, stage: str, error: BaseException) -> str:
    """The text of a final failure: the week, the failed stage, the named reason and the exact resume command. There is no outbound mail
    path in this app (bk-failure-alert), so this is the job's last line in Railway's log."""
    reason = error.reason if isinstance(error, llm.ModelCallError) else type(error).__name__
    why_not = no_resume_reason(error)
    resume = f".venv/bin/python -m agents.weekly --week {week}"
    if isinstance(error, GateFailed):
        resume = f".venv/bin/python -m agents.weekly --week {week} --new-attempt --reuse-reader {run_id}"
    return (f"scheduled: {week} FAILED at stage {stage}: {reason} ({str(error)[:200]}). "
            + (f"Not resumed: {why_not}. " if why_not else "") + "Nobody was emailed. "
            f"{'Once the cause is fixed, to' if why_not else 'To'} resume, open the Railway tunnel and run: {resume}")


def _failed_stage(connect, run_id: str) -> str:
    try:
        with connect() as conn:
            row = conn.execute("SELECT stage FROM run_stages WHERE run_id = %s AND status = 'failed' ORDER BY started_at DESC LIMIT 1", (run_id,)).fetchone()
        return row[0] if row else "unknown"
    except Exception:
        return "unknown"


def _may_resume(connect, now_fn, started: datetime):
    """(True, '') when the job may resume once: the wait ends inside Friday 19:00 to 19:59 Pacific, the month has room for a run, and this
    run's own spend is under the cap. Otherwise (False, why)."""
    if not in_friday_window(now_fn() + timedelta(seconds=RESUME_WAIT_S)):
        return False, "the 5-minute wait would end outside Friday 19:00 to 19:59 Pacific"
    try:
        with connect() as conn:
            spent = budget.spend_since(conn, started)
            month = budget.month_to_date_spend(conn)
    except Exception as e:
        return False, f"the ledger could not be read ({type(e).__name__})"
    if spent >= RUN_SPEND_CAP_USD:
        return False, f"this run has already spent ${spent:.2f} of its ${RUN_SPEND_CAP_USD} cap"
    if month + RUN_SPEND_CAP_USD - spent > budget.MONTHLY_BUDGET_USD:
        return False, f"month-to-date ${month:.2f} leaves no room for the rest of a run under the ${budget.MONTHLY_BUDGET_USD} ledger"
    return True, ""


def _scheduled(now: datetime, *, connect=None, build_client=None, run=None, out=print, sleep=None, clock=None) -> int:
    """The Friday job. Returns the process exit code and writes one status line.

    Does nothing outside the window. Does nothing, cleanly, when the week already has a published edition (the second cron entry, or a
    manual rerun). Otherwise resumes the week's latest unfinished attempt, or starts the first (agents/runs.py checkpoints), so a run that
    died after the Reader pays for the Reader once. A stage that fails is resumed once more, 5 minutes later, if that is still inside the
    window and within the ledger and the run's $4; a second failure writes the failure line and exits 1.
    """
    connect, build_client, run = connect or budget.connect, build_client or llm.build_client, run or run_week
    sleep, clock = sleep or time.sleep, clock or (lambda: datetime.now(timezone.utc))
    local = pacific(now)
    week = scheduled_week(now)
    if not in_friday_window(now):
        out(f"scheduled: {local:%a %H:%M %Z} is outside Friday {SCHEDULE_HOUR}:00 to {SCHEDULE_HOUR}:59 Pacific; nothing done")
        return 0
    started = clock()

    def attempt():
        """One go at the week. Returns (exit code, the error that stopped it or None, the run id)."""
        run_id = week
        try:
            with connect() as conn:
                held = briefs.get(conn, week)
                if held is not None:
                    out(f"scheduled: {week} is already published ({held[2]:%Y-%m-%d %H:%M} UTC); nothing done")
                    return 0, None, run_id
                client = build_client()
                run_id = resolve_run(conn, week)
                exists = conn.execute("SELECT 1 FROM runs WHERE id = %s", (run_id,)).fetchone()
                start = "reader" if not exists else runs.next_stage(conn, run_id)
                result = run(conn, client, now, run_id, clock=lambda: datetime.now(timezone.utc))
                row = briefs.get(conn, week)
        except (*NOT_RESUMED, GateFailed) as stop:
            out(f"scheduled: {week} stopped: {str(stop)[:300]}")
            return 1, stop, run_id
        except SystemExit as e:                       # llm.build_client exits when the API key is missing
            out(f"scheduled: {week} stopped: {e}")
            return 1, e, run_id
        except Exception as e:                        # a stage that died: its checkpoint says where, and a resume starts there
            out(f"scheduled: {week} stopped: {type(e).__name__}: {str(e)[:300]}")
            return 1, e, run_id
        if row is None:
            out(f"scheduled: {week} ran ({run_id}, from {start or 'nothing'}) but no edition was published")
            return 1, None, run_id
        out(f"scheduled: {week} published ({run_id}, from {start or 'publish'}) at {row[2]:%Y-%m-%d %H:%M} UTC; stages {', '.join(result)}")
        return 0, None, run_id

    code, error, run_id = attempt()
    if error is None:
        return code
    if error is not None and no_resume_reason(error):
        out(f"scheduled: {week} not resumed: {no_resume_reason(error)}")
    elif not isinstance(error, (*NOT_RESUMED, GateFailed, SystemExit)):
        ok, why = _may_resume(connect, clock, started)
        if ok:
            out(f"scheduled: {week} will resume once in {RESUME_WAIT_S // 60} minutes")
            sleep(RESUME_WAIT_S)
            out(f"scheduled: {week} resuming the same run")
            code, error, run_id = attempt()
            if error is None:
                return code
        else:
            out(f"scheduled: {week} not resumed: {why}")
    if not isinstance(error, SystemExit):
        out(failure_line(week, run_id, _failed_stage(connect, run_id), error))
    return 1


def sigterm_handler(week: str, out, connect, clock):
    """The handler for SIGTERM, which Railway sends before it stops a job. It says where the job was, marks that stage failed from a
    connection of its own (the job's may be mid-query), and raises Terminated so the job unwinds. 2026-11-06: a job whose log ended at
    the Reader left nothing to say whether it was killed or had stopped."""
    def handle(signum, frame):
        act = runs.active()
        out(f"scheduled: {week} killed by SIGTERM during {act[1] if act else 'no stage'}")
        if act:
            try:
                with connect() as conn:
                    runs.fail_stage(conn, act[0], act[1], act[2], "killed by SIGTERM", clock())
            except Exception as e:
                out(f"scheduled: {week} could not mark {act[1]} failed: {type(e).__name__}")
        raise runs.Terminated("SIGTERM")
    return handle


def prepare_scheduled_process(week: str, out=print) -> None:
    """Line-buffer the job's output (a pipe buffers by default, so a killed job's last lines never reached Railway's log) and install the
    SIGTERM handler. Called once, at the start of the scheduled entrypoint."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(line_buffering=True)
    signal.signal(signal.SIGTERM, sigterm_handler(week, out, budget.connect, lambda: datetime.now(timezone.utc)))


def week_start(week: str) -> date:
    year, number = re.fullmatch(r"(\d{4})-W(\d{2})", runs.base_week(week)).groups()
    return date.fromisocalendar(int(year), int(number), 1)


# --------------------------------------------------------------------------------------
# From a fetched page to the Framer's source_excerpt
# --------------------------------------------------------------------------------------

_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")


def _plain(paragraph: str) -> str:
    return " ".join(_LINK.sub(lambda m: m.group(1), paragraph).replace("**", "").replace("`", "").split())


_BOILERPLATE = ("arxivlabs", "cookie", "subscribe", "newsletter", "sign up", "all rights reserved", "privacy policy",
                "skip to content", "opens in a new window", "authors:", "share this", "follow us")


def lead(text: str, max_chars: int = LEAD_MAX_CHARS, prefer_meta: bool = False, max_sentences: int = LEAD_MAX_SENTENCES) -> str:
    """The opening of an article as plain sentences: the Framer's `source_excerpt`.

    The fetch returns a whole page (metadata, menus, the article, a footer). The Framer's
    contract is 1-3 factual sentences, and the faithfulness gate grades against exactly
    what it was shown, so this keeps the first running paragraphs of prose and nothing
    else. Deterministic and offline. Returns "" when a page has no prose to show.

    `prefer_meta` is for pages whose body is not the article: an arXiv abstract page's body
    is an author list and site notices, and the abstract itself is in the page metadata.
    """
    body = text
    match = re.match(r"^---\n.*?\n---\n", text, re.S)
    description = ""
    if match:
        body = text[match.end():]
        meta = dict(re.findall(r"^meta-([\w:.-]+):\s*(.+)$", match.group(0), re.M))
        description = (meta.get("citation_abstract") or meta.get("og:description") or meta.get("description") or "").strip()
        if prefer_meta and description:
            body = ""
    paragraphs = []
    for block in re.split(r"\n\s*\n", body):
        block = block.strip()
        if not block or block.startswith(("#", "- ", "* ", "!", "|", "```", ">", "[")) or "](" in block[:2]:
            continue
        if block.endswith(":") and "\n" in block:
            block = block.rsplit("\n", 1)[0]    # "...paragraph.\nOur biggest takeaways:" is a paragraph and a lead-in: keep the paragraph (OpenAI's jagged-frontier post lost its whole opening to this)
        plain = _plain(block)
        if (len(plain) >= LEAD_MIN_PARAGRAPH_CHARS and len(plain.split()) >= 12 and not plain.endswith(("•", ":"))
                and not any(b in plain.lower() for b in _BOILERPLATE)):
            paragraphs.append(plain)
    chosen = " ".join(paragraphs) if paragraphs else _plain(description)
    # The Framer's contract is a few factual sentences, and the gate grades against exactly
    # what it was shown, so show the opening sentences only: a wider excerpt would widen what
    # counts as "supported" well beyond the golden cases.
    sentences = re.split(r"(?<=[.!?])\s+", chosen)
    kept, size = [], 0
    for sentence in sentences[:max_sentences]:
        if size + len(sentence) > max_chars and kept:
            break
        kept.append(sentence)
        size += len(sentence) + 1
    chosen = " ".join(kept)
    return chosen[:max_chars].rstrip()


_UNAMBIGUOUS_MONTHS = ("january", "february", "april", "june", "july", "august", "september", "october", "november", "december")
# "May" and "March" are also verbs: they count as dates only when capitalised and next to a number or a date word.
_FACT_TOKEN = re.compile(r"\$?\d[\d,.]*[%BMTKx+]?|\b(?:" + "|".join(_UNAMBIGUOUS_MONTHS) + r")\b", re.I)


def headline_facts_missing(headline: str, excerpt: str) -> list[str]:
    """Checkable facts in a headline (numbers, money, dates) that the excerpt does not contain.

    The Framer writes from the excerpt but sees the headline too, and a headline's figures are
    the first thing it restates. The faithfulness gate then (rightly) finds them unsupported,
    because the only ground truth is the excerpt. So a story whose headline claims something
    its excerpt does not say is not a verified item yet, and is not framed.

    Numbers match as whole numbers ("10" is not found inside "2010"); "May" and "March" count
    only as dates, not as verbs.
    """
    haystack = " ".join(excerpt.lower().replace(",", "").split())
    tokens = _FACT_TOKEN.findall(headline) + [m.group(1) for m in re.finditer(r"\b(?:in|since|until|by|of|early|late|mid|on)[- ](May|March)\b", headline)]
    missing = []
    for token in tokens:
        plain = token.lower().replace(",", "").strip(".")
        if len(plain) < 2 and not plain.isdigit():
            continue
        found = re.search(r"(?<![\w.])" + re.escape(plain) + r"(?![\w])", haystack) if plain[0].isalnum() or plain[0] == "$" else plain in haystack
        if not found and token not in missing:
            missing.append(token)
    return missing


def tags_for(domain: str, topics: list[str], core_topics: set[str], do_this_left: int) -> list[str]:
    """The Gatekeeper's tags, deterministically: DO THIS where it can be acted on, RADAR for papers."""
    if domain == "arxiv.org":
        return ["RADAR"]
    if domain in PRACTICE_DOMAINS and core_topics & PRACTICE_TOPICS & set(topics) and do_this_left > 0:
        return ["DO THIS", "KNOW"]
    return ["KNOW"]


def page_title(title: str, page_text: str) -> str:
    """The headline to frame. A link Varun saved arrives titled with its own address (/add-news has only the URL until the page is read), and the
    address's digits ("874303") then fail the headline-facts check, which dropped his saved Manufacturing Dive story from Edition 06. The page's
    own title (og:title, else the title tag) is the headline; with neither, the address's last words."""
    if not title.startswith(("http://", "https://")):
        return title
    meta = dict(re.findall(r"^meta-([\w:.-]+):\s*(.+)$", page_text.split("\n---\n", 1)[0], re.M))
    named = (meta.get("og:title") or meta.get("twitter:title") or meta.get("title") or "").strip()
    if named:
        return named
    segments = [s for s in urlsplit(title).path.split("/") if re.search(r"[a-z]", s, re.I)]      # the address's last segment that has letters in it
    words = [w for w in re.split(r"[-_]+", segments[-1]) if w and not w.isdigit()] if segments else []
    return (" ".join(words).capitalize() or title) if words else title


def build_raw_day(conn, week: str, item_ids: list[str], profile: dict, skipped: list | None = None,
                  as_of: date | None = None) -> dict:
    """The Framer's input for a week, from verified items in the database."""
    core = {t for (t,) in conn.execute("SELECT topic FROM interest_nodes WHERE user_id = %s AND ring = 'core'",
                                       (profile["user_id"],)).fetchall()}
    rings = rank.load_rings(conn, profile["user_id"])
    rows = conn.execute(
        "SELECT i.id, i.canonical_url, i.domain, i.title, i.relevance_terms, i.discovered_at, i.hn_points, s.tier, i.excerpt_id "
        "FROM items i JOIN sources s ON s.id = i.source_id WHERE i.id = ANY(%s::uuid[]) AND i.status = 'fetched'", (item_ids,)).fetchall()
    eids = {r[0]: r[8] for r in rows}
    chosen, caps, do_this_left = [], rank.Caps(company=MAX_PER_COMPANY, cluster=MAX_PER_CLUSTER), [MAX_DO_THIS]
    # Best first by interest relevance plus significance (agents/rank.py), then the caps: two stories a company, three an interest cluster.
    # One of the seven is kept for a paper (arXiv or Hugging Face) that scores above zero, inside the same caps and the same grounding checks.

    def take(cand) -> bool:
        iid, url, domain, title, topics, eid = cand["id"], cand["url"], cand["domain"], cand["title"], cand["topics"], eids[cand["id"]]
        backlog = cand["backlog"]
        keys = {"company": rank.company_of(domain), "cluster": rank.cluster_of(topics, rings)}
        if not caps.allows(**keys) or not items.surfaceable(conn, iid):
            return False
        # The first pass is shown, and graded against, the same plain rendering of the page the composing pass is (straight_quotes):
        # on 2026-10-20 the grader read the non-breaking hyphens of "GPT\u20116 Astra" as "GPT\u201016" in two attempts, and a correct story
        # failed the literal span check for it. The stored excerpt is untouched; only what is shown and graded against is made plain.
        excerpt = straight_quotes(lead(excerpts.get(conn, eid), prefer_meta=(domain == "arxiv.org")))
        if not excerpt:
            return False  # nothing readable on the page: not a story we can ground
        title = page_title(title, excerpts.get(conn, eid))
        missing = headline_facts_missing(title, excerpt)
        if missing:  # the headline claims what the excerpt does not say: not verified
            if skipped is not None:
                skipped.append(f"{title[:60]}: {', '.join(missing)} not in the excerpt")
            return False
        tags = tags_for(domain, topics, core, do_this_left[0])
        do_this_left[0] -= "DO THIS" in tags
        caps.take(**keys)
        sources = [{"label": name, "url": src_url, "tier": "primary" if role == "primary" else "corroboration"}
                   for name, src_url, role in conn.execute(
                       "SELECT s.name, i2.url, i2.role FROM item_sources i2 JOIN sources s ON s.id = i2.source_id "
                       "WHERE i2.item_id = %s ORDER BY (i2.role = 'primary') DESC, s.name", (iid,)).fetchall()]
        chosen.append({"id": str(iid), "category": "AI", "headline": title, "tags": tags,
                       "source_excerpt": excerpt, "sources": sources, **({"fromBacklog": True} if backlog else {})})
        return True

    taken = rank.walk_stories(rank.load_candidates(conn, [r[:8] for r in rows]), rings, MAX_BRIEF_ITEMS, take)
    order = {str(c["id"]): i for i, c in enumerate(taken)}
    chosen.sort(key=lambda entry: order[entry["id"]])      # the reserved paper is taken first, and is shown where its rank puts it
    # The edition is dated the day it was made: what a run reads is the last days up to now,
    # whatever its week key says, so the key's Monday would date the brief wrongly.
    return {"date": (as_of or week_start(week)).isoformat(), "items": chosen}


# --------------------------------------------------------------------------------------
# The stages
# --------------------------------------------------------------------------------------

# Curly quotes and apostrophes, and the hyphen look-alikes U+2010 to U+2012, shown as the plain marks, and no-break spaces as spaces. The
# graders quote with plain marks (one turned a non-breaking hyphen into a line break), and the span check (rightly) compares literally, so a
# correct quote of "repository’s" or "GPT‑6" failed for the mark alone. The composing pass is shown this rendering of
# the page and is graded against the same text; the stored excerpt is untouched. Decision log, 2026-10-20 (Run 3).
_STRAIGHT = {0x2018: "'", 0x2019: "'", 0x201A: "'", 0x201B: "'", 0x201C: '"', 0x201D: '"', 0x201E: '"', 0x201F: '"',
             0x2010: "-", 0x2011: "-", 0x2012: "-", 0x00A0: " "}


def straight_quotes(text: str) -> str:
    return text.translate(_STRAIGHT)


def composer_day(conn, raw_day: dict) -> tuple[dict, dict, int]:
    """The day as the composing pass sees it: each story's fuller excerpt, the dates its pages gave, and the source minutes.

    The first pass keeps its short opening (it is the one that shipped and was calibrated). The composing pass writes
    features and an essay, so it is shown up to COMPOSER_EXCERPT_CHARS of each page, and is graded against that same text.
    """
    wide, published, words = [], {}, 0
    for item in raw_day["items"]:
        eid, domain = conn.execute("SELECT excerpt_id, domain FROM items WHERE id = %s", (item["id"],)).fetchone()
        text = excerpts.get(conn, eid)
        words += len(text.split())
        dated = reader.page_date(text)
        if dated is not None:
            published[item["id"]] = dated.date().isoformat()
        longer = lead(text, COMPOSER_EXCERPT_CHARS, prefer_meta=(domain == "arxiv.org"), max_sentences=COMPOSER_EXCERPT_SENTENCES)
        wide.append({**item, "source_excerpt": straight_quotes(longer if len(longer) >= len(item["source_excerpt"]) else item["source_excerpt"])})
    return {**raw_day, "items": wide}, published, round(words / framer.WORDS_PER_MINUTE)


def framer_stage(conn, client, week: str, now: datetime, profile: dict) -> dict:
    gate_mode()                       # a mistyped GATE must fail before the first paid call, not after it
    def work(attempt: int) -> dict:
        reader_out = runs.stage_output(conn, week, "reader")
        skipped: list = []
        raw_day = build_raw_day(conn, week, reader_out["items"], profile, skipped, as_of=runs._at(now).date())
        for note in skipped:
            print(f"  not framed — {note}", file=sys.stderr)
        if not raw_day["items"]:
            raise RuntimeError("no verified, readable items this week; nothing to frame")
        framing, _usage, cost = framer.frame_day(client, framer.load_framer_system_prompt(), profile, raw_day)
        # The second pass writes the template's fields (thread, essay, stories, features, closing); see agents/composer.py.
        wide_day, published, minutes = composer_day(conn, raw_day)
        label = (reader_out.get("window") or {}).get("label", "")
        # A failure of the composing pass (a truncated answer, say) must not throw away the first pass that was paid for: the
        # artifact records it, and the gates stage fails closed on it, so no edition publishes without its template fields.
        composed, revision, composer_cost, composer_error = None, None, 0.0, None
        mode = gate_mode()
        draft = None
        try:
            if mode == "citations":
                draft, revision, composer_cost = composer_cited.compose_draft(
                    client, composer_cited.load_system_prompt(), profile, wide_day, framing, label, published, conn=conn)
            else:
                composed, revision, composer_cost = composer.compose_with_revision(
                    client, composer.load_system_prompt(), profile, wide_day, framing, label, published)
        except (budget.BudgetExceeded, budget.LedgerUnavailable, llm.ModelCallError):
            raise
        except Exception as e:     # noqa: BLE001
            composer_error = f"{type(e).__name__}: {str(e)[:200]}"
        runs.save_artifact(conn, week, "framer", attempt, {"raw_day": raw_day, "framing": framing, "composing": "cited" if mode == "citations" else "on",
                                                            "composed": composed, "draft": draft, "gate": mode,
                                                            "composer_error": composer_error, "wide_day": wide_day, "published": published,
                                                            "source_minutes": minutes, "revision": revision}, runs._at(now))
        return {"artifact": "framer", "items": len(raw_day["items"]), "skipped_ungrounded": len(skipped), "gate": mode,
                "cost_usd": round(cost + composer_cost, 4), "composer_cost_usd": round(composer_cost, 4),
                "revised_fields": len(revision["replaced"]) if revision else 0, "composer_error": composer_error}
    return runs.checkpointed(conn, week, "framer", now, work)


def cited_gates(conn, client, week: str, art: dict, attempt: int, now: datetime, profile: dict) -> dict:
    """GATE=citations: check the stored draft (code, then a question per citation), hold what fails, publish the rest."""
    raw_day, framing = art["raw_day"], art["framing"]
    reader_out = runs.stage_output(conn, week, "reader") or {}
    failures: list = []
    if not art.get("draft"):
        failures.append(f"the citing writer produced nothing ({art.get('composer_error') or 'no output'}), so there are no template fields to publish")
        day = framer.assemble_day(profile, raw_day, framing, {}, {})
        check_cost = 0.0
    else:
        wide_day, published = art["wide_day"], art.get("published") or {}
        result = composer_cited.check_from_draft(client, profile, art["draft"], wide_day, published, conn=conn)
        decision = result["decision"]
        failures += decision["blockers"] if not decision["publishable"] else []
        if not decision["publishable"] and not failures:
            failures.append(f"only {len(decision['passing'])} stories passed the citation checks, {citegate_min()} are needed")
        day = framer.assemble_day(profile, raw_day, framing, {}, {})
        failures += gates.structural_failures(profile, day, framing)
        if not failures:
            by_sid = {s["id"]: s for s in result["composed"]["stories"]}
            ids = result["ids"]
            keep = {ids[sid] for sid in decision["passing"]}
            for item in day["items"]:
                for key in ("why", "ninety", "example", "connection"):
                    item.pop(key, None)                       # the first pass's unverified words are not stored; the cited ones replace them
                story = by_sid.get(next((sid for sid, iid in ids.items() if iid == item["id"]), ""))
                if story and item["id"] in keep:
                    item["why"] = story["why"]
                    if story.get("ninety"):
                        item["ninety"] = story["ninety"]
            day["thread"] = composer_cited.without_held(result["composed"], set(decision["held"]))["thread"]["body"]
            day["edition"] = composer_cited.assemble_edition(result, wide_day, framing, stats=reader_out.get("stats") or {},
                                                             source_minutes=art.get("source_minutes", 0), published=published)
        check_cost = float(result["verify_cost_usd"])
    if reader_out.get("window"):
        day["window"] = reader_out["window"]
    runs.save_artifact(conn, week, "gates", attempt, {"day": day, "failures": failures,
                                                       "refused": (reader_out.get("stats") or {}).get("refused") or []}, runs._at(now))
    if failures:
        raise GateFailed(f"{len(failures)} hard-gate failure(s): " + "; ".join(failures)[:350])
    return {"artifact": "gates", "items": len(day["items"]), "check_cost_usd": round(check_cost, 4), "gate": "citations",
            "stories_published": len(day["edition"]["stories"]), "stories_held": len(day["edition"]["held"])}


def citegate_min() -> int:
    return composer_cited.citegate.MIN_STORIES


def _resolved(verdict: dict, unit: str) -> dict:
    """A verdict as stored once its flags have been dealt with. What is kept is only what supports published text: the supported
    claims. The unsupported ones (and the possible false alarms and lifted claims that quote around them) are counted, not stored."""
    out = dict(verdict or {})
    out["flagged_then_resolved"] = len(out.get("unsupported_claims") or [])
    out["claims"] = [c for c in (out.get("claims") or []) if c.get("supported")]
    out.setdefault("confidence", None)
    out["unsupported_claims"], out["possible_false_alarms"], out["lifted_claims"] = [], [], []
    return out


def claims_gates(conn, client, week: str, art: dict, attempt: int, now: datetime, profile: dict) -> dict:
    """GATE=claims. A failure stops a sentence or a story, never the week (agents/repair.py; plan decision log 2026-10-25).

    Unsupported facts are acted on only after a second reader agrees, get one rewrite, and are then removed or their story held;
    style, length and split problems were repaired once by the writer and are now warnings; the edition publishes when at least
    MIN_STORIES stories pass. Nothing unsupported reaches the stored brief: held stories lose every first-pass word as well.
    """
    uid = profile["user_id"]
    raw_day, framing = art["raw_day"], art["framing"]
    reader_out = runs.stage_output(conn, week, "reader") or {}
    ids = composer.story_ids(raw_day)                           # story id -> item id
    item_story = {item: sid for sid, item in ids.items()}
    hard, warnings, repairs, cost = [], [], {}, 0.0
    if art.get("composed") and composer.empty_reply(art["composed"]):
        # Nothing is graded or repaired on a structurally empty edition: that spends money rewriting nothing (2026-11-06) and cannot publish.
        raise GateFailed(f"the stored composed edition is structurally empty ({composer.empty_reply(art['composed'])}); no grading or repair was run. "
                         "Start a new attempt: --new-attempt --reuse-reader")

    # ---- the first pass: each story's why and 90-second summary
    fstore = repair.FramingStore(framing, raw_day, client, user_id=uid)
    fverdicts, c = fstore.grade()
    cost += c
    fverdicts, flog = repair.settle(fstore, fverdicts, client, user_id=uid, conn=conn)
    cost += flog.pop("cost_usd")
    repairs["first_pass"] = flog
    held_items = set(flog["held"])
    for item in raw_day["items"]:
        verdict = fverdicts.get(item["id"])
        if not verdict or not verdict.get("claims"):
            held_items.add(item["id"])
            flog["held"].setdefault(item["id"], []).append("the grader checked nothing for this story")
    written = {f.get("id"): f for f in framing.get("items", [])}
    for item in raw_day["items"]:
        entry = written.get(item["id"]) or {}
        if not (entry.get("why") or entry.get("ninety") or entry.get("example")):
            warnings.append(f"{item_story[item['id']]}: the first pass wrote nothing for this story")
    if flog["unlocatable"]:
        warnings.append(f"first pass: {len(flog['unlocatable'])} flagged claim(s) could not be tied to a sentence")

    # ---- the composing pass: the edition's own fields
    composed, wide_day, published = None, None, {}
    held_sids, cverdicts, cweek = set(), {}, {}
    if art.get("composing") == "on" and not art.get("composed"):
        hard.append(f"the composing pass produced nothing ({art.get('composer_error') or 'no output'}), so there are no template fields to publish")
    if art.get("composed"):
        composed = json.loads(json.dumps(art["composed"]))
        wide_day, published = art["wide_day"], art.get("published") or {}
        cstore = repair.ComposedStore(composed, wide_day, published, client, user_id=uid, conn=conn)
        cv, c = cstore.grade()
        cost += c
        cv, clog = repair.settle(cstore, cv, client, user_id=uid, conn=conn)
        cost += clog.pop("cost_usd")
        repairs["composed"] = clog
        held_sids = set(clog["held"])
        for sid in ids:
            v = cv.get(sid)
            if not v or not v.get("claims"):
                held_sids.add(sid)
                clog["held"].setdefault(sid, []).append("the grader checked nothing for this story")
        for unit in ("essay", "week"):
            has_text = bool(cstore.paths(unit)) and any(composer.facts(composed, p) for p in cstore.paths(unit))
            if has_text and not (cv.get(unit) or {}).get("claims"):
                hard.append(f"{unit}: the grader enumerated no claims, so nothing in it was checked")
        for item in clog["unlocatable"]:
            hard.append(f"{item.get('unit') or item.get('path')}: a flagged claim could not be tied to a sentence to remove: {str(item['claim'])[:80]}")
        cverdicts = {k: v for k, v in cv.items() if k != "week"}
        cweek = cv.get("week") or {}
    held_sids |= {item_story[i] for i in held_items if i in item_story}
    held_items |= {ids[sid] for sid in held_sids}
    if composed is not None:
        # a count that names a story held a moment ago is no longer true of the edition: its sentence goes (the held ids are known only now)
        repair.drop_failing_counts(cstore, {sid: item for sid, item in ids.items() if sid not in held_sids}, clog)

    # ---- what remains must stand: structure is warnings, the number of stories is the rule
    fthread = fverdicts.get("thread") or {"confidence": None, "claims": [], "unsupported_claims": [], "grader_errors": [], "possible_false_alarms": [], "lifted_claims": []}
    if composed is not None:
        # the first pass's thread is not shown; the edition's is, with its links to held stories made plain text
        thread_text = composer_cited.strip_links_to(composed["thread"]["body"], held_sids)
        framing = dict(framing, thread=thread_text, threadSplit=repair.as_runs(thread_text, None))
    day = framer.assemble_day(profile, raw_day, framing, {i: _resolved(v, i) for i, v in fverdicts.items() if i != "thread"}, _resolved(fthread, "thread"))
    for item in day["items"]:
        if item["id"] in held_items:
            item["faithfulness"] = {"held": True}                  # nothing the grader said about a held story is kept
    for line in gates.structural_failures(profile, day, framing):
        (warnings if line.startswith("coverage —") else hard).append(line)
    kept_ids = {sid: item for sid, item in ids.items() if sid not in held_sids}
    published_n = len(kept_ids)
    if published_n < composer.MIN_STORIES:
        hard.append(f"only {published_n} of {len(ids)} stories passed the checks, {composer.MIN_STORIES} are needed to publish")
    if composed is not None:
        kept = composer_cited.without_held(composed, held_sids)
        warnings += [f"coverage — {f}" for f in composer.coverage_failures(kept)]
        warnings += composer.fact_floor_failures(kept) + [f for f in composer.slot_failures(kept, kept_ids) if not f.startswith("stories: ids")]
        warnings += [f"style — {f}" for f in style_check.edition_style_failures(kept)]
        hard += leakage.gate_failures(kept)                       # a line of a real style source in the brief fails it (Run 13), unlike the style rules, which are repaired
        warnings += leakage.gate_warnings(kept)                   # a line of the repo's own style guide is only a warning
        warnings += counts.count_failures(kept, kept_ids, composer.prose_fields(kept))
    for item in day["items"]:
        if item["id"] in held_items:
            for key in ("why", "ninety", "example", "connection"):
                item.pop(key, None)                               # a held story keeps none of the first pass's words
    if composed is not None and not hard:
        edition = composer.assemble_edition(
            kept, wide_day, framing, {k: _resolved(v, k) for k, v in cverdicts.items() if k not in held_sids}, _resolved(cweek, "week"),
            stats=reader_out.get("stats") or {}, source_minutes=art.get("source_minutes", 0),
            style=style_check.edition_style_failures(kept), published=published)
        by_item = {i["id"]: i for i in raw_day["items"]}
        edition["held"] = [{"id": sid, "headline": by_item[ids[sid]]["headline"], "sources": composer.story_sources(by_item[ids[sid]])[:1],
                            "why": "could not be verified"} for sid in ids if sid in held_sids]
        edition["learning"]["drawnFrom"] = [d for d in edition["learning"]["drawnFrom"] if d not in held_sids]
        edition["repairs"] = {"flags": sum(r["flags"] for r in repairs.values()), "dismissed": sum(len(r["dismissed"]) for r in repairs.values()),
                              "rewritten": sum(len(r["rewritten"]) for r in repairs.values()), "removed": sum(len(r["removed"]) for r in repairs.values()),
                              "held": sorted(held_sids)}
        edition["warnings"] = warnings
        day["edition"] = edition
    if reader_out.get("window"):
        day["window"] = reader_out["window"]
    runs.save_artifact(conn, week, "gates", attempt, {"day": day, "failures": hard, "warnings": warnings, "repairs": repairs,
                                                       "refused": (reader_out.get("stats") or {}).get("refused") or []}, runs._at(now))
    if hard:
        raise GateFailed(f"{len(hard)} hard-gate failure(s): " + "; ".join(hard)[:350])
    return {"artifact": "gates", "items": len(day["items"]), "check_cost_usd": round(cost, 4), "gate": "claims",
            "stories_published": published_n, "stories_held": len(held_sids), "warnings": len(warnings)}


def gates_stage(conn, client, week: str, now: datetime, profile: dict) -> dict:
    def work(attempt: int) -> dict:
        art = runs.load_artifact(conn, week, "framer")
        if art.get("composing") == "cited":
            return cited_gates(conn, client, week, art, attempt, now, profile)
        return claims_gates(conn, client, week, art, attempt, now, profile)
    return runs.checkpointed(conn, week, "gates", now, work)


def refuse_second_edition(conn, run_id: str) -> None:
    """A week publishes at most one edition: another attempt's brief is final."""
    held = conn.execute("SELECT run_id FROM briefs WHERE id = %s", (runs.base_week(run_id),)).fetchone()
    if held is not None and held[0] != run_id:
        raise AlreadyPublished(f"{runs.base_week(run_id)} was already published by {held[0]}; "
                               f"{run_id} may not publish a second edition")


def publish_stage(conn, run_id: str, now: datetime) -> dict:
    brief_id = runs.base_week(run_id)       # the edition is stored under the bare week, whichever attempt made it

    def work(attempt: int) -> dict:
        day = runs.load_artifact(conn, run_id, "gates")["day"]
        with conn.transaction():
            refuse_second_edition(conn, run_id)
            existing = briefs.get(conn, brief_id)
            if existing is None:
                briefs.publish(conn, brief_id, run_id, day, runs._at(now))
            elif existing[1] != day:
                # A different brief is already live for this week: never overwrite, never guess.
                raise RuntimeError(f"a different brief is already published for {brief_id}")
            # else: a previous try of this same attempt published this exact brief and died before
            # recording the stage as done. Publishing is idempotent, so carry on to the citations.
            for item in day["items"]:
                # The excerpt behind every cited story is evidence: pinned, kept forever.
                row = conn.execute("SELECT excerpt_id FROM items WHERE id = %s", (item["id"],)).fetchone()
                if row and row[0]:
                    excerpts.cite(conn, row[0], brief_id)
        return {"brief": brief_id, "items": len(day["items"])}
    return runs.checkpointed(conn, run_id, "publish", now, work)


def resolve_run(conn, week: str, *, new_attempt: bool = False) -> str:
    """Which run a command about `week` means. `week` may be a week key or one attempt's id.

    A bare week key means "carry on with this week": the latest attempt, if it is still
    unfinished, else the first attempt of a week with none. A finished week is never reopened
    by accident; a fresh attempt is asked for (new_attempt), and takes the next free number.
    """
    base, number = runs.parse_run_id(week)
    existing = runs.attempts(conn, base)
    if number > 1:                                       # an attempt named outright: it exists, or it is exactly the next
        if week not in existing and week != runs.next_attempt_id(conn, base):
            raise runs.RunRefused(f"{week} would leave a gap: the next attempt at {base} is {runs.next_attempt_id(conn, base)}")
        return week
    if not existing:
        return base
    if new_attempt:
        return runs.next_attempt_id(conn, base)
    return existing[-1]


def run_week(conn, client, now: datetime, week: str | None = None, *, stop_after: str | None = None, clock=None,
             reuse_reader: str | None = None) -> dict:
    """Run, or resume, one attempt at a week. Returns each stage's output; stops early only when asked.

    `week` is the run id: a week key, or one attempt's id (2026-W43-r2). `reuse_reader` names an
    earlier attempt at the same week whose finished Reader output this one adopts (no fetch,
    no cost), so a reframe sees exactly the evidence the failed attempt saw. `now` fixes the
    Reader's window; `clock` (a zero-argument callable) stamps each stage when it actually
    starts and ends. Without a clock every stamp is `now`, which is what tests want.
    """
    week = week or week_key(now)
    stamp = clock or now
    profile = framer.load_json(framer.PROFILE_PATH)
    refuse_second_edition(conn, week)                    # before any paid call, not after
    if reuse_reader:                                     # validated before a run row exists: a typo must not leave an empty attempt
        runs.adoptable_output(conn, week, reuse_reader, "reader")
    runs.open_run(conn, week, runs._at(stamp))
    if reuse_reader:
        if runs.next_stage(conn, week) != "reader":
            raise runs.RunRefused(f"{week} has already finished its Reader; --reuse-reader is for a fresh attempt")
        runs.adopt_stage(conn, week, "reader", reuse_reader, stamp)
    outputs = {}
    plan = [
        ("reader", lambda: reader.run_stage(conn, client, now, week, stamp=stamp, profile=profile)),
        ("framer", lambda: framer_stage(conn, client, week, stamp, profile)),
        ("gates", lambda: gates_stage(conn, client, week, stamp, profile)),
        ("publish", lambda: publish_stage(conn, week, stamp)),
    ]
    for stage, go in plan:
        outputs[stage] = go()
        if stop_after == stage:
            break
    return outputs


def status(conn, week: str) -> list[str]:
    """Every attempt at a week, one line per attempt at each stage, for a person to read.

    An attempt that did not publish while a later one exists is marked superseded. Failed
    attempts are kept as evidence; nothing here edits them.
    """
    base = runs.base_week(week)
    ids = runs.attempts(conn, base)
    if not ids:
        return [f"{base}: no run yet"]
    brief = conn.execute("SELECT run_id FROM briefs WHERE id = %s", (base,)).fetchone()
    lines = []
    for n, run_id in enumerate(ids):
        state = conn.execute("SELECT status FROM runs WHERE id = %s", (run_id,)).fetchone()[0]
        note = ("published the edition" if brief and brief[0] == run_id
                else f"superseded by {ids[n + 1]}" if n + 1 < len(ids) else "")
        lines.append(f"{run_id}: run {state}" + (f" ({note})" if note else ""))
        rows = conn.execute(
            "SELECT stage, attempt, status, started_at, finished_at, coalesce(error, ''), coalesce(output ->> 'reused_from', '') "
            "FROM run_stages WHERE run_id = %s "
            "ORDER BY array_position(ARRAY['reader', 'framer', 'gates', 'publish'], stage), attempt", (run_id,)).fetchall()
        for stage, attempt, st, started, finished, error, reused in rows:
            took = f"{(finished - started).total_seconds():.0f}s" if finished else "-"
            detail = f"reused from {reused}" if reused else error[:90]
            lines.append(f"  {stage:<8} attempt {attempt}  {st:<8} {took:>5}  {detail}")
    return lines


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--week", help="ISO week key like 2026-W42, or one attempt's id like 2026-W42-r2 (default: this week)")
    parser.add_argument("--status", action="store_true", help="print every attempt at the week and exit; no model call")
    parser.add_argument("--stop-after", choices=runs.STAGES, help="stop cleanly after this stage")
    parser.add_argument("--new-attempt", action="store_true", help="start the week's next attempt (-r2, -r3...) from the Reader")
    parser.add_argument("--scheduled", action="store_true", help="the Friday job: run only in Friday 19:00-19:59 Pacific, once per week, resuming (docs/go-live.md)")
    parser.add_argument("--reuse-reader", metavar="RUN_ID", help="start a new attempt from this attempt's finished Reader output (no re-fetch)")
    parser.add_argument("--as-of", metavar="ISO_UTC", help="run as if it were this time, e.g. 2026-12-05T03:01:20Z: the Reader's window and the brief's date (manual runs only)")
    args = parser.parse_args()
    now = datetime.now(timezone.utc)
    if args.as_of:
        if args.scheduled:
            parser.error("--as-of cannot be used with --scheduled: the Friday job runs at the real time")
        try:
            now = parse_as_of(args.as_of)
        except ValueError as e:
            parser.error(str(e))
    if args.scheduled:
        if args.week or args.status or args.stop_after or args.new_attempt or args.reuse_reader:
            parser.error("--scheduled takes no other option: it works out the week itself")
        prepare_scheduled_process(scheduled_week(now))
        try:
            return scheduled(now)
        except runs.Terminated:
            return 143
    if args.status:
        with budget.connect() as conn:
            print("\n".join(status(conn, args.week or week_key(now))))
        return 0
    try:
        client = llm.build_client()
        with budget.connect() as conn:
            run_id = resolve_run(conn, args.week or week_key(now), new_attempt=args.new_attempt or bool(args.reuse_reader))
            exists = conn.execute("SELECT 1 FROM runs WHERE id = %s", (run_id,)).fetchone()
            before = "reader" if not exists or args.reuse_reader else runs.next_stage(conn, run_id)
            print(f"run {run_id}: starting at {'reader (adopting ' + args.reuse_reader + chr(39) + 's)' if args.reuse_reader else before or 'nothing (already complete)'}")
            out = run_week(conn, client, now, run_id, stop_after=args.stop_after, reuse_reader=args.reuse_reader,
                           clock=lambda: datetime.now(timezone.utc))
    except (budget.BudgetExceeded, budget.LedgerUnavailable, GateFailed, AlreadyPublished, runs.StageBusy, runs.RunRefused) as stop:
        print(f"stopped: {stop}", file=sys.stderr)
        return 1
    for stage, o in out.items():
        brief = {k: v for k, v in o.items() if k != "items" or not isinstance(v, list)}
        print(f"  {stage}: {brief if stage != 'reader' else o['stats']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
