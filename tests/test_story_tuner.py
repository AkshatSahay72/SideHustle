"""Unit tests for StoryResponseTuner (anti-fake-news gate + response-based tuning)."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from src.intelligence.story_tuner import StoryResponseTuner


class TestStoryResponseTuner(unittest.TestCase):
    def test_validate_news_rejects_unverified_and_single_source(self):
        self.assertFalse(StoryResponseTuner.validate_news_item({"verified": False})["ok"])
        single = {
            "verified": True,
            "verification_status": "corroborated",
            "corroborating_sources": ["bbc_world"],
            "urls": ["https://www.bbc.co.uk/news/a"],
            "title": "Single source report",
        }
        self.assertFalse(StoryResponseTuner.validate_news_item(single)["ok"])

    def test_validate_news_rejects_same_domain_duplicate(self):
        same_dom = {
            "verified": True,
            "verification_status": "corroborated",
            "corroborating_sources": ["feed_a", "feed_b"],
            "urls": ["https://example.com/article-1", "https://www.example.com/article-2"],
            "title": "Two links on same domain",
        }
        res = StoryResponseTuner.validate_news_item(same_dom)
        self.assertFalse(res["ok"])
        self.assertIn("insufficient_independent_domains", res["reason"])

    def test_validate_news_accepts_two_independent_sources_and_domains(self):
        good = {
            "verified": True,
            "verification_status": "corroborated",
            "corroborating_sources": ["bbc_world", "nyt_world"],
            "urls": [
                "https://www.bbc.co.uk/news/articles/123",
                "https://www.nytimes.com/2027/01/01/world/story.html",
            ],
            "title": "Verified global report across two outlets",
            "summary": "Confirmed by both BBC and NYT.",
        }
        res = StoryResponseTuner.validate_news_item(good)
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["sources"]), 2)
        self.assertEqual(len(res["domains"]), 2)

    def test_deduplicates_overlapping_news_headlines(self):
        with tempfile.TemporaryDirectory() as td:
            nf = Path(td) / "urgent_news.json"
            nf.write_text(
                json.dumps([
                    {
                        "trend_id": "t1",
                        "title": "Tour bus crashes in Turkey killing 23",
                        "summary": "First copy",
                        "verified": True,
                        "verification_status": "corroborated",
                        "corroborating_sources": ["bbc_world", "nyt_world"],
                        "urls": ["https://bbc.co.uk/1", "https://nytimes.com/1"],
                    },
                    {
                        "trend_id": "t2",
                        "title": "Tour Bus Crash in Turkey Kills at Least 23",
                        "summary": "Duplicate copy",
                        "verified": True,
                        "verification_status": "corroborated",
                        "corroborating_sources": ["bbc_world", "nyt_world"],
                        "urls": ["https://bbc.co.uk/1", "https://nytimes.com/1"],
                    },
                ]),
                encoding="utf-8",
            )
            tuner = StoryResponseTuner(urgent_news_path=nf, tuning_path=Path(td) / "tune.json")
            out = tuner.list_verified_news_candidates(limit=5)
            self.assertEqual(len(out), 1)

    def test_observe_and_tune_adapts_on_low_retention(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            db = Path(td) / "growth.db"
            conn = sqlite3.connect(str(db))
            conn.execute(
                """
                CREATE TABLE analytics_snapshots (
                    video_id TEXT, views REAL, likes REAL, comments REAL,
                    shares REAL, subscribers_gained REAL, avg_pct_viewed REAL, captured_at TEXT
                )
                """
            )
            for i in range(1, 4):
                conn.execute(
                    "INSERT INTO analytics_snapshots VALUES (?, 500, 10, 2, 1, 2, 30.0, '2027-01-01T00:00:00Z')",
                    (f"vid_{i}",),
                )
            conn.commit()
            conn.close()

            slog = Path(td) / "stories.json"
            slog.write_text(
                json.dumps([
                    {"style": "spicy_story", "longform": {"youtube_video_id": f"vid_{i}"}, "shorts_parts": []}
                    for i in range(1, 4)
                ]),
                encoding="utf-8",
            )
            tuner = StoryResponseTuner(
                db_path=db,
                story_log_path=slog,
                tuning_path=Path(td) / "tune.json",
                urgent_news_path=Path(td) / "news.json",
            )
            prof = tuner.observe_and_tune()
            self.assertEqual(prof["evidence_tier"], "emerging")
            self.assertEqual(prof["observed_videos"], 3)
            self.assertEqual(prof["tts_speed"], 1.00)
            self.assertEqual(prof["shorts_part_max_sec"], 48.0)

            tuner.add_user_note("Keep opening hooks punchy under 12 words")
            directives = tuner.get_prompt_directives("verified_news_story")
            self.assertIn("STRICT FACTUAL RULE", directives)
            self.assertIn("punchy under 12 words", directives)


if __name__ == "__main__":
    unittest.main()
