"""Run 12: `--as-of` has an upper bound, and Edition 08 (2026-W50) is relabelled through the revision table. No paid call anywhere in this file.

    python -m unittest tests.test_as_of_bound -v

Evidence: 2026-W50 was made on 2026-12-10 by `--as-of 2026-12-05T03:01:20Z`; five of its seven stories are dated Dec 8-10. The Reader rejected only items
too old (now - date > WINDOW), so a backfill that read today's feeds stamped today's stories with the as-of time. The model client is a script, the
database tests run in one rolled-back transaction on a synthetic week.
"""

from __future__ import annotations

import json
import re
import sys
import unittest
import unittest.mock
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import app as site  # noqa: E402
from agents import briefs, budget, excerpts, items, reader, review, revisions, runs, sources  # noqa: E402
from tests import _page  # noqa: E402
from tests._db import needs_db  # noqa: E402
from tests.test_digest import composed_body  # noqa: E402
from tests.test_reader import fetch_result_message  # noqa: E402
from tests.test_resilience import Script  # noqa: E402

AS_OF = datetime(2026, 12, 5, 3, 1, 20, tzinfo=timezone.utc)          # a backfill: the real clock is long past it
FEEDS = {f.id: f for f in reader.FEEDS}


def page_with(url, date=None, field="meta-article:published_time"):
    head = f"---\nurl: {url}\n{field + ': ' + date if date else 'title: x'}\n---\n"
    return lambda request: fetch_result_message(text=head + "An article body about agents. " * 30, url=url)


class Rules(unittest.TestCase):
    def test_slack_is_three_hours_and_the_boundary_is_inclusive(self):
        self.assertEqual(reader.SKEW, timedelta(hours=3))
        self.assertFalse(reader.after_as_of(AS_OF + reader.SKEW, AS_OF))                       # exactly at the slack: on time
        self.assertTrue(reader.after_as_of(AS_OF + reader.SKEW + timedelta(seconds=1), AS_OF))  # one second past it: not
        self.assertFalse(reader.after_as_of(AS_OF - timedelta(days=3), AS_OF))
        self.assertFalse(reader.after_as_of(None, AS_OF))

    def test_a_run_more_than_an_hour_before_the_clock_is_a_backfill(self):
        clock = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
        with unittest.mock.patch.object(reader, "real_now", lambda: clock):
            self.assertTrue(reader.is_backfill(clock - timedelta(hours=1, seconds=1)))
            self.assertFalse(reader.is_backfill(clock - timedelta(hours=1)))
            self.assertFalse(reader.is_backfill(clock))
            self.assertFalse(reader.is_backfill(clock - timedelta(minutes=5)))


@needs_db
class CandidatesAfterTheRunsTime(unittest.TestCase):
    def setUp(self):
        self.conn = budget.connect(autocommit=False)
        reader.prepare(self.conn)
        self.conn.execute("DELETE FROM discoveries")

    def tearDown(self):
        self.conn.rollback()
        self.conn.close()

    def c(self, url, published):
        return reader.Candidate(url, "OpenAI adds MCP servers to Codex", "", published, FEEDS["openai"])

    def outcome(self, url):
        row = self.conn.execute("SELECT outcome FROM discoveries WHERE url = %s", (url,)).fetchone()
        return row and row[0]

    def item_count(self, url):
        return self.conn.execute("SELECT count(*) FROM items WHERE canonical_url = %s", (url,)).fetchone()[0]

    def test_a_candidate_dated_after_now_is_recorded_as_such_and_not_kept(self):
        url = "https://openai.com/index/zz-late"
        stats = reader.Stats()
        kept = reader.build_items(self.conn, [self.c(url, AS_OF + timedelta(days=3))], AS_OF, stats)
        self.assertEqual((kept, stats.after_as_of, self.outcome(url), self.item_count(url)), ([], 1, "after_as_of", 0))

    def test_a_candidate_inside_the_slack_is_kept(self):
        url = "https://openai.com/index/zz-skew"
        stats = reader.Stats()
        kept = reader.build_items(self.conn, [self.c(url, AS_OF + reader.SKEW)], AS_OF, stats)
        self.assertEqual((len(kept), stats.after_as_of, self.outcome(url)), (1, 0, "kept"))

    def test_a_candidate_one_second_past_the_slack_is_not(self):
        url = "https://openai.com/index/zz-just-late"
        stats = reader.Stats()
        reader.build_items(self.conn, [self.c(url, AS_OF + reader.SKEW + timedelta(seconds=1))], AS_OF, stats)
        self.assertEqual((stats.after_as_of, self.outcome(url)), (1, "after_as_of"))

    def test_a_live_run_applies_the_same_bound(self):
        now = datetime.now(timezone.utc)
        url = "https://openai.com/index/zz-future"
        stats = reader.Stats()
        reader.build_items(self.conn, [self.c(url, now + timedelta(days=1))], now, stats)
        self.assertEqual((stats.after_as_of, self.outcome(url)), (1, "after_as_of"))

    def test_an_undated_new_candidate_is_remembered_for_the_fetch(self):
        url = "https://openai.com/index/zz-undated"
        stats = reader.Stats()
        kept = reader.build_items(self.conn, [self.c(url, None)], AS_OF, stats)
        self.assertEqual(stats._undated, {kept[0][0]})
        self.assertNotIn("_undated", stats.as_dict())

    def test_a_backfill_does_not_overwrite_a_kept_discovery_nor_move_last_seen_back(self):
        url = "https://x.example/kept-live"
        live = AS_OF + timedelta(days=7)
        items.record_discovery(self.conn, url, "t", "x.example", "openai", 3, ["a"], 0, "kept", live)
        items.record_discovery(self.conn, url, "t", "x.example", "openai", 3, ["a"], 0, "after_as_of", AS_OF)
        self.assertEqual(self.conn.execute("SELECT outcome, last_seen FROM discoveries WHERE url = %s", (url,)).fetchone(), ("kept", live))

    def test_the_table_accepts_the_outcome_and_still_refuses_others(self):
        with self.assertRaises(psycopg.errors.CheckViolation), self.conn.transaction():
            items.record_discovery(self.conn, "https://x.example/a", "t", "x.example", "openai", 0, [], 0, "made_up", AS_OF)


@needs_db
class PagesAfterTheRunsTime(unittest.TestCase):
    def setUp(self):
        self.conn = budget.connect(autocommit=False)
        self.conn.execute("SELECT 1")
        self.stats = reader.Stats()

    def tearDown(self):
        self.conn.rollback()
        self.conn.close()

    def item(self, url):
        iid, _ = items.upsert(self.conn, url, url, AS_OF, relevance=(5, ["agents"]), source_id=sources.for_domain(self.conn, sources.domain_of(url)))
        return iid

    def status(self, iid):
        return self.conn.execute("SELECT status, fetch_error FROM items WHERE id = %s", (iid,)).fetchone()

    def go(self, url, date, *, undated_feed=False, backfill=True, enforce_window=True):
        iid = self.item(url)
        if undated_feed:
            self.stats._undated.add(iid)
        clock = datetime(2026, 12, 12, tzinfo=timezone.utc) if backfill else AS_OF
        with unittest.mock.patch.object(reader, "real_now", lambda: clock):
            ok = reader.fetch_and_store(self.conn, Script(page_with(url, date)), iid, url, AS_OF, self.stats, enforce_window=enforce_window)
        return ok, self.status(iid)

    def test_a_page_dated_after_now_is_skipped_with_its_reason(self):
        ok, (status, why) = self.go("https://one.example/late", "2026-12-09T00:00:00Z")
        self.assertEqual((ok, status, self.stats.pages_after_as_of, self.stats.fetched), (False, "skipped", 1, 0))
        self.assertIn("2026-12-09", why)
        self.assertIn("after this run's time", why)
        self.assertEqual([r["domain"] for r in self.stats.refused], ["one.example"])           # so it reaches the review note

    def test_a_page_inside_the_slack_is_kept(self):
        ok, (status, _) = self.go("https://one.example/skew", (AS_OF + reader.SKEW).isoformat())
        self.assertEqual((ok, status, self.stats.pages_after_as_of), (True, "fetched", 0))

    def test_a_page_one_second_past_the_slack_is_skipped(self):
        ok, _ = self.go("https://one.example/skew2", (AS_OF + reader.SKEW + timedelta(seconds=1)).isoformat())
        self.assertEqual((ok, self.stats.pages_after_as_of), (False, 1))

    def test_a_page_dated_before_now_is_kept(self):
        ok, (status, _) = self.go("https://one.example/ok", "2026-12-01T00:00:00Z")
        self.assertEqual((ok, status), (True, "fetched"))

    def test_an_undated_item_is_skipped_in_a_backfill(self):
        ok, (status, why) = self.go("https://one.example/undated", None, undated_feed=True, backfill=True)
        self.assertEqual((ok, status, self.stats.undated_skipped, self.stats.fetched), (False, "skipped", 1, 0))
        self.assertIn("backfill", why)

    def test_the_same_undated_item_is_kept_in_a_live_run(self):
        ok, (status, _) = self.go("https://one.example/undated-live", None, undated_feed=True, backfill=False)
        self.assertEqual((ok, status, self.stats.undated_skipped), (True, "fetched", 0))

    def test_an_item_with_a_feed_date_and_no_page_date_is_kept_in_a_backfill(self):
        ok, (status, _) = self.go("https://one.example/feed-dated", None, undated_feed=False, backfill=True)
        self.assertEqual((ok, status), (True, "fetched"))

    def test_a_link_a_person_added_is_not_held_to_the_bound(self):
        ok, _ = self.go("https://one.example/added", "2026-12-09T00:00:00Z", enforce_window=False)
        self.assertTrue(ok)

    def test_the_counts_are_in_the_stats_the_review_note_reads(self):
        self.go("https://one.example/a", "2026-12-09T00:00:00Z")
        d = self.stats.as_dict()
        self.assertEqual((d["pages_after_as_of"], d["after_as_of"], d["undated_skipped"]), (1, 0, 0))
        entries = review.refused_entries(d["refused"])
        self.assertIn("after this run's time", entries[0]["claim"])


# ------------------------------------------------------------------ the notice

WEEK = "1998-W41"
PUBLISHED = datetime(2026, 12, 10, 23, 58, tzinfo=timezone.utc)
NOTICE = "Published late, on Dec 10. Five of its seven stories are dated Dec 8–10, after the week on the label."


@needs_db
class TheNotice(unittest.TestCase):
    """A synthetic edition: seven stories, the window ending Dec 5, five stories' page dates on Dec 8-10, one on Dec 1 and one undated."""
    DATES = ["2026-12-10", "2026-12-08", "2026-12-09", None, "2026-12-09", "2026-12-01", "2026-12-10"]

    def setUp(self):
        self.conn = budget.connect(autocommit=False)
        self.conn.execute("SELECT 1")
        self.live = self.counts()
        runs.open_run(self.conn, WEEK, AS_OF)
        self.body = composed_body()
        extra = [json.loads(json.dumps(self.body["items"][0])) for _ in range(2)]
        self.body["items"] = self.body["items"][:5] + extra
        ids = {}                                   # old id -> real item id, applied to the whole body so the page still finds each story's item
        for n, (it, date) in enumerate(zip(self.body["items"], self.DATES)):
            url = f"https://notice-{WEEK}.example/{n}"
            head = f"---\nurl: {url}\n" + (f"meta-article:published_time: {date}T00:00:00Z\n" if date else "title: x\n") + "---\n"
            eid = excerpts.store(self.conn, url, head + f"Body number {n} of a synthetic story. " * 30, AS_OF)
            iid, _ = items.upsert(self.conn, url, url, AS_OF, relevance=(5, ["agents"]), source_id=sources.for_domain(self.conn, sources.domain_of(url)))
            items.attach_excerpt(self.conn, iid, eid)
            if n < 5:
                ids[it["id"]] = str(iid)
            it["id"] = str(iid)
        text = json.dumps(self.body["edition"])
        for old, new in ids.items():
            text = text.replace(f'"{old}"', f'"{new}"')
        self.body["edition"] = json.loads(text)
        self.body["window"] = {"from": "2026-11-27T03:01:20+00:00", "to": "2026-12-05T03:01:20+00:00", "label": "Nov 27 – Dec 5, 2026"}
        briefs.publish(self.conn, WEEK, WEEK, self.body, PUBLISHED)

    def tearDown(self):
        self.conn.rollback()
        self.conn.close()
        with budget.connect() as check:
            self.assertEqual(self.counts(check), self.live, "a test leaked into the live tables")

    def counts(self, conn=None):
        return (conn or self.conn).execute("SELECT (SELECT count(*) FROM briefs), (SELECT count(*) FROM edition_revisions), (SELECT count(*) FROM items), "
                                           "(SELECT count(*) FROM excerpts)").fetchone()

    def write(self, text=NOTICE, verdict=None, **kw):
        if verdict is None:
            _, verdict = revisions.late_notice(self.conn, WEEK)
        return revisions.revise(self.conn, WEEK, "edition.notice", text, "published after the week on its label", verdict=verdict, **kw)

    # the code check
    def test_the_text_and_the_verdict_are_built_from_the_database(self):
        text, verdict = revisions.late_notice(self.conn, WEEK)
        self.assertEqual(text, NOTICE)
        self.assertEqual(verdict["kind"], "code_check")
        self.assertIsNone(verdict["model"])
        self.assertEqual(verdict["text"], revisions.verdict_text(text))
        self.assertEqual(len(verdict["claims"]), 2)
        self.assertTrue(all(c["supported"] and c["span_verified"] for c in verdict["claims"]))
        self.assertIn("2026-12-08, 2026-12-09, 2026-12-09, 2026-12-10, 2026-12-10", verdict["claims"][1]["evidence"])
        self.assertIn("1 without a stored date", verdict["claims"][1]["evidence"])
        self.assertLessEqual(len(text), revisions.NOTICE_MAX)

    def test_no_notice_for_an_edition_published_inside_its_window(self):
        self.conn.execute("SELECT 1")
        timely = datetime(2026, 12, 5, 3, 30, tzinfo=timezone.utc)
        runs.open_run(self.conn, "1998-W42", AS_OF)
        briefs.publish(self.conn, "1998-W42", "1998-W42", self.body, timely)
        with self.assertRaises(revisions.RevisionRefused) as e:
            revisions.late_notice(self.conn, "1998-W42")
        self.assertIn("not after its window ended", str(e.exception))

    def test_no_notice_when_no_story_is_dated_after_the_window(self):
        self.body["window"]["to"] = "2026-12-20T00:00:00+00:00"
        runs.open_run(self.conn, "1998-W43", AS_OF)
        briefs.publish(self.conn, "1998-W43", "1998-W43", self.body, datetime(2026, 12, 30, tzinfo=timezone.utc))
        with self.assertRaises(revisions.RevisionRefused) as e:
            revisions.late_notice(self.conn, "1998-W43")
        self.assertIn("none of", str(e.exception))

    # the free checks
    def test_the_free_checks_on_the_notice_field(self):
        for bad in ("", "x" * 201, " padded", "two\nlines", "<b>markup</b>", None, ["a", "b"]):
            self.assertIsNotNone(revisions.shape_problem("edition.notice", bad), bad)
        self.assertIsNone(revisions.shape_problem("edition.notice", "x" * 200))
        self.assertIsNone(revisions.shape_problem("edition.notice", NOTICE))

    def test_a_notice_over_200_characters_is_refused_before_anything_is_written(self):
        _, verdict = revisions.late_notice(self.conn, WEEK)
        with self.assertRaises(revisions.RevisionRefused):
            revisions.revise(self.conn, WEEK, "edition.notice", "x" * 201, "r", verdict=dict(verdict, text=revisions.verdict_text("x" * 201)))
        self.assertEqual(self.counts()[1], self.live[1])

    def test_a_dry_run_writes_nothing_and_spends_nothing(self):
        out = self.write(dry_run=True)
        self.assertEqual((out["written"], out["free_checks"], self.counts()[1]), (False, "passed", self.live[1]))

    # the verdict
    def test_a_notice_with_no_verdict_is_refused_and_no_model_is_called(self):
        client = unittest.mock.Mock()
        with unittest.mock.patch.object(revisions, "grade", side_effect=AssertionError("the claim gate must not run")), self.assertRaises(revisions.RevisionRefused):
            revisions.revise(self.conn, WEEK, "edition.notice", NOTICE, "r", client=client)
        client.assert_not_called()

    def test_a_graders_verdict_is_not_a_code_check(self):
        grader = {"text": revisions.verdict_text(NOTICE), "claims": [{"claim": "c", "supported": True, "span_verified": True}], "unsupported_claims": [], "grader_errors": []}
        with self.assertRaises(revisions.RevisionRefused):
            revisions.revise(self.conn, WEEK, "edition.notice", NOTICE, "r", verdict=grader)

    def test_a_verdict_for_other_words_is_refused(self):
        _, verdict = revisions.late_notice(self.conn, WEEK)
        with self.assertRaises(revisions.RevisionRefused):
            revisions.revise(self.conn, WEEK, "edition.notice", NOTICE + " More.", "r", verdict=verdict)

    def test_the_table_refuses_a_notice_row_without_a_passing_code_verdict(self):
        sql = ("INSERT INTO edition_revisions (brief_id, field, old_value, new_value, reason, gate_verdict) "
               "VALUES (%s, 'edition.notice', '\"\"'::jsonb, %s::jsonb, 'r', %s::jsonb)")
        ok = {"kind": "code_check", "claims": [{"claim": "c", "supported": True, "span_verified": True}], "unsupported_claims": []}
        bad = {"failing": dict(ok, claims=[{"claim": "c", "supported": False, "span_verified": True}]),
               "not a code check": {k: v for k, v in ok.items() if k != "kind"},
               "no claims": dict(ok, claims=[]),
               "empty": {}}
        for name, verdict in bad.items():
            with self.assertRaises(psycopg.errors.CheckViolation, msg=name), self.conn.transaction():
                self.conn.execute(sql, (WEEK, json.dumps(NOTICE), json.dumps(verdict)))
        with self.assertRaises(psycopg.errors.CheckViolation), self.conn.transaction():          # over 200 characters
            self.conn.execute(sql, (WEEK, json.dumps("x" * 201), json.dumps(ok)))
        with self.assertRaises(psycopg.errors.CheckViolation), self.conn.transaction():          # not a string
            self.conn.execute(sql, (WEEK, json.dumps(["a"]), json.dumps(ok)))
        with self.conn.transaction():
            self.conn.execute(sql, (WEEK, json.dumps(NOTICE), json.dumps(ok)))                   # the good one goes in

    # the write and the page
    def test_a_good_notice_writes_one_row_with_its_verdict_and_changes_nothing_else(self):
        brief_before = briefs.get(self.conn, WEEK)
        out = self.write()
        self.assertTrue(out["written"])
        rows = revisions.rows_for(self.conn, WEEK)
        self.assertEqual((len(rows), rows[0]["field"], rows[0]["new_value"], rows[0]["old_value"]), (1, "edition.notice", NOTICE, ""))
        self.assertEqual(rows[0]["gate_verdict"]["kind"], "code_check")
        self.assertEqual(briefs.get(self.conn, WEEK), brief_before)                              # the brief itself is untouched

    def render(self, week=WEEK) -> str:
        from fastapi.testclient import TestClient
        archive = ([{"label": "ED 01", "range": "", "l1": "", "l2": "", "stories": 0, "href": f"/weekly-digest?week={week}"}], {week: 1})
        with unittest.mock.patch.object(site, "_connect", _page.Borrowed(self.conn)), unittest.mock.patch.object(site, "_archive", lambda c: archive):
            return TestClient(site.app).get(f"/weekly-digest?week={week}").text

    def test_the_page_shows_the_notice_as_a_dated_correction(self):
        self.write()
        html = self.render()
        got = re.findall(r'<p class="corrected edition-notice"[^>]*>(.*?)</p>', html)
        self.assertEqual(len(got), 1)
        self.assertRegex(got[0], r"^Corrected [A-Z][a-z]{2} \d{1,2}: Published late, on Dec 10\. Five of its seven stories")

    def test_an_edition_without_a_notice_renders_as_before(self):
        self.assertNotIn("edition-notice", self.render())

    def test_the_review_page_lists_the_notice_with_its_check(self):
        self.write()
        with unittest.mock.patch.object(review, "REVIEW_EDITIONS", 50):
            note = [n for n in review.entries(self.conn) if n["week"] == WEEK][0]
        self.assertEqual((note["revisions"][0]["field"], note["revisions"][0]["claims"], note["revisions"][0]["unsupported"]), ("edition.notice", 2, 0))

    def test_a_notice_whose_words_are_not_the_ones_the_code_builds_is_refused_even_with_a_copied_verdict(self):
        _, verdict = revisions.late_notice(self.conn, WEEK)
        typed = "Edition withdrawn."
        with self.assertRaises(revisions.RevisionRefused) as e:
            revisions.revise(self.conn, WEEK, "edition.notice", typed, "r", verdict=dict(verdict, text=revisions.verdict_text(typed)))
        self.assertIn("builds from the database", str(e.exception))
        self.assertEqual(self.counts()[1], self.live[1])

    def test_the_same_notice_twice_is_refused_as_no_change(self):
        self.write()
        with self.assertRaises(revisions.RevisionRefused):
            self.write()
        self.assertEqual(len(revisions.rows_for(self.conn, WEEK)), 1)


class Pure(unittest.TestCase):
    def test_apply_puts_a_notice_in_the_edition_and_notes_it_with_its_own_words(self):
        body = {"edition": {"storiesTitle": "t"}}
        row = {"id": 1, "field": "edition.notice", "new_value": NOTICE, "reason": "why", "created_at": datetime(2026, 12, 12, 20, tzinfo=timezone.utc)}
        out, notes = revisions.apply(body, [row])
        self.assertEqual(out["edition"]["notice"], NOTICE)
        self.assertEqual(notes["edition.notice"], f"Corrected Dec 12: {NOTICE}")
        self.assertNotIn("notice", body["edition"])

    def test_the_notice_is_a_revisable_field_and_the_cli_knows_it(self):
        self.assertIn("edition.notice", revisions.FIELDS)
        self.assertEqual(revisions.free_findings({"edition": {}}, "edition.notice", NOTICE), [])


if __name__ == "__main__":
    unittest.main()
