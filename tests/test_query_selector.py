import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.intelligence.query_selector import AdaptiveQuerySelector


class TestAdaptiveQuerySelector(unittest.TestCase):
    def _make_selector(self, tmpdir: Path, **kwargs) -> AdaptiveQuerySelector:
        return AdaptiveQuerySelector(
            growth_db_path=tmpdir / "growth.db",
            learning_db_path=tmpdir / "learning.db",
            dev_db_path=tmpdir / "dev.db",
            memory_db_path=tmpdir / "mem.db",
            urgent_news_file=tmpdir / "urgent_news.json",
            history_file=tmpdir / "history.json",
            **kwargs,
        )

    def test_verified_urgent_news_boosted_and_unverified_rejected(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            p = Path(td)
            now = datetime.now(timezone.utc)
            news = [
                {
                    "trend_id": "trd_ok",
                    "title": "Major Global Tech Outage Disrupts Airlines",
                    "summary": "Confirmed worldwide outage",
                    "verified": True,
                    "verification_status": "corroborated",
                    "corroborating_sources": ["bbc_world", "nyt_world"],
                    "urls": ["https://bbc.co.uk/news/1", "https://nytimes.com/2"],
                    "detected_at": now.isoformat(),
                },
                {
                    "trend_id": "trd_single",
                    "title": "Unverified Single Source Rumor",
                    "verified": True,
                    "verification_status": "corroborated",
                    "corroborating_sources": ["bbc_world"],
                    "urls": ["https://bbc.co.uk/news/3"],
                    "detected_at": now.isoformat(),
                },
                {
                    "trend_id": "trd_same_domain",
                    "title": "Syndicated Duplicate Report",
                    "verified": True,
                    "verification_status": "corroborated",
                    "corroborating_sources": ["feed_a", "feed_b"],
                    "urls": ["https://example.com/a", "https://www.example.com/b"],
                    "detected_at": now.isoformat(),
                },
                {
                    "trend_id": "trd_stale",
                    "title": "Old Week News Item",
                    "verified": True,
                    "verification_status": "corroborated",
                    "corroborating_sources": ["bbc_world", "nyt_world"],
                    "urls": ["https://bbc.co.uk/old", "https://nytimes.com/old"],
                    "detected_at": (now - timedelta(hours=72)).isoformat(),
                },
            ]
            (p / "urgent_news.json").write_text(json.dumps(news), encoding="utf-8")
            qs = self._make_selector(p)
            verified = qs.load_verified_urgent_news()
            self.assertEqual(len(verified), 1)
            self.assertEqual(verified[0]["trend_id"], "trd_ok")

            ranked = qs.select_next_queries(["normal tech podcast"], limit=5, include_urgent_news=True)
            self.assertEqual(ranked[0]["bucket"], "urgent_news")
            self.assertIn("trd_ok", ranked[0]["trend_ids"])
            self.assertGreater(ranked[0]["selection_score"], 60.0)

    def test_technical_throttle_differs_from_quality_penalty(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            p = Path(td)
            qs = self._make_selector(p)
            state = {
                "model_version": "baseline_heuristic",
                "driver_weights": {"engagement": 0.25, "series": 0.2, "subscriber": 0.2},
                "open_notes": [
                    {
                        "note_id": "sl_youtube_rate_limit",
                        "category": "youtube_rate_limit",
                        "occurrences": 2,
                        "mistake_summary": "alpha podcast 429 rate limit",
                    },
                    {
                        "note_id": "sl_low_virality_score",
                        "category": "low_virality_score",
                        "occurrences": 3,
                        "mistake_summary": "beta stream boring clip",
                    },
                ],
                "historical_outcomes": [],
                "verified_news": [],
            }
            tech = qs.score_candidate_query("alpha podcast", base_score=50.0, state=state)
            qual = qs.score_candidate_query("beta stream", base_score=50.0, state=state)
            # Technical throttle should be much lighter than repeated content-quality penalty
            self.assertGreater(tech["selection_score"], qual["selection_score"])
            self.assertTrue(any("temp_throttle:youtube_rate_limit" in s for s in tech["negative_signals"]))
            self.assertTrue(any("quality_lesson:low_virality_score" in s for s in qual["negative_signals"]))

    def test_rollback_preserves_original_order(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            p = Path(td)
            qs = self._make_selector(p, enabled=False)
            candidates = ["first query", "second query", "third query"]
            out = qs.select_next_queries(candidates, limit=3)
            self.assertEqual([x["original_query"] for x in out], candidates)
            self.assertTrue(all(x["bucket"] == "baseline_rollback" for x in out))

    def test_explainability_and_experimental_bonus(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            p = Path(td)
            qs = self._make_selector(p)
            out = qs.select_next_queries(["untested astronomy explainer", "untested history mystery"], limit=2)
            self.assertEqual(len(out), 2)
            for rec in out:
                for key in (
                    "original_query",
                    "adjusted_query",
                    "selection_score",
                    "positive_signals",
                    "negative_signals",
                    "lesson_ids",
                    "trend_ids",
                    "model_version",
                    "timestamp",
                ):
                    self.assertIn(key, rec)
                self.assertEqual(rec["bucket"], "experimental")
                self.assertEqual(rec["evidence_tier"], "untested")
                self.assertGreater(rec["selection_score"], 50.0)


if __name__ == "__main__":
    unittest.main()
