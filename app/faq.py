"""Grounded local FAQ knowledge base. No network calls, no generated answers."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

LOGGER = logging.getLogger(__name__)
TOKEN_RE = re.compile(r"[a-z0-9]+")
STOPWORDS = {
    "a", "about", "an", "and", "are", "at", "be", "can", "could", "do", "does",
    "for", "from", "has", "have", "how", "i", "in", "is", "it", "me", "my", "need",
    "of", "on", "or", "our", "please", "tell", "that", "the", "this", "to", "want",
    "we", "what", "when", "where", "which", "who", "will", "with", "would", "you",
    "your", "much",
}


def _tokens(text: str) -> set[str]:
    return {word for word in TOKEN_RE.findall(text.lower()) if word not in STOPWORDS and len(word) > 1}


class FAQKnowledgeBase:
    """Searches a local JSON list of {id, question, answer, keywords} entries."""

    def __init__(self, entries: list[dict[str, Any]]):
        self.entries = entries

    def __len__(self) -> int:
        return len(self.entries)

    @classmethod
    def load(cls, path: str | Path) -> "FAQKnowledgeBase":
        file_path = Path(path)
        if not file_path.is_file():
            LOGGER.warning("FAQ file not found at %s. Knowledge base is empty.", file_path)
            return cls([])
        try:
            raw = json.loads(file_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"Could not read FAQ knowledge base: {file_path}") from exc
        if not isinstance(raw, list):
            raise ValueError("FAQ file must contain a JSON list of entries.")
        entries: list[dict[str, Any]] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            entry_id = str(item.get("id", "")).strip()
            question = str(item.get("question", "")).strip()
            answer = str(item.get("answer", "")).strip()
            keywords = item.get("keywords", [])
            if not entry_id or not question or not answer:
                continue
            clean_keywords = [str(word) for word in keywords] if isinstance(keywords, list) else []
            entries.append(
                {"id": entry_id, "question": question, "answer": answer, "keywords": clean_keywords}
            )
        return cls(entries)

    def search(self, query: str, limit: int = 2) -> dict[str, Any]:
        """Return the best matching FAQ entries. Never invents an answer."""
        query_tokens = _tokens(query)
        scored: list[tuple[int, dict[str, Any]]] = []
        for entry in self.entries:
            haystack = _tokens(entry["question"] + " " + " ".join(entry.get("keywords", [])))
            overlap = len(query_tokens & haystack)
            if overlap:
                scored.append((overlap, entry))
        scored.sort(key=lambda pair: (-pair[0], pair[1]["id"]))
        matches = [
            {"id": entry["id"], "question": entry["question"], "answer": entry["answer"]}
            for _, entry in scored[: max(1, limit)]
        ]
        note = (
            "Answer only with the matching FAQ text."
            if matches
            else "No FAQ entry matched. Do not guess prices or policy. Tell the caller a team member will confirm and offer to book a call."
        )
        return {"grounded": bool(matches), "matches": matches, "note": note}
