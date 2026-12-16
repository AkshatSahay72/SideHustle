"""Tests for Balanced Content Intelligence, Occasional Monologues, and Persistent Learning Repository."""

import csv
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.analytics.growth_db import GrowthDatabase
from src.analytics.learning_repo import PersistentLearningRepository
from src.evaluation.content_intelligence import ContentIntelligenceEngine, FORMAT_REGISTRY


class TestContentIntelligenceAndLearning(unittest.TestCase):
    def test_format_registry_and_diversity_controls(self):
        self.assertEqual(len(FORMAT_REGISTRY), 10)
        recent = [
            {"presentation_format": "thinking_monologue", "content_category": "Relatable Life Experiences"},
            {"presentation_format": "thinking_monologue", "content_category": "Human Psychology & Observations"},
        ]
        pick = ContentIntelligenceEngine.select_diverse_topic_and_format(recent_history=recent, seed=42)
        self.assertNotEqual(pick["presentation_format"], "thinking_monologue")
        self.assertNotEqual(pick["content_category"], "Relatable Life Experiences")

    def test_occasional_monologue_has_natural_ending(self):
        mono = ContentIntelligenceEngine.build_thinking_monologue(
            topic="Why quiet decisions shape your twenties",
            use_local_llm=False,
        )
        self.assertEqual(mono["presentation_format"], "thinking_monologue")
        self.assertTrue(mono["low_distraction_visuals"])
        self.assertNotIn("like and subscribe", mono["script"].lower())

    def test_11_dim_audience_connection_allows_pure_entertainment(self):
        # Funny gaming clip: low serious emotion, high entertainment/curiosity/retention -> still strong!
        res = ContentIntelligenceEngine.score_audience_connection(
            entertainment_value=92,
            curiosity=82,
            retention_potential=88,
            audience_fit=85,
            originality=75,
            shareability=70,
            subscriber_conversion_potential=55,
            emotional_connection=15,
            rights_verified=True,
            policy_compliant=True,
        )
        self.assertTrue(res["gates_passed"])
        self.assertGreaterEqual(res["audience_connection_score"], 70.0)

        # Failed rights gate cannot pass even with high scores
        blocked = ContentIntelligenceEngine.score_audience_connection(
            entertainment_value=99,
            retention_potential=99,
            originality=90,
            rights_verified=False,
        )
        self.assertFalse(blocked["gates_passed"])

    def test_persistent_learning_repo_discoveries_comments_and_export(self):
        tmp_dir = Path(tempfile.mkdtemp())
        db_path = tmp_dir / "learning_test.db"
        GrowthDatabase(db_path=db_path).record_analytics_snapshot({
            "video_id": "vid_101",
            "views": 1200,
            "engaged_views": 900,
            "stayed_to_watch_pct": 68.5,
            "avg_pct_viewed": 94.0,
            "likes": 96,
            "comments": 18,
            "shares": 12,
            "subscribers_gained": 9,
            "returning_viewers": 140,
        })

        repo = PersistentLearningRepository(db_path=db_path)
        repo.record_published_experiment({
            "video_id": "vid_101",
            "topic": "Gaming clutch reaction",
            "content_category": "Gaming & Internet Culture",
            "presentation_format": "gaming_commentary",
            "hook_type": "curiosity",
            "duration_sec": 41.0,
            "experiment_id": "exp_01",
            "hypothesis": "Fast 1.5s visual hook improves stayed-to-watch",
        })
        repo.save_learning_discovery({
            "record_type": "statistical_pattern",
            "observation": "Fast 1.5s hook reached 68.5% stayed-to-watch",
            "hypothesis": "Opening curiosity line boosts retention",
            "supporting_videos": ["vid_101"],
            "observation_count": 1,
            "metrics": {"stayed_to_watch_pct": 68.5},
            "confidence_level": 0.45,
            "confounding_factors": "Single sample size",
            "still_valid": True,
        })
        repo.save_learning_discovery({
            "record_type": "observed_fact",
            "observation": "Generic quote intro had high early dropoff",
            "hypothesis": "Avoid motivational quote openers",
            "supporting_videos": ["vid_099"],
            "observation_count": 2,
            "metrics": {"stayed_to_watch_pct": 31.0},
            "confidence_level": 0.70,
            "still_valid": False,
        })

        comments = repo.analyze_comment_themes(
            "vid_101",
            ["@john_doe what game is this?", "Part 2 please! Love this clip", "reach me at test@example.com"],
        )
        self.assertEqual(comments["comment_count"], 3)
        self.assertNotIn("@john_doe", " ".join(comments["questions"]))
        self.assertNotIn("test@example.com", " ".join(comments["questions"] + comments["future_requests"]))

        report = repo.generate_learning_report()
        self.assertEqual(report["total_experiments"], 1)
        self.assertEqual(len(report["successful_hypotheses"]), 1)
        self.assertEqual(len(report["failed_hypotheses"]), 1)

        exported = repo.export_learning_dataset(output_dir=tmp_dir / "exports")
        self.assertEqual(exported["row_count"], 1)
        csv_p = Path(exported["csv_path"])
        self.assertTrue(csv_p.exists())
        with open(csv_p, "r", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(rows[0]["video_id"], "vid_101")
        self.assertEqual(rows[0]["presentation_format"], "gaming_commentary")


if __name__ == "__main__":
    unittest.main()
