"""Tests for ChannelGrowthAnalyzer, Hook Library, Experiments, Scorecard, and YPP Progress."""

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.analytics.growth_analyzer import ChannelGrowthAnalyzer, HOOK_LIBRARY
from src.analytics.growth_db import GrowthDatabase


class TestGrowthAnalyzer(unittest.TestCase):
    def test_missing_metrics_preserved_as_none_and_buckets(self):
        tmp_db = Path(tempfile.mkdtemp()) / "ga_test.db"
        gdb = GrowthDatabase(db_path=tmp_db)
        gdb.save_clip_evaluation({
            "clip_key": "k1", "video_id": "v_strong", "title": "Strong Short",
            "niche": "Tech & AI", "content_pillar": "Gaming, internet culture, technology and experimental content",
            "hook_type": "curiosity", "duration_sec": 38.0,
        })
        gdb.record_analytics_snapshot({
            "video_id": "v_strong", "views": 100, "likes": 10, "comments": 2,
            "shares": None, "subscribers_gained": 1, "returning_viewers": None,
        })
        gdb.save_clip_evaluation({
            "clip_key": "k2", "video_id": "v_hvls", "title": "High Views Low Subs",
            "niche": "Gaming & Chaos", "content_pillar": "Gaming, internet culture, technology and experimental content",
            "hook_type": "humor", "duration_sec": 35.0,
        })
        gdb.record_analytics_snapshot({
            "video_id": "v_hvls", "views": 250, "likes": 5, "comments": 0,
            "shares": 0, "subscribers_gained": 0,
        })

        ga = ChannelGrowthAnalyzer(db_path=tmp_db)
        res = ga.analyze_video_performance()
        self.assertEqual(res["total_analyzed"], 2)
        strong_rec = next(r for r in res["records"] if r["video_id"] == "v_strong")
        # Missing shares & returning_viewers must stay None, not 0!
        self.assertIsNone(strong_rec["shares_per_1k"])
        self.assertIsNone(strong_rec["returning_viewers"])
        self.assertEqual(strong_rec["subs_per_1k"], 10.0)
        self.assertEqual(res["high_views_low_subs"][0]["video_id"], "v_hvls")

    def test_hook_library_and_experiments(self):
        self.assertEqual(len(HOOK_LIBRARY), 10)
        tmp_db = Path(tempfile.mkdtemp()) / "exp_test.db"
        GrowthDatabase(db_path=tmp_db)
        ga = ChannelGrowthAnalyzer(db_path=tmp_db)
        exp = ga.create_experiment(
            experiment_id="exp_hook_01",
            hypothesis="Curiosity hook beats statement opener on stayed-to-watch",
            variable_tested="hook_type",
            control_approach="statement",
            test_approach="curiosity",
            confounding_factors="Time of day",
        )
        self.assertEqual(exp["status"], "active")
        done = ga.update_experiment_result(
            "exp_hook_01",
            relevant_videos=["v1", "v2"],
            results={"control_avg": 52.0, "test_avg": 66.0},
            confidence=0.65,
            interpretation="Positive lift, retest with larger N",
            status="completed",
            needs_retest=True,
        )
        self.assertEqual(done["sample_size"], 2)
        self.assertEqual(done["status"], "completed")

    def test_pre_production_scorecard_and_ypp_progress(self):
        pre = ChannelGrowthAnalyzer.evaluate_pre_production(
            topic="Why people stay quiet in meetings",
            recent_genres=["Gaming & Chaos"],
            candidate_genre="Relatable Life & Emotions",
            has_strong_opening=True,
            has_watch_reason=True,
            relatable_or_discussable=True,
            share_worthy=True,
            subscribe_reason=True,
            is_duplicate=False,
            rights_and_policy_ok=True,
        )
        self.assertTrue(pre["eligible"])
        self.assertEqual(pre["pre_production_score"], 100.0)

        blocked = ChannelGrowthAnalyzer.compute_growth_scorecard(
            retention=95, subscriber_conversion=95, shareability=90,
            meaningful_engagement=90, returning_viewer_contribution=90,
            originality=90, audience_relevance=90, relative_performance=90,
            compliance_passed=True, copyright_passed=False,
        )
        self.assertFalse(blocked["eligible_for_publish"])

        ypp = ChannelGrowthAnalyzer.compute_ypp_progress(subscribers=250, public_shorts_views_90d=150_000)
        self.assertEqual(ypp["fan_funding_tier"]["subscribers_progress_pct"], 50.0)
        self.assertEqual(ypp["ad_revenue_tier"]["remaining_subscribers"], 750)
        self.assertFalse(ypp["ad_revenue_tier"]["thresholds_met"])
        self.assertIn("does not guarantee", ypp["note"].lower())


if __name__ == "__main__":
    unittest.main()
