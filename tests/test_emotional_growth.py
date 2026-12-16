"""Tests for Emotional Connection and Subscriber Growth Engine."""

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.analytics.growth_db import GrowthDatabase, DEFAULT_PILLAR_ALLOCATIONS
from src.evaluation.emotional_growth import EmotionalGrowthEngine, EMOTIONAL_PILLAR_ALLOCATIONS


class TestEmotionalGrowthEngine(unittest.TestCase):
    def test_pillar_allocations_sum_to_one(self):
        self.assertAlmostEqual(sum(EMOTIONAL_PILLAR_ALLOCATIONS.values()), 1.0, places=4)
        self.assertAlmostEqual(sum(DEFAULT_PILLAR_ALLOCATIONS.values()), 1.0, places=4)
        self.assertEqual(EMOTIONAL_PILLAR_ALLOCATIONS["Relatable real-life situations and emotions"], 0.35)
        self.assertEqual(EMOTIONAL_PILLAR_ALLOCATIONS["Movie storytelling, character analysis and meaningful scenes"], 0.25)

    def test_topic_resonance_and_storytelling_outline(self):
        res = EmotionalGrowthEngine.evaluate_topic_resonance(
            topic="Dealing with burnout and silent ambition in your twenties",
            transcript_excerpt="When you work hard for years without seeing external results...",
        )
        self.assertEqual(res["content_pillar"], "Relatable real-life situations and emotions")
        outline = EmotionalGrowthEngine.build_original_storytelling_outline(
            topic="Dealing with burnout and silent ambition",
            context_text="Real conversation about staying consistent before breakthrough.",
            use_local_llm=False,
        )
        for key in (
            "relatable_opening_hook",
            "emotional_connection",
            "meaningful_story_or_example",
            "original_commentary",
            "satisfying_conclusion",
            "natural_discussion_prompt",
        ):
            self.assertTrue(bool(outline.get(key)))
        self.assertTrue(outline["cliche_free"])

    def test_movie_gate_blocks_compilation_and_flags_approval(self):
        comp = EmotionalGrowthEngine.evaluate_movie_and_rights_gate(
            title="Top 10 Scenes from Batman Movie Compilation",
            commentary_text="Short caption only",
        )
        self.assertTrue(comp["blocked"])
        self.assertFalse(comp["auto_publish_allowed"])

        movie_analysis = EmotionalGrowthEngine.evaluate_movie_and_rights_gate(
            title="Why Interstellar's Docking Scene Reveals Human Courage",
            commentary_text=(
                "In this scene Cooper chooses action under impossible pressure because leadership means accepting "
                "uncertainty when every mathematical model tells you to turn back and quit."
            ),
            has_licensed_or_original_visuals=False,
            rights_verified=True,
        )
        self.assertFalse(movie_analysis["blocked"])
        self.assertTrue(movie_analysis["requires_human_approval"])
        self.assertFalse(movie_analysis["auto_publish_allowed"])

    def test_high_views_cannot_override_failed_gates(self):
        gate = EmotionalGrowthEngine.evaluate_movie_and_rights_gate(
            title="Movie Scene Compilation",
            commentary_text="Too short",
        )
        scored = EmotionalGrowthEngine.score_emotional_growth(
            emotional_relatability=80,
            emotional_impact=85,
            shareability=80,
            comment_discussion_potential=75,
            subscriber_conversion_potential=70,
            audience_fit=80,
            originality_storytelling_quality=45,  # below 65 floor
            series_potential=60,
            view_potential=99,
            retention_potential=95,
            rights_gate=gate,
        )
        self.assertFalse(scored["gates_passed"])
        self.assertGreaterEqual(len(scored["gate_failures"]), 2)

    def test_analytics_per_1k_rates_with_sample_guard(self):
        tmp_db = Path(tempfile.mkdtemp()) / "eg_test.db"
        gdb = GrowthDatabase(db_path=tmp_db)
        gdb.save_clip_evaluation({
            "clip_key": "c1",
            "video_id": "v1",
            "title": "Burnout truth",
            "niche": "Relatable Life & Emotions",
            "content_pillar": "Relatable real-life situations and emotions",
            "hook_type": "curiosity",
            "duration_sec": 42.0,
        })
        gdb.record_analytics_snapshot({
            "video_id": "v1",
            "views": 500,
            "likes": 40,
            "comments": 10,
            "shares": 5,
            "subscribers_gained": 3,
        })
        summary = gdb.get_engagement_rates_summary(min_samples_for_adaptation=5)
        p = summary["by_pillar"]["Relatable real-life situations and emotions"]
        self.assertEqual(p["likes_per_1k"], 80.0)
        self.assertEqual(p["comments_per_1k"], 20.0)
        self.assertEqual(p["shares_per_1k"], 10.0)
        self.assertEqual(p["subs_per_1k"], 6.0)
        self.assertFalse(p["sufficient_for_adaptation"])


if __name__ == "__main__":
    unittest.main()
