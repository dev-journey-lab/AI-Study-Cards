import glob
import os
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import verify_ai_guardrails as guardrails  # noqa: E402


class TestGuardrails(unittest.TestCase):
    def test_valid_topic_allowed(self):
        for topic in ["git", "api", "react", "security", "mcp"]:
            ok, _ = guardrails.validate_topic(topic)
            self.assertTrue(ok, f"Expected valid topic {topic!r} to pass")

    def test_invalid_topics_rejected(self):
        for bad in [["git"], {"topic": "git"}, "", "../.env", "git; rm -rf /", "a" * 51, None]:
            ok, _ = guardrails.validate_topic(bad)
            self.assertFalse(ok, f"Expected invalid topic {bad!r} to be rejected")

    def test_readonly_path_bounds(self):
        ok, _ = guardrails.validate_readonly_path(ROOT, "index.html")
        self.assertTrue(ok)
        for bad in ["../.env", ".env", "/etc/passwd", "sub/../../secret.txt", ["index.html"], ""]:
            ok, _ = guardrails.validate_readonly_path(ROOT, bad)
            self.assertFalse(ok, f"Expected unsafe path {bad!r} to be rejected")

    def test_output_secret_redaction(self):
        leaked = "Token sk-live-1234567890abcdef and Bearer eyJhbGciOiJIUzI1NiJ9"
        cleaned = guardrails.redact_output(leaked)
        self.assertNotIn("sk-live-", cleaned)
        self.assertNotIn("eyJhbGci", cleaned)
        self.assertEqual(cleaned.count("[REDACTED_SECRET]"), 2)


class TestStudyCardsSite(unittest.TestCase):
    def test_all_html_pages_and_internal_links(self):
        html_files = sorted(glob.glob(str(ROOT / "*.html")))
        self.assertEqual(len(html_files), 12, f"Unexpected HTML page count: {html_files}")
        for path_str in html_files:
            content = Path(path_str).read_text(encoding="utf-8")
            self.assertIn("<!DOCTYPE html>", content, path_str)
            self.assertIn("</html>", content, path_str)
            # Check both static HTML href="..." and JS DECKS href: "..."
            refs = set(re.findall(r'href="([^"]+\.html)"', content))
            refs.update(re.findall(r'href:\s*"([^"]+\.html)"', content))
            if Path(path_str).name == "index.html":
                self.assertEqual(len(refs), 11, f"Expected 11 deck links in index.html, got {refs}")
            for href in sorted(refs):
                self.assertTrue((ROOT / href).exists(), f"Broken href {href} in {Path(path_str).name}")

    def test_all_study_pages_have_storage_structure_and_index_keys(self):
        """Static check for storage helper structure and index.html key sync."""
        index_text = (ROOT / "index.html").read_text(encoding="utf-8")
        study_pages = [
            p for p in sorted(ROOT.glob("*.html")) if p.name != "index.html"
        ]
        for page in study_pages:
            text = page.read_text(encoding="utf-8")
            self.assertIn("readJsonMap(", text, page.name)
            self.assertIn("saveCardStatus(", text, page.name)
            self.assertIn("saveUnitDone(", text, page.name)
            self.assertNotIn("saveProgress(", text, page.name)
            m_card = re.search(r'STORAGE_KEY\s*=\s*"([^"]+)"', text)
            m_unit = re.search(r'UNIT_STORAGE_KEY\s*=\s*"([^"]+)"', text)
            self.assertIsNotNone(m_card, page.name)
            self.assertIsNotNone(m_unit, page.name)
            self.assertIn(m_card.group(1), index_text, f"{m_card.group(1)} missing from index.html")
            self.assertIn(m_unit.group(1), index_text, f"{m_unit.group(1)} missing from index.html")

    def test_deck_card_counts_and_category_pills_match_actual_cards(self):
        """Ensure index.html totals, page badges, and category pills match CARDS arrays."""
        index_text = (ROOT / "index.html").read_text(encoding="utf-8")
        deck_entries = re.findall(
            r'href:\s*"([^"]+\.html)"[\s\S]*?total:\s*(\d+)',
            index_text,
        )
        self.assertEqual(len(deck_entries), 11, f"Expected 11 decks in index.html, got {len(deck_entries)}")

        grand_total = 0
        for href, expected_total_str in deck_entries:
            expected_total = int(expected_total_str)
            grand_total += expected_total
            page_text = (ROOT / href).read_text(encoding="utf-8")

            m_cards = re.search(r"const CARDS = \[(.*?)\n\s*\];", page_text, re.DOTALL)
            self.assertIsNotNone(m_cards, f"Could not find CARDS array in {href}")
            cards_block = m_cards.group(1)

            card_ids = [int(x) for x in re.findall(r"\bid:\s*(\d+),", cards_block)]
            self.assertEqual(
                card_ids,
                list(range(1, expected_total + 1)),
                f"Card IDs mismatch in {href}: expected 1..{expected_total}, got {card_ids}",
            )
            m_badge = re.search(r'id="progress-badge"[^>]*>已記住 0 / (\d+)<', page_text)
            self.assertIsNotNone(m_badge, f"Missing progress-badge in {href}")
            self.assertEqual(int(m_badge.group(1)), expected_total, f"Badge count mismatch in {href}")

            m_all = re.search(r'id="cat-all"[^>]*>全部 \((\d+)\)<', page_text)
            self.assertIsNotNone(m_all, f"Missing cat-all pill in {href}")
            self.assertEqual(int(m_all.group(1)), expected_total, f"All-pill count mismatch in {href}")

            cats = re.findall(r'\bcat:\s*"([^"]+)"', cards_block)
            cat_counts = {}
            for cat in cats:
                cat_counts[cat] = cat_counts.get(cat, 0) + 1
            for cat, count in cat_counts.items():
                m_cat = re.search(rf'id="cat-{re.escape(cat)}"[^>]*>[^<]*\((\d+)\)<', page_text)
                self.assertIsNotNone(m_cat, f"Missing cat-{cat} pill in {href}")
                self.assertEqual(
                    int(m_cat.group(1)),
                    count,
                    f"Category pill count mismatch for {cat} ({count}) in {href}",
                )

        self.assertIn(
            f"0 / {grand_total} 題",
            index_text,
            f"Grand total placeholder in index.html should match {grand_total}",
        )


if __name__ == "__main__":
    unittest.main()
