"""Tests for the grounded local FAQ knowledge base."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.faq import FAQKnowledgeBase
from tests.helpers import REAL_FAQ_PATH


class FAQTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.kb = FAQKnowledgeBase.load(REAL_FAQ_PATH)

    def test_real_faq_file_loads(self) -> None:
        self.assertGreaterEqual(len(self.kb), 10)
        ids = {entry["id"] for entry in self.kb.entries}
        self.assertIn("pricing-overview", ids)
        self.assertIn("hours", ids)

    def test_pricing_query_is_grounded(self) -> None:
        result = self.kb.search("How much does a project cost?")
        self.assertTrue(result["grounded"])
        self.assertEqual(result["matches"][0]["id"], "pricing-overview")
        self.assertIn("1,500 US dollars", result["matches"][0]["answer"])

    def test_unknown_query_is_not_grounded(self) -> None:
        result = self.kb.search("Do you repair bicycles?")
        self.assertFalse(result["grounded"])
        self.assertEqual(result["matches"], [])
        self.assertIn("Do not guess", result["note"])

    def test_respects_limit(self) -> None:
        result = self.kb.search("price deposit services hours", limit=1)
        self.assertEqual(len(result["matches"]), 1)

    def test_missing_file_gives_empty_kb(self) -> None:
        kb = FAQKnowledgeBase.load(Path(self.tmp.name) / "missing.json")
        self.assertEqual(len(kb), 0)
        self.assertFalse(kb.search("pricing")["grounded"])

    def test_invalid_json_raises(self) -> None:
        path = Path(self.tmp.name) / "bad.json"
        path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(ValueError):
            FAQKnowledgeBase.load(path)

    def test_non_list_json_raises(self) -> None:
        path = Path(self.tmp.name) / "object.json"
        path.write_text('{"entries": []}', encoding="utf-8")
        with self.assertRaises(ValueError):
            FAQKnowledgeBase.load(path)

    def test_incomplete_entries_are_skipped(self) -> None:
        path = Path(self.tmp.name) / "partial.json"
        path.write_text(
            '[{"id": "good", "question": "Do you sign an NDA?", "answer": "Yes.", "keywords": ["nda"]},'
            ' {"id": "bad", "question": "Missing answer"}, "junk"]',
            encoding="utf-8",
        )
        kb = FAQKnowledgeBase.load(path)
        self.assertEqual(len(kb), 1)
        self.assertTrue(kb.search("nda")["grounded"])

    def test_keyword_variants_match(self) -> None:
        for query in ("What are your hours?", "Are you open on the weekend?", "Do you sign an NDA?"):
            with self.subTest(query=query):
                self.assertTrue(self.kb.search(query)["grounded"])


if __name__ == "__main__":
    unittest.main()
