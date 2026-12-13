"""Run 13, step 3: the style leakage check. Free: no model, no network; the one database test is read-only.

    python -m unittest tests.test_leakage -v

The source text below is invented for the test; no real newsletter text is in the repository.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from agents import leakage  # noqa: E402

SOURCE = "Intro line. The quick brown fox jumped over seven lazy dogs by the river bank, then slept. Outro."
LINE8 = "the quick brown fox jumped over seven lazy"            # exactly eight words of the source
SOURCES = {"newsletter.txt": SOURCE}


class Normalising(unittest.TestCase):
    def test_case_punctuation_dashes_quotes_and_slot_tokens_are_ignored(self):
        self.assertEqual(leakage.words("The [[hl|Quick]] brown—fox, “jumped”! [[#s01|over]] [[fn:k|seven]]"),
                         ["the", "quick", "brown", "fox", "jumped", "over", "seven"])
        self.assertEqual(leakage.words("Anthropic\u2019s $965B, up 58.4%"), ["anthropic's", "$965b", "up", "58", "4%"])
        self.assertEqual(leakage.words(None), [])


class Check(unittest.TestCase):
    def test_eight_consecutive_words_are_a_leak_and_seven_are_not(self):
        self.assertEqual([(f["source"], f["field"]) for f in leakage.check({"edition": {"thread": {"body": "Say: " + LINE8 + "."}}}, SOURCES)],
                         [("newsletter.txt", "edition.thread.body")])
        self.assertEqual(leakage.check("the quick brown fox jumped over seven", SOURCES), [])                    # seven words
        self.assertEqual(leakage.check("the quick brown fox jumped over seven big dogs", SOURCES), [])           # seven, then a different word
        self.assertEqual(len(leakage.check("the quick brown fox jumped over seven lazy", SOURCES)), 1)           # eight

    def test_formatting_does_not_hide_a_copied_line(self):
        dressed = "THE [[hl|Quick]] brown — fox, jumped over “seven” lazy dogs"
        self.assertEqual(len(leakage.check({"items": [{"why": dressed}]}, SOURCES)), 1)

    def test_the_length_of_the_longest_shared_run_is_reported_and_not_the_words(self):
        got = leakage.check("x " + "the quick brown fox jumped over seven lazy dogs by the river bank then slept" + " y", SOURCES)
        self.assertEqual(got[0]["words"], 15)
        self.assertNotIn("quick", str(got))
        self.assertEqual(set(got[0]), {"source", "field", "words"})

    def test_a_match_is_found_in_any_field_and_each_one_is_listed(self):
        body = {"items": [{"id": "a", "why": "fine words only here"}, {"id": "b", "example": LINE8}], "edition": {"closing": LINE8}}
        self.assertEqual(sorted(f["field"] for f in leakage.check(body, SOURCES)), ["edition.closing", "items[1].example"])

    def test_ids_and_links_are_not_prose(self):
        self.assertEqual(leakage.check({"id": LINE8, "url": LINE8, "href": LINE8}, SOURCES), [])

    def test_clean_text_is_clean(self):
        self.assertEqual(leakage.check({"edition": {"thread": {"body": "Anthropic published a new model on Tuesday with a longer context window."}}}, SOURCES), [])

    def test_a_gate_line_names_the_field_source_and_length_and_never_the_words(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "mine.txt"
            src.write_text(SOURCE)
            lines = leakage.gate_failures({"edition": {"closing": LINE8}}, extra=[src])
        self.assertEqual(lines, ["leakage — edition.closing shares 8 consecutive words with mine.txt"])
        self.assertNotIn("quick", lines[0])


class Sources(unittest.TestCase):
    def test_the_repos_style_guide_is_a_source_and_a_local_directory_adds_to_it(self):
        self.assertIn("style-guide.md", leakage.load_sources())
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "a.md").write_text("alpha")
            (Path(d) / "b.txt").write_text("beta")
            (Path(d) / "c.json").write_text("{}")
            with unittest.mock.patch.object(leakage, "LOCAL_DIR", Path(d)):
                self.assertTrue({"a.md", "b.txt", "style-guide.md"} <= set(leakage.load_sources()))
                self.assertNotIn("c.json", leakage.load_sources())

    def test_a_line_of_the_style_guide_itself_is_a_warning_and_never_a_block(self):
        guide = (REPO / "config" / "style-guide.md").read_text(encoding="utf-8")
        line = next(l for l in guide.splitlines() if len(leakage.words(l)) >= 12 and not l.startswith("#"))
        body = {"edition": {"thread": {"body": line}}}
        self.assertEqual(leakage.gate_failures(body), [])
        self.assertEqual(len(leakage.gate_warnings(body)), 1)
        self.assertIn("style-guide.md", leakage.gate_warnings(body)[0])

    def test_the_default_source_exists_so_the_check_cannot_fail_open_by_a_moved_file(self):
        for p in leakage.DEFAULT_SOURCES:
            self.assertTrue(p.is_file(), p)

    def test_a_line_of_a_local_source_text_is_a_hard_failure(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "newsletter.txt").write_text(SOURCE)
            with unittest.mock.patch.object(leakage, "LOCAL_DIR", Path(d)):
                self.assertEqual(len(leakage.gate_failures({"edition": {"closing": LINE8}})), 1)
                self.assertEqual(leakage.gate_failures({"edition": {"closing": "nothing shared with any source at all here"}}), [])

    def test_the_local_source_directory_is_not_committed(self):
        self.assertIn("style-sources/", (REPO / ".gitignore").read_text())


class WiredIntoTheGate(unittest.TestCase):
    def test_the_claims_gate_blocks_on_a_source_leak_and_only_warns_on_the_guide(self):
        import ast
        tree = ast.parse((REPO / "agents" / "weekly.py").read_text())
        fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "claims_gates")
        hard = [n for n in ast.walk(fn) if isinstance(n, ast.AugAssign) and getattr(n.target, "id", "") == "hard"
                and "leakage.gate_failures" in ast.unparse(n.value)]
        warn = [n for n in ast.walk(fn) if isinstance(n, ast.AugAssign) and getattr(n.target, "id", "") == "warnings"
                and "leakage.gate_warnings" in ast.unparse(n.value)]
        self.assertEqual((len(hard), len(warn)), (1, 1))


class Cli(unittest.TestCase):
    def test_the_command_skips_a_withdrawn_week_and_reports_each_brief(self):
        import contextlib
        import io
        briefs_in_db = {"2026-W01": {"edition": {"closing": "clean words only"}}, "2026-W02": {"edition": {"closing": LINE8}}}

        class Conn:
            def execute(self, *a):
                return unittest.mock.Mock(fetchall=lambda: [("2026-W01",), ("1999-W20",), ("2026-W02",)])

        @contextlib.contextmanager
        def connect():
            yield Conn()

        def get(conn, bid):
            return (bid, briefs_in_db[bid], None) if bid in briefs_in_db else None
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "mine.txt"
            src.write_text(SOURCE)
            out = io.StringIO()
            with unittest.mock.patch("agents.budget.connect", connect), unittest.mock.patch("agents.briefs.get", get), contextlib.redirect_stdout(out):
                code = leakage.main(["--source", str(src)])
        text = out.getvalue()
        self.assertEqual(code, 1)
        self.assertIn("2026-W01: CLEAN", text)
        self.assertIn("2026-W02: 1 leak(s)", text)
        self.assertNotIn("1999-W20", text)
        self.assertNotIn("quick", text)


if __name__ == "__main__":
    unittest.main()
