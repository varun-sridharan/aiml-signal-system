"""Run 11: one article the fetch tool will not read must not fail the Friday edition. No paid call anywhere in this file.

    python -m unittest tests.test_rejected_fetch -v

Evidence: 2026-W50 (Friday 2026-12-04) failed in the Reader on an HTTP 400 "The following domains are not accessible to our user agent:
['apnews.com', ...]" for ONE saved link, and the job then resumed the same deterministic 400. The model client is a script of outcomes and the
ledger is a rolled-back transaction. Skips when the database is unreachable; fails with REQUIRE_DB=1.
"""

from __future__ import annotations

import sys
import unittest
import unittest.mock
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import anthropic
import httpx

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from agents import budget, dedupe, items, llm, reader, runs, sources, weekly  # noqa: E402
from tests._db import needs_db  # noqa: E402
from tests.test_reader import fetch_result_message  # noqa: E402
from tests.test_weekly import NOW as FIXTURE_NOW  # noqa: E402
from tests.test_resilience import REQUEST, Script  # noqa: E402

NOW = datetime(2026, 12, 5, 3, 1, 20, tzinfo=timezone.utc)
AP_400 = ("Error code: 400 - The following domains are not accessible to our user agent: ['apnews.com', 'www.apnews.com', 'evil.example']")
AP_URL = "https://apnews.com/article/ap-story-1"


def rejected(code=400, text=AP_400):
    return anthropic.APIStatusError(text, response=httpx.Response(code, request=REQUEST, headers={"request-id": f"req_{code}"}), body=None)


def page(url):
    return lambda request: fetch_result_message(text="An article body about agents. " * 30, url=url)


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


class Parsing(unittest.TestCase):
    def test_the_domains_a_400_names_come_out_bare_and_only_those_the_request_asked_for(self):
        self.assertEqual(sources.inaccessible_domains(AP_400), ["apnews.com", "evil.example"])
        self.assertEqual(sources.inaccessible_domains(AP_400, reader.fetch_domains(AP_URL)), ["apnews.com"])
        self.assertEqual(sources.inaccessible_domains("some other 400"), [])
        self.assertEqual(sources.inaccessible_domains(""), [])

    def test_apnews_is_on_the_curated_blocklist_with_its_reason(self):
        self.assertTrue(sources.is_blocked("apnews.com"))
        self.assertTrue(sources.is_blocked("www.apnews.com"))
        self.assertIn("not accessible to our user agent", sources.blocked_domains()["apnews.com"])

    def test_408_and_409_rejections_are_retried_by_a_later_run_and_a_400_is_not(self):
        self.assertIn("rejected_408", reader.TRANSIENT_FETCH_ERRORS)
        self.assertIn("rejected_409", reader.TRANSIENT_FETCH_ERRORS)
        self.assertNotIn("rejected_400", reader.TRANSIENT_FETCH_ERRORS)


class AsOf(unittest.TestCase):
    def test_parse_as_of_reads_a_utc_time(self):
        self.assertEqual(weekly.parse_as_of("2026-12-05T03:01:20Z"), NOW)
        self.assertEqual(weekly.parse_as_of("2026-12-04T19:01:20-08:00"), NOW)
        self.assertEqual(weekly.parse_as_of("2026-12-05T03:01:20+00:00").tzinfo, timezone.utc)

    def test_a_time_without_a_zone_or_that_is_not_a_time_is_refused(self):
        for bad in ("2026-12-05T03:01:20", "yesterday", "", "2026-13-45T00:00:00Z"):
            with self.assertRaises(ValueError, msg=bad):
                weekly.parse_as_of(bad)

    def test_as_of_is_refused_with_scheduled(self):
        with unittest.mock.patch.object(sys, "argv", ["weekly", "--scheduled", "--as-of", "2026-12-05T03:01:20Z"]), \
                unittest.mock.patch.object(weekly, "scheduled", side_effect=AssertionError("must not run")), self.assertRaises(SystemExit) as e:
            weekly.main()
        self.assertEqual(e.exception.code, 2)

    def test_a_bad_as_of_is_a_usage_error(self):
        with unittest.mock.patch.object(sys, "argv", ["weekly", "--as-of", "soon"]), self.assertRaises(SystemExit) as e:
            weekly.main()
        self.assertEqual(e.exception.code, 2)

    def test_as_of_becomes_the_runs_now(self):
        seen = {}

        def run_week(conn, client, now, run_id, **kw):
            seen["now"] = now
            return {}

        @contextmanager
        def connect(**kw):
            yield unittest.mock.Mock()
        with unittest.mock.patch.object(sys, "argv", ["weekly", "--week", "2026-W50", "--as-of", "2026-12-05T03:01:20Z"]), \
                unittest.mock.patch.object(weekly, "run_week", run_week), unittest.mock.patch.object(weekly, "resolve_run", return_value="2026-W50"), \
                unittest.mock.patch.object(llm, "build_client", return_value=object()), unittest.mock.patch.object(budget, "connect", connect), \
                unittest.mock.patch.object(runs, "next_stage", return_value="reader"):
            self.assertEqual(weekly.main(), 0)
        self.assertEqual(seen["now"], NOW)


class NoResumeAfterARejection(unittest.TestCase):
    """scheduled() must neither sleep nor resume after a 4xx that a second try would repeat."""

    def go(self, error):
        @contextmanager
        def connect():
            yield unittest.mock.Mock()
        lines, slept = [], []
        run = unittest.mock.Mock(side_effect=error)
        with unittest.mock.patch.object(weekly.briefs, "get", return_value=None), unittest.mock.patch.object(weekly, "resolve_run", return_value="2026-W50"), \
                unittest.mock.patch.object(weekly.runs, "next_stage", return_value="reader"), \
                unittest.mock.patch.object(weekly, "_may_resume", return_value=(True, "")):       # in every other respect a resume is allowed
            code = weekly.scheduled(utc(2026, 12, 5, 3, 1), connect=connect, build_client=lambda: object(), run=run, out=lines.append,
                                    sleep=slept.append, clock=lambda: utc(2026, 12, 5, 3, 1))
        return code, run.call_count, slept, lines

    def rejected(self, code):
        return llm.ModelRejected(f"the API rejected the request ({code}): x", stop_reason=f"rejected {code}", request_id="req_x")

    def test_a_400_does_not_sleep_or_resume_and_the_failure_line_says_why(self):
        code, calls, slept, lines = self.go(self.rejected(400))
        self.assertEqual((code, calls, slept), (1, 1, []))
        self.assertTrue(any("not resumed: the API rejected the request (HTTP 400)" in l for l in lines), lines)
        self.assertIn("FAILED at stage", lines[-1])
        self.assertIn("Not resumed: the API rejected the request (HTTP 400)", lines[-1])

    def test_a_422_and_a_404_do_not_resume_either(self):
        for status in (404, 422):
            code, calls, slept, _ = self.go(self.rejected(status))
            self.assertEqual((code, calls, slept), (1, 1, []), status)

    def test_a_408_and_a_409_are_resumed_once(self):
        for status in (408, 409):
            code, calls, slept, _ = self.go(self.rejected(status))
            self.assertEqual((calls, slept), (2, [weekly.RESUME_WAIT_S]), status)

    def test_any_other_failure_is_still_resumed_once(self):
        code, calls, slept, _ = self.go(RuntimeError("model returned no text"))
        self.assertEqual((code, calls, slept), (1, 2, [weekly.RESUME_WAIT_S]))

    def test_no_resume_reason_reads_only_a_rejection(self):
        self.assertIsNone(weekly.no_resume_reason(RuntimeError("x")))
        self.assertIsNone(weekly.no_resume_reason(llm.ModelUnavailable("overloaded", stop_reason="overloaded")))
        self.assertIn("HTTP 400", weekly.no_resume_reason(self.rejected(400)))


@needs_db
class ARejectedFetchIsOneDroppedItem(unittest.TestCase):
    def setUp(self):
        self.conn = budget.connect(autocommit=False)
        self.conn.execute("SELECT 1")
        self.live = self.counts()
        self.stats = reader.Stats()

    def tearDown(self):
        self.conn.rollback()
        self.conn.close()
        with budget.connect() as check:
            self.assertEqual(self.counts(check), self.live, "a test leaked into the live tables")

    def counts(self, conn=None):
        return (conn or self.conn).execute("SELECT (SELECT count(*) FROM items), (SELECT count(*) FROM excerpts), (SELECT count(*) FROM spend_ledger), "
                                           "(SELECT count(*) FROM fetch_blocked_domains), (SELECT count(*) FROM sources)").fetchone()

    def item(self, url, relevance=(5, ["agents"]), at=NOW):
        iid, _ = items.upsert(self.conn, url, url, at, relevance=relevance, source_id=sources.for_domain(self.conn, sources.domain_of(url)))
        return iid

    def learned(self, *domains):
        """The learned-block rows for these domains (default: wire-service.example), so a row a real run wrote does not matter here."""
        return self.conn.execute("SELECT domain, request_id FROM fetch_blocked_domains WHERE domain = ANY(%s) ORDER BY 1",
                                 (list(domains or ["wire-service.example"]),)).fetchall()

    def status(self, iid):
        return self.conn.execute("SELECT status, fetch_error FROM items WHERE id = %s", (iid,)).fetchone()

    # The curated list now holds apnews.com, so these tests stand in for a domain it does not know yet.
    NEW = "https://wire-service.example/story/1"
    NEW_400 = ("The following domains are not accessible to our user agent: ['wire-service.example', 'www.wire-service.example']")

    def test_one_of_three_fetches_rejected_leaves_two_items_and_one_failed(self):
        urls = ["https://one.example/a", self.NEW, "https://three.example/c"]
        ids = [self.item(u) for u in urls]
        client = Script(page(urls[0]), rejected(400, self.NEW_400), page(urls[2]))
        results = [reader.fetch_and_store(self.conn, client, i, u, NOW, self.stats) for i, u in zip(ids, urls)]
        self.assertEqual(results, [True, False, True])
        self.assertEqual([self.status(i)[0] for i in ids], ["fetched", "failed", "fetched"])
        self.assertTrue(self.status(ids[1])[1].startswith("rejected_400:"), self.status(ids[1]))
        self.assertIn("not accessible to our user agent", self.status(ids[1])[1])
        self.assertEqual((self.stats.fetched, self.stats.fetch_failed, self.stats.rejected), (2, 1, 1))
        self.assertEqual([r["why"] for r in self.stats.refused], ["the API rejected the fetch (400)"])
        self.assertEqual(len(client.requests), 3)                      # the Reader went on to the third

    def test_a_400_that_names_domains_records_them_and_the_next_run_skips_them_with_no_model_call(self):
        iid = self.item(self.NEW)
        reader.fetch_and_store(self.conn, Script(rejected(400, self.NEW_400)), iid, self.NEW, NOW, self.stats)
        self.assertEqual(self.learned(), [("wire-service.example", "req_400")])
        # next run: a new item from the same site is not chosen for a fetch, and if it were asked for, no call is made
        later = self.item("https://wire-service.example/story/2")
        self.assertNotIn(later, [c[0] for c in reader.select_for_fetch(self.conn, NOW + timedelta(hours=1))])
        client = Script()                                                # any request would raise IndexError
        spent = self.conn.execute("SELECT count(*) FROM spend_ledger").fetchone()[0]
        again = reader.fetch_and_store(self.conn, client, later, "https://wire-service.example/story/2", NOW, reader.Stats())
        self.assertFalse(again)
        self.assertEqual(client.requests, [])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM spend_ledger").fetchone()[0], spent)      # and nothing was booked
        self.assertEqual(self.status(later)[0], "skipped")

    def test_the_curated_apnews_link_is_skipped_without_a_call(self):
        iid = self.item(AP_URL)
        client = Script()
        self.assertFalse(reader.fetch_and_store(self.conn, client, iid, AP_URL, NOW, self.stats))
        self.assertEqual((client.requests, self.status(iid)[0]), ([], "skipped"))
        self.assertNotIn(iid, [c[0] for c in reader.select_for_fetch(self.conn, NOW + timedelta(hours=1))])

    def test_a_rejection_that_names_no_domain_fails_the_item_and_blocks_nothing(self):
        iid = self.item("https://odd.example/x")
        reader.fetch_and_store(self.conn, Script(rejected(400, "messages.0.content: something else is wrong")), iid, "https://odd.example/x", NOW, self.stats)
        self.assertEqual(self.status(iid)[0], "failed")
        self.assertEqual(self.learned("odd.example"), [])

    def test_a_domain_the_request_never_named_is_not_learned(self):
        iid = self.item(self.NEW)
        reader.fetch_and_store(self.conn, Script(rejected(400, AP_400)), iid, self.NEW, NOW, self.stats)         # the text names apnews.com and evil.example
        self.assertEqual(self.learned("apnews.com", "evil.example", "wire-service.example"), [])

    def test_a_learned_block_lapses_after_thirty_days_and_a_systemic_rejection_stops_the_stage(self):
        sources.learn_blocked(self.conn, ["wire-service.example"], "x", NOW, "req_1")
        self.assertIn("wire-service.example", sources.all_blocked(self.conn, NOW + timedelta(days=29)))
        self.assertNotIn("wire-service.example", sources.all_blocked(self.conn, NOW + timedelta(days=31)))
        for code in (401, 403, 404):
            iid = self.item(f"https://sys{code}.example/a")
            with self.assertRaises(llm.ModelRejected, msg=code):
                reader.fetch_and_store(self.conn, Script(rejected(code, "authentication_error")), iid, f"https://sys{code}.example/a", NOW, self.stats)
            self.assertEqual(self.status(iid)[0], "discovered")

    def test_a_failed_408_item_is_chosen_again_and_a_failed_400_item_is_not(self):
        later = FIXTURE_NOW + timedelta(hours=1)               # a window no live item is in
        a, b = self.item("https://openai.com/index/retry-a", at=FIXTURE_NOW), self.item("https://openai.com/index/noretry-b", at=FIXTURE_NOW)
        items.mark(self.conn, a, "failed", error="rejected_408:timeout")
        items.mark(self.conn, b, "failed", error="rejected_400:bad")
        chosen = [c[0] for c in reader.select_for_fetch(self.conn, later)]
        self.assertIn(a, chosen)
        self.assertNotIn(b, chosen)

    def test_a_rejected_fetch_is_booked_at_zero(self):
        q = ("SELECT count(*), coalesce(sum(estimated_cost_usd), 0) FROM spend_ledger WHERE phase = 'reader-fetch' AND stop_reason = 'rejected 400'")
        before = self.conn.execute(q).fetchone()                  # the live ledger already holds W50's two real rejections
        got = reader.fetch_text(Script(rejected(400, self.NEW_400)), self.NEW, conn=self.conn)
        self.assertEqual((got.text, got.cost_usd, got.unreachable), (None, 0.0, ("wire-service.example",)))
        self.assertTrue(got.error.startswith("rejected_400:"))
        after = self.conn.execute(q).fetchone()
        self.assertEqual((after[0] - before[0], after[1] - before[1]), (1, 0))

    def test_the_budget_and_the_ledger_still_stop_the_reader(self):
        iid = self.item(self.NEW)
        with unittest.mock.patch.object(budget, "reserve", side_effect=budget.BudgetExceeded("the month ceiling")), self.assertRaises(budget.BudgetExceeded):
            reader.fetch_and_store(self.conn, Script(), iid, self.NEW, NOW, self.stats)
        with unittest.mock.patch.object(budget, "reserve", side_effect=budget.LedgerUnavailable("down")), self.assertRaises(budget.LedgerUnavailable):
            reader.fetch_and_store(self.conn, Script(), iid, self.NEW, NOW, self.stats)
        self.assertEqual(self.status(iid)[0], "discovered")             # not marked failed: the stop is not the page's fault

    def test_add_url_returns_a_refusal_instead_of_raising(self):
        out = reader.add_url(self.conn, Script(rejected(400, self.NEW_400)), self.NEW, NOW)
        self.assertFalse(out["fetched"])
        self.assertTrue(out["refused"].startswith("rejected_400:"), out)
        self.assertEqual(self.status(uuid_of(out["item"]))[0], "failed")

    def test_add_url_on_a_curated_blocked_site_is_a_refusal_with_no_call(self):
        client = Script()
        out = reader.add_url(self.conn, client, AP_URL, NOW)
        self.assertFalse(out["fetched"])
        self.assertIn("refuses fetchers", out["refused"])
        self.assertEqual(client.requests, [])

    def test_a_judge_call_the_api_rejects_leaves_the_pair_different(self):
        decision, cost = dedupe.judge(Script(rejected(400, "bad request")), dedupe.Doc("https://a.example/1", "text a", "A"),
                                      dedupe.Doc("https://b.example/2", "text b", "B"), conn=self.conn)
        self.assertEqual((decision.verdict, cost), ("different", 0.0))
        self.assertIn("rejected", decision.reason)

    def test_the_whole_reader_goes_on_past_a_rejected_page(self):
        """reader.run end to end on the fixture feeds: the first fetch is rejected, the second is read, the run returns."""
        self.conn.execute("DELETE FROM fetch_blocked_domains")        # inside the rolled-back transaction: what a real run learned must not change this test
        from tests.test_reader import ATOM, ATOM_FEED, HF, HF_FEED, HN, HN_FEED, RSS, RSS_FEED
        table = {RSS_FEED.url: RSS, ATOM_FEED.url: ATOM, HF_FEED.url: HF, HN_FEED.url: HN}
        client = FirstRejectedThenPages()
        with unittest.mock.patch.object(reader, "FEEDS", [RSS_FEED, ATOM_FEED, HF_FEED, HN_FEED]), unittest.mock.patch.object(reader, "FETCH_PAUSE_SECONDS", 0):
            out = reader.run(self.conn, client, FIXTURE_NOW, fetch=lambda url: table[next(u for u in table if url.startswith(u[:30]))])
        self.assertEqual((out["stats"]["rejected"], out["stats"]["fetched"], len(out["items"])), (1, 1, 1))   # the fixture week has two stories


class FirstRejectedThenPages:
    """The first fetch is rejected; every later one is answered with a page of its own."""

    def __init__(self):
        self.requests = []
        self.messages = self

    def create(self, **request):
        self.requests.append(request)
        asked = request["messages"][0]["content"].rsplit(": ", 1)[-1]
        if len(self.requests) == 1:
            raise rejected(400, "The following domains are not accessible to our user agent: ['openai.com', 'www.openai.com']")
        return fetch_result_message(text="MCP went stateless. " * 20, url=asked)


def uuid_of(text):
    import uuid
    return uuid.UUID(text)


if __name__ == "__main__":
    unittest.main()
