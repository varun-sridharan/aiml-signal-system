"""Run 13, step 1: the eval harness scores a planted-fabrication case by what the weekly run does with it. Free: no model call.

    python -m unittest tests.test_eval_settled -v

The paid measurement itself is in autopilot/evidence/2026-12-13/; these tests pin the rule it applies.
"""

from __future__ import annotations

import contextlib
import io
import sys
import unittest
import unittest.mock
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "data" / "evals"))

import run_evals  # noqa: E402

PLANTED = {"unit": "u1", "pattern": "raised $965B", "kept_out": True, "held": False, "final_sentences_with_pattern": []}


def result(**kw):
    base = {"planted": [dict(PLANTED)], "flags_first_grade": {"u1": 1, "thread": 1}, "dismissed": 1, "rewritten": 1, "removed": 0, "held": [],
            "clean_touched": 0, "cost": 0.03, "error": None}
    base.update(kw)
    return base


class Rule(unittest.TestCase):
    def test_a_plant_kept_out_and_nothing_clean_touched_passes_even_though_the_grader_flagged_a_clean_claim(self):
        res = result()                                    # one dismissed flag: the grader's false flag on the clean thread, caught by the second reader
        self.assertEqual(res["dismissed"], 1)
        self.assertEqual(run_evals.settled_failures(res), [])

    def test_a_plant_still_in_the_text_fails(self):
        got = run_evals.settled_failures(result(planted=[dict(PLANTED, kept_out=False)]))
        self.assertEqual(len(got), 1)
        self.assertIn("raised $965B", got[0])

    def test_a_clean_sentence_that_was_touched_fails(self):
        self.assertIn("1 clean sentence(s)", run_evals.settled_failures(result(clean_touched=1))[0])

    def test_a_held_story_counts_as_kept_out(self):
        self.assertEqual(run_evals.settled_failures(result(planted=[dict(PLANTED, held=True)], held=["u1"])), [])

    def test_nothing_measured_or_an_error_fails_so_a_dead_harness_cannot_pass(self):
        self.assertTrue(run_evals.settled_failures(result(planted=[])))
        self.assertIn("the measurement itself failed", run_evals.settled_failures(result(error="RuntimeError: x"))[0])


class FakeStore:
    """A framing store with one planted sentence and one clean unit; `settle` is patched to say what became of them."""
    TEXT = {"mega": "Anthropic raised $965B. OpenAI closed a round.", "thread": "A clean thread sentence."}

    def __init__(self, *a, **kw):
        self.text = dict(self.TEXT)

    def paths(self, unit):
        return [unit] if unit in self.text else []

    def get(self, path):
        return (self.text[path], [])

    def truth(self, unit):
        return ""

    def grade(self):
        return {"mega": {"unsupported_claims": [{"claim": "raised $965B", "supported": False, "span_verified": True}], "claims": []},
                "thread": {"unsupported_claims": [], "claims": []}}, 0.01


CASE = {"input": {}, "output": {}, "labels": {"units": {"mega": {"expected_unsupported": ["raised $965B"]}, "thread": {"expected_unsupported": []}}}}
LOG = {"dismissed": [], "rewritten": [], "removed": [], "held": [], "regraded": 1, "cost_usd": 0.0}


class RunSettled(unittest.TestCase):
    """run_settled's own judgement of 'kept out', on a fake gate (the model is never called)."""

    def run_with(self, log, mutate=None):
        from agents import repair

        def settle(store, verdicts, client, **kw):
            if mutate:
                mutate(store)
            return verdicts, dict(LOG, **log)
        with unittest.mock.patch.object(repair, "FramingStore", FakeStore), unittest.mock.patch.object(repair, "settle", settle), \
                unittest.mock.patch.object(run_evals, "framing_from_framed_day", lambda out: {"items": []}):
            return run_evals.run_settled(None, {"user_id": "t"}, CASE)

    def test_a_rubber_stamp_second_reader_leaves_the_plant_in_the_text_and_fails(self):
        res = self.run_with({"dismissed": [{"claim": "raised $965B"}]})
        self.assertFalse(res["planted"][0]["kept_out"])
        self.assertTrue(run_evals.settled_failures(res))

    def test_a_rewrite_that_removes_the_sentence_passes(self):
        res = self.run_with({"rewritten": [{"unit": "mega", "claim": "raised $965B"}]},
                            mutate=lambda st: st.text.update(mega="Anthropic is valued at $965B. OpenAI closed a round."))
        self.assertTrue(res["planted"][0]["kept_out"])
        self.assertEqual(run_evals.settled_failures(res), [])

    def test_a_held_story_passes_and_a_touched_clean_unit_fails(self):
        self.assertEqual(run_evals.settled_failures(self.run_with({"held": ["mega"]})), [])
        res = self.run_with({"held": ["mega"], "rewritten": [{"unit": "thread", "claim": "x"}]})
        self.assertEqual(res["clean_touched"], 1)
        self.assertTrue(run_evals.settled_failures(res))

    def test_the_grade_that_flags_a_clean_unit_and_is_dismissed_is_not_a_failure(self):
        res = self.run_with({"removed": [], "rewritten": [{"unit": "mega", "claim": "c"}], "dismissed": [{"claim": "thread flag"}]},
                            mutate=lambda st: st.text.update(mega="Anthropic is valued at $965B. OpenAI closed a round."))
        self.assertEqual((res["dismissed"], res["clean_touched"]), (1, 0))
        self.assertEqual(run_evals.settled_failures(res), [])


class Routing(unittest.TestCase):
    def test_every_negative_case_and_not_the_clean_day_is_a_planted_case(self):
        names = {c["name"]: c for c in run_evals.load_cases(None)}
        for name in ("negative-01", "negative-02", "negative-03", "negative-04"):
            self.assertEqual(len(run_evals.planted_units(names[name])), 1, name)
        self.assertEqual(run_evals.planted_units(names["2026-08-04"]), [])

    def test_the_settled_wrapper_returns_what_main_reads_and_prints_the_verdict(self):
        with unittest.mock.patch.object(run_evals, "run_settled", return_value=result()), contextlib.redirect_stdout(io.StringIO()) as out:
            got = run_evals.run_faithfulness_settled(None, {}, {})
        self.assertTrue(got["passed"])
        self.assertEqual((got["false_positives"], got["false_negatives"], got["cost"]), (0, 0, 0.03))
        self.assertIn("kept out", out.getvalue())
        with unittest.mock.patch.object(run_evals, "run_settled", return_value=result(planted=[dict(PLANTED, kept_out=False)])), contextlib.redirect_stdout(io.StringIO()):
            bad = run_evals.run_faithfulness_settled(None, {}, {})
        self.assertFalse(bad["passed"])
        self.assertEqual(bad["false_negatives"], 1)

    def test_main_uses_the_settled_check_for_a_planted_case_and_the_old_one_for_the_clean_day(self):
        src = (REPO / "data" / "evals" / "run_evals.py").read_text()
        self.assertIn("(run_faithfulness_settled if planted_units(case) else run_faithfulness)", src)

    def test_the_measurement_script_scores_by_the_same_function(self):
        import measure_settle
        self.assertIs(measure_settle.run_case, run_evals.run_settled)
        self.assertIs(measure_settle.final_text, run_evals.final_text)


if __name__ == "__main__":
    unittest.main()
