"""Run 13, step 2: the Reader's discovery gaps. No network, no model: the fixtures are the Ai2 feed as fetched on 2026-12-12, cut to five items and
to titles, links and dates only (tests/fixtures/feeds-2026-12-12).

    python -m unittest tests.test_discovery_gaps -v
"""

from __future__ import annotations

import re
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from agents import reader, sources  # noqa: E402

FIX = REPO / "tests" / "fixtures" / "feeds-2026-12-12"
FEEDS = {f.id: f for f in reader.FEEDS}


class Registered(unittest.TestCase):
    def test_the_feed_is_registered_at_the_addresses_their_pages_advertise(self):
        self.assertEqual((FEEDS["ai2"].url, FEEDS["ai2"].domain, FEEDS["ai2"].kind), ("https://allenai.org/rss.xml", "allenai.org", "rss"))
        self.assertNotIn("huggingface-blog", FEEDS)             # advertised and dated, but not read: see the comment block in agents/reader.py
        self.assertTrue(any(l.startswith("    # advertised and dated too, and is NOT added") or "NOT added: it is 277 KB" in l for l in (REPO / "agents" / "reader.py").read_text().splitlines()))

    def test_it_belongs_to_a_source_the_seed_creates(self):
        known = {s.id for s in sources.load_seed()} | {s.id for s in sources.load_digest_rows()}
        self.assertIn(FEEDS["ai2"].source_id, known)
        self.assertEqual({r.name: r.domain for r in sources.load_digest_rows()}["Ai2"], "allenai.org")

    def test_the_refusals_are_recorded_in_the_readers_own_comment_block_with_a_date_and_a_status(self):
        src = (REPO / "agents" / "reader.py").read_text()
        block = src[src.index("# NOT discoverable, probed 2026-12-12"):src.index("@dataclass(frozen=True)\nclass Candidate")]
        for place in ("ai.google.dev/gemini-api/docs/changelog", "openai.com/research", "x.ai", "z.ai/blog", "qwenlm.github.io", "api-docs.deepseek.com", "deeplearning.ai"):
            self.assertIn(place, block, place)
        for status in ("HTTP 200", "HTTP 308", "HTTP 403", "HTTP 404"):
            self.assertIn(status, block, status)


class Parsing(unittest.TestCase):
    def test_ai2s_fixture_parses_to_dated_items_on_its_own_domain(self):
        got = reader.parse((FIX / "allenai.xml").read_bytes(), FEEDS["ai2"])
        self.assertEqual(len(got), 5)
        self.assertTrue(all(c.url.startswith("https://allenai.org/") and c.published and c.title for c in got))
        self.assertEqual(got[0].published, datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc))        # an ISO date with an offset, read to UTC

    def test_the_fixtures_hold_titles_links_and_dates_only(self):
        for name in ("allenai.xml",):
            text = (FIX / name).read_text(encoding="utf-8")
            self.assertEqual(sorted(set(re.findall(r"<(\w+)>", text))), ["channel", "item", "link", "pubDate", "title"])
            self.assertLess(len(text), 2500)


if __name__ == "__main__":
    unittest.main()
