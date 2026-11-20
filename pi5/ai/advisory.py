"""Predefined management recommendations for a diagnosis.

The scanner does not generate advice. It looks up the diagnosed class in
``pi5/advisory.json``, a fixed table of evidence-based actions with sources
that the research team maintains and an agronomist reviews. When the fused
confidence is below ``min_confidence`` the "uncertain" entry is returned
instead, so a doubtful reading never leads to a specific action.

Each entry: ``title``, ``actions`` (``screen``: one short line for the 2.4"
display, ``detail``: the full sentence for records and the website) and
``sources``. While ``reviewed`` is false the advice is flagged as a draft
on the screen and in every stored scan.
"""

import json
import os

try:
    from config import ADVISORY_PATH
except ImportError:  # pragma: no cover
    from pi5.config import ADVISORY_PATH


class Advisory:
    def __init__(self, path=ADVISORY_PATH):
        self.path = path
        self.data = None
        try:
            with open(path, encoding="utf-8") as f:
                self.data = json.load(f)
        except (OSError, ValueError) as exc:
            print(f"[advisory] recommendations unavailable ({exc})")

    @property
    def available(self):
        return bool(self.data)

    @property
    def reviewed(self):
        return bool(self.data and self.data.get("reviewed"))

    def lookup(self, diagnosis, confidence):
        """Recommendation dict for a result, or None if none is defined."""
        if not self.data:
            return None
        uncertain = float(confidence or 0.0) < float(self.data.get("min_confidence", 0.6))
        entry = self.data.get("uncertain") if uncertain else self.data["classes"].get(diagnosis)
        if not entry:
            return None
        return {
            "diagnosis": diagnosis,
            "uncertain": uncertain,
            "title": entry["title"],
            "actions": [a["screen"] for a in entry["actions"]],
            "details": [a["detail"] for a in entry["actions"]],
            "sources": list(entry.get("sources", [])),
            "reviewed": self.reviewed,
            "version": self.data.get("version"),
        }
