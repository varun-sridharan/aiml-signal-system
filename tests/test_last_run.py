"""Run 13, step 4: /health says what the newest run did, so a failed Friday is visible without Railway's log. No model call; no network.

    python -m unittest tests.test_last_run -v

The database tests run in one rolled-back transaction on synthetic runs dated in the year 2998, so they are the newest run whatever the live table holds.
"""

from __future__ import annotations

import json
import sys
import unittest
import unittest.mock
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import app as site  # noqa: E402
from agents import briefs, budget, last_run, runs  # noqa: E402
from tests import _page  # noqa: E402
from tests._db import needs_db  # noqa: E402

T0 = datetime(2998, 1, 2, 3, 0, 0, tzinfo=timezone.utc)
SECRET = "sk-" + "ant-" + "api03-" + "A" * 28          # a made-up key, built so no key-shaped literal sits in the repository
MODEL_TEXT = "The model said: Anthropic raised $965B and nobody should know"


class Reason(unittest.TestCase):
    def test_a_reason_is_the_exception_type_and_for_a_rejected_request_its_status(self):
        self.assertEqual(last_run.short_reason("ModelRejected: the API rejected the request (400): The following domains are not accessible"), "ModelRejected (HTTP 400)")
        self.assertEqual(last_run.short_reason("ModelRejected: HTTP 404 something"), "ModelRejected (HTTP 404)")
        self.assertEqual(last_run.short_reason("GateFailed: 2 hard-gate failure(s): x"), "GateFailed")
        self.assertEqual(last_run.short_reason("RuntimeError: boom (500)"), "RuntimeError")
        self.assertEqual(last_run.short_reason("abandoned"), "abandoned")
        self.assertEqual(last_run.short_reason("no type here at all"), "failed")
        self.assertIsNone(last_run.short_reason(None))
        self.assertIsNone(last_run.short_reason(""))

    def test_nothing_of_the_message_survives(self):
        for message in (f"ModelRejected: {MODEL_TEXT} {SECRET}", f"RuntimeError: {SECRET}", f"{SECRET}"):
            got = last_run.short_reason(message)
            self.assertNotIn("sk-ant", got)
            self.assertNotIn("965", got)
            self.assertNotIn("model said", got)
            self.assertLessEqual(len(got), 40)


@needs_db
class Status(unittest.TestCase):
    def setUp(self):
        self.conn = budget.connect(autocommit=False)
        self.conn.execute("SELECT 1")
        self.live = self.counts()

    def tearDown(self):
        self.conn.rollback()
        self.conn.close()
        with budget.connect() as check:
            self.assertEqual(self.counts(check), self.live, "a test leaked into the live tables")

    def counts(self, conn=None):
        return (conn or self.conn).execute("SELECT (SELECT count(*) FROM runs), (SELECT count(*) FROM run_stages), (SELECT count(*) FROM briefs)").fetchone()

    def at(self, minutes):
        return T0 + timedelta(minutes=minutes)

    def test_no_run_at_all_is_none(self):
        fake = unittest.mock.Mock()
        fake.execute.return_value.fetchone.return_value = None
        self.assertIsNone(last_run.latest(fake))

    def test_a_published_run(self):
        runs.open_run(self.conn, "1998-W51", self.at(0))
        for n, stage in enumerate(("reader", "framer", "gates", "publish")):
            a = runs.start_stage(self.conn, "1998-W51", stage, self.at(n))
            runs.finish_stage(self.conn, "1998-W51", stage, a, {"artifact": stage}, self.at(n + 1))
        briefs.publish(self.conn, "1998-W51", "1998-W51", {"date": "x", "items": []}, self.at(10))
        self.assertEqual(last_run.latest(self.conn), {"week": "1998-W51", "attempt": "1998-W51", "status": "published", "stage": None, "reason": None,
                                                      "at": "2998-01-02T03:10:00Z"})

    def test_a_failed_run_names_the_stage_and_a_short_reason_and_when(self):
        runs.open_run(self.conn, "1998-W52", self.at(0))
        a = runs.start_stage(self.conn, "1998-W52", "reader", self.at(1))
        runs.fail_stage(self.conn, "1998-W52", "reader", a, "ModelRejected: the API rejected the request (400): domains ['apnews.com']", self.at(2))
        self.assertEqual(last_run.latest(self.conn), {"week": "1998-W52", "attempt": "1998-W52", "status": "failed", "stage": "reader",
                                                      "reason": "ModelRejected (HTTP 400)", "at": "2998-01-02T03:02:00Z"})

    def test_a_later_attempt_is_the_run_that_counts_and_names_its_own_week(self):
        runs.open_run(self.conn, "1998-W52", self.at(0))
        a = runs.start_stage(self.conn, "1998-W52", "reader", self.at(1))
        runs.fail_stage(self.conn, "1998-W52", "reader", a, "RuntimeError: x", self.at(2))
        runs.open_run(self.conn, "1998-W52-r2", self.at(30))
        runs.start_stage(self.conn, "1998-W52-r2", "reader", self.at(31))
        got = last_run.latest(self.conn)
        self.assertEqual((got["week"], got["attempt"], got["status"], got["stage"], got["reason"]), ("1998-W52", "1998-W52-r2", "running", "reader", None))

    def test_a_retry_of_a_failed_stage_that_is_running_reads_as_running(self):
        runs.open_run(self.conn, "1998-W53", self.at(0))
        a = runs.start_stage(self.conn, "1998-W53", "reader", self.at(1))
        runs.fail_stage(self.conn, "1998-W53", "reader", a, "RuntimeError: x", self.at(2))
        runs.start_stage(self.conn, "1998-W53", "reader", self.at(8))
        self.assertEqual(last_run.latest(self.conn)["status"], "running")

    def test_a_run_waiting_between_stages_is_running_at_the_last_stages_end(self):
        runs.open_run(self.conn, "1998-W53", self.at(0))
        a = runs.start_stage(self.conn, "1998-W53", "reader", self.at(1))
        runs.finish_stage(self.conn, "1998-W53", "reader", a, {"artifact": "reader"}, self.at(5))
        got = last_run.latest(self.conn)
        self.assertEqual((got["status"], got["stage"], got["at"]), ("running", None, "2998-01-02T03:05:00Z"))

    def test_a_run_with_no_stage_yet_is_running_since_it_started(self):
        runs.open_run(self.conn, "1998-W53", self.at(0))
        got = last_run.latest(self.conn)
        self.assertEqual((got["status"], got["stage"], got["at"]), ("running", None, "2998-01-02T03:00:00Z"))

    def test_an_abandoned_stage_is_a_failure_named_abandoned(self):
        runs.open_run(self.conn, "1998-W53", self.at(0))
        a = runs.start_stage(self.conn, "1998-W53", "reader", self.at(1))
        runs.fail_stage(self.conn, "1998-W53", "reader", a, "abandoned", self.at(2))
        got = last_run.latest(self.conn)
        self.assertEqual((got["status"], got["stage"], got["reason"]), ("failed", "reader", "abandoned"))

    def test_a_secret_or_model_text_in_the_stored_error_never_reaches_the_answer(self):
        runs.open_run(self.conn, "1998-W54", self.at(0))
        a = runs.start_stage(self.conn, "1998-W54", "reader", self.at(1))
        runs.fail_stage(self.conn, "1998-W54", "reader", a, f"GateFailed: {MODEL_TEXT} {SECRET}", self.at(2))
        text = json.dumps(last_run.latest(self.conn))
        for leak in ("sk-ant", "965", "model said", "nobody"):
            self.assertNotIn(leak, text)
        self.assertIn("GateFailed", text)

    # the route
    def health(self):
        from fastapi.testclient import TestClient
        site._run_cache.update(at=None, value=None)
        site._edition_cache.update(at=None, value=None)
        with unittest.mock.patch.object(site, "_connect", _page.Borrowed(self.conn)), unittest.mock.patch.object(site, "_ledger_ok", return_value=True):
            r = TestClient(site.app).get("/health")
        site._run_cache.update(at=None, value=None)
        site._edition_cache.update(at=None, value=None)
        return r

    def test_health_carries_last_run_for_each_status_and_stays_a_200(self):
        runs.open_run(self.conn, "1998-W55", self.at(0))
        r = self.health()
        self.assertEqual((r.status_code, r.json()["status"], r.json()["last_run"]["status"]), (200, "ok", "running"))
        a = runs.start_stage(self.conn, "1998-W55", "reader", self.at(1))
        runs.fail_stage(self.conn, "1998-W55", "reader", a, "ModelRejected: HTTP 400 x", self.at(2))
        body = self.health().json()["last_run"]
        self.assertEqual((body["status"], body["stage"], body["reason"], body["week"]), ("failed", "reader", "ModelRejected (HTTP 400)", "1998-W55"))
        briefs.publish(self.conn, "1998-W55", "1998-W55", {"date": "x", "items": []}, self.at(20))
        self.assertEqual(self.health().json()["last_run"]["status"], "published")

    def test_no_database_gives_a_null_last_run_and_a_200(self):
        from fastapi.testclient import TestClient
        site._run_cache.update(at=None, value=None)
        with unittest.mock.patch.object(site, "_connect", unittest.mock.Mock(side_effect=RuntimeError("down"))), unittest.mock.patch.object(site, "_ledger_ok", return_value=True):
            r = TestClient(site.app).get("/health")
        site._run_cache.update(at=None, value=None)
        self.assertEqual((r.status_code, r.json()["last_run"]), (200, None))

    def test_the_answer_is_cached_so_a_hit_costs_no_query(self):
        from fastapi.testclient import TestClient
        site._run_cache.update(at=None, value=None)
        calls = []

        def latest(conn):
            calls.append(1)
            return {"status": "published"}
        with unittest.mock.patch.object(site, "_connect", _page.Borrowed(self.conn)), unittest.mock.patch.object(site, "_ledger_ok", return_value=True), \
                unittest.mock.patch.object(last_run, "latest", latest):
            client = TestClient(site.app)
            client.get("/health")
            client.get("/health")
        site._run_cache.update(at=None, value=None)
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
