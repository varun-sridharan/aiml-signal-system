"""Items: one record per canonical URL, with where it was seen and the text it rests on.

Reader creates an item when it discovers a URL, appends a provenance row for every place
that URL (or a report of it) was seen, and attaches the excerpt once the body is fetched.
The database holds the rules that must not depend on a caller remembering them (identity
is fixed, the excerpt is attached once, provenance is append-only, nothing is deleted);
this module holds the ones that need judgement: what counts as corroboration, and whether
an item may reach a reader on its own.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

try:
    from . import excerpts, sources
except ImportError:  # pragma: no cover - top-level import from the eval harness
    import excerpts
    import sources


class ItemRefused(ValueError):
    """The request breaks a rule of the item store."""


def upsert(conn, url: str, title: str, now: datetime, *, source_id: str | None = None,
           relevance: tuple[int, list[str]] = (0, []), category: str | None = None) -> tuple[uuid.UUID, bool]:
    """Create the item for a URL, or return the one that exists. Returns (id, created).

    The first source to surface a URL is recorded as its source and as its 'primary'
    provenance; the same URL arriving again adds nothing here (use add_provenance).
    """
    if now.tzinfo is None:
        raise ItemRefused("now must be timezone-aware")
    if not title.strip():
        raise ItemRefused("an item needs a title")
    canonical = excerpts.canonicalise(url)
    domain = sources.domain_of(canonical)
    with conn.transaction():
        sid = source_id or sources.for_domain(conn, domain)
        row = conn.execute(
            "INSERT INTO items (id, canonical_url, domain, title, source_id, discovered_at, status, "
            "relevance_score, relevance_terms, category) "
            "VALUES (%s, %s, %s, %s, %s, %s, 'discovered', %s, %s, %s) "
            "ON CONFLICT (canonical_url) DO NOTHING RETURNING id",
            (uuid.uuid4(), canonical, domain, title.strip()[:500], sid, now, relevance[0], relevance[1], category),
        ).fetchone()
        if row is not None:
            conn.execute("INSERT INTO item_sources (item_id, url, source_id, role, seen_at) "
                         "VALUES (%s, %s, %s, 'primary', %s)", (row[0], canonical, sid, now))
            return row[0], True
        return conn.execute("SELECT id FROM items WHERE canonical_url = %s", (canonical,)).fetchone()[0], False


def record_hn_points(conn, item_id: uuid.UUID, points: int) -> None:
    """Remember the most Hacker News points the front page showed for this item (agents/rank.py reads it as significance)."""
    conn.execute("UPDATE items SET hn_points = GREATEST(hn_points, %s) WHERE id = %s", (max(0, int(points)), item_id))


DISCOVERY_KEEP_DAYS = 60


def record_discovery(conn, url: str, title: str, domain: str, feed: str, score: int, terms: list[str], hn_points: int, outcome: str,
                     now: datetime) -> None:
    """Remember a discovered candidate whatever became of it: its score, the terms that matched, and whether it was kept.
    Seen again on a later run it is updated (the latest score and the most points), and first_seen stays."""
    conn.execute(
        "INSERT INTO discoveries (url, title, domain, feed, score, terms, hn_points, outcome, first_seen, last_seen) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (url) DO UPDATE SET title = EXCLUDED.title, feed = EXCLUDED.feed, score = EXCLUDED.score, terms = EXCLUDED.terms, "
        "hn_points = GREATEST(discoveries.hn_points, EXCLUDED.hn_points), "
        # a backfill that meets a URL a live run kept must not turn it into 'after_as_of' (Run 12), nor pull its last_seen back into the past
        "outcome = CASE WHEN discoveries.outcome = 'kept' AND EXCLUDED.outcome = 'after_as_of' THEN discoveries.outcome ELSE EXCLUDED.outcome END, "
        "last_seen = GREATEST(discoveries.last_seen, EXCLUDED.last_seen)",
        (excerpts.canonicalise(url), title[:500], domain, feed, score, terms, max(0, int(hn_points)), outcome, now, now))


def prune_discoveries(conn, now: datetime, days: int = DISCOVERY_KEEP_DAYS) -> int:
    """Delete discovery rows not seen for `days` days. Returns the count removed."""
    return conn.execute("DELETE FROM discoveries WHERE last_seen < %s", (now - timedelta(days=days),)).rowcount


def add_provenance(conn, item_id: uuid.UUID, url: str, now: datetime, *, source_id: str | None = None,
                   role: str = "corroboration") -> bool:
    """Record that another page reports this item. Returns False if already recorded."""
    canonical = excerpts.canonicalise(url)
    with conn.transaction():
        sid = source_id or sources.for_domain(conn, sources.domain_of(canonical))
        cur = conn.execute(
            "INSERT INTO item_sources (item_id, url, source_id, role, seen_at) VALUES (%s, %s, %s, %s, %s) "
            "ON CONFLICT DO NOTHING", (item_id, canonical, sid, role, now))
    return cur.rowcount == 1


def mark(conn, item_id: uuid.UUID, status: str, *, error: str | None = None) -> None:
    """Move an item to 'skipped' or 'failed' (fetched goes through attach_excerpt)."""
    if status not in ("discovered", "skipped", "failed"):
        raise ItemRefused(f"mark() does not set {status!r}")
    conn.execute("UPDATE items SET status = %s, fetch_error = %s WHERE id = %s",
                 (status, (error or None) and " ".join(error.split())[:500], item_id))


def attach_excerpt(conn, item_id: uuid.UUID, excerpt_id: uuid.UUID) -> None:
    """Attach the item's text, once, and mark it fetched.

    The excerpt must be the text of THIS item's page: an excerpt stored under another
    URL would put one article's words under another's headline.
    """
    with conn.transaction():
        row = conn.execute(
            "SELECT i.canonical_url, e.canonical_url FROM items i, excerpts e WHERE i.id = %s AND e.id = %s",
            (item_id, excerpt_id)).fetchone()
        if row is None:
            raise ItemRefused("no such item or excerpt")
        if row[0] != row[1]:
            raise ItemRefused(f"excerpt is for {row[1]}, not {row[0]}")
        conn.execute("UPDATE items SET excerpt_id = %s, status = 'fetched', fetch_error = NULL WHERE id = %s",
                     (excerpt_id, item_id))


def corroboration(conn, item_id: uuid.UUID) -> dict:
    """How well an item is attested: the distinct domains that report it, by tier."""
    rows = conn.execute(
        "SELECT s.id, s.tier, s.domain, i.role FROM item_sources i JOIN sources s ON s.id = i.source_id "
        "WHERE i.item_id = %s", (item_id,)).fetchall()
    ids = {r[0] for r in rows}
    return {
        "sources": len(ids),
        "has_high_prior": any(r[1] in ("A", "B") for r in rows),
        "tiers": sorted({r[1] for r in rows}),
    }


def surfaceable(conn, item_id: uuid.UUID) -> bool:
    """May this item reach a reader?

    Per config/scout-sources.md: high-prior sources (tier A and B) can surface on their
    own; a medium-prior newsletter needs a second source; low-prior aggregators and
    unrated domains are discovery and corroboration only, never surfaced alone. So:
    a high-prior source reports it, or at least two distinct sources do and one of
    them is not low-prior or unrated.

    One exception: a link Varun saved himself (agents/capture.py, flagged "from your backlog") may always surface. The rules above are for
    what feeds throw at us; he decides what is worth reading, as with /add-news.
    """
    if conn.execute("SELECT 'from your backlog' = ANY(relevance_terms) FROM items WHERE id = %s", (item_id,)).fetchone() == (True,):
        return True
    rows = conn.execute(
        "SELECT DISTINCT s.id, s.tier FROM item_sources i JOIN sources s ON s.id = i.source_id "
        "WHERE i.item_id = %s", (item_id,)).fetchall()
    tiers = [r[1] for r in rows]
    if any(t in ("A", "B") for t in tiers):
        return True
    return len(rows) >= 2 and any(t == "C" for t in tiers)
