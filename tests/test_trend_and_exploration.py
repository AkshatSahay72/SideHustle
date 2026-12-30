"""Tests for TrendIntelligenceAgent and ExplorationEngine."""

import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from src.intelligence.exploration_engine import ExplorationEngine
from src.intelligence.trend_agent import TrendIntelligenceAgent


class TestTrendAndExploration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = Path(self.tmp.name) / "growth_tr.db"

    def tearDown(self):
        self.tmp.cleanup()

    def test_trend_dedup_lifecycle_and_13d_scoring(self):
        ag = TrendIntelligenceAgent(db_path=self.db_path, feeds={})
        # Single observation must remain 'emerging' (never labeled trending/accelerating)
        t1 = ag.ingest_observation(
            topic="New Local AI Video Model Released",
            source_name="hn_tech",
            source_url="https://news.ycombinator.com/item?id=1",
            interest_signal=10.0,
            discussion_count=20,
            observed_at="2026-12-28T10:00:00+00:00",
        )
        self.assertEqual(t1["lifecycle_stage"], "emerging")
        self.assertEqual(t1["observation_count"], 1)
        self.assertEqual(len(t1["scoring_breakdown"]), 13)
        self.assertTrue(t1["is_experimental"])  # Unfamiliar topic still accepted

        # Second observation from a second source deduplicates and advances lifecycle to accelerating
        t2 = ag.ingest_observation(
            topic="Local AI Video Model Released New",
            source_name="google_trends_in",
            source_url="https://trends.google.com/example",
            interest_signal=22.0,
            discussion_count=45,
            observed_at="2026-12-30T10:00:00+00:00",
        )
        self.assertEqual(t1["trend_id"], t2["trend_id"])
        self.assertEqual(t2["observation_count"], 2)
        self.assertEqual(t2["source_diversity"], 2)
        self.assertEqual(t2["lifecycle_stage"], "accelerating")
        self.assertGreater(t2["opportunity_score"], t1["opportunity_score"])

        daily = ag.generate_daily_report()
        weekly = ag.generate_weekly_report()
        self.assertEqual(daily["total_tracked_trends"], 1)
        self.assertIn("accelerating", weekly["lifecycle_distribution"])

    def test_exploration_allocation_experiments_and_diversity(self):
        ex = ExplorationEngine(db_path=self.db_path, proven_target_pct=60.0)
        alloc = ex.get_adaptive_allocation(recent_win_rate=0.75)
        self.assertGreaterEqual(alloc["proven_pct"], 50.0)
        self.assertLess(alloc["proven_pct"], 60.0)  # Shifts toward more exploration on wins
        alloc_safe = ex.get_adaptive_allocation(recent_win_rate=0.1)
        self.assertLessEqual(alloc_safe["proven_pct"], 75.0)
        self.assertGreater(alloc_safe["proven_pct"], 60.0)  # Shifts safer on weak wins

        exp = ex.propose_experiment(
            hypothesis="Emotional story hook beats highlight clip",
            variable_tested="hook_style",
            control_approach="highlight",
            test_approach="emotional_story",
        )
        # Single upload must be inconclusive
        r1 = ex.evaluate_experiment(exp["experiment_id"], sample_size=1, baseline_metric=60.0, test_metric=90.0)
        self.assertEqual(r1["status"], "inconclusive")

        # Repeated strong win validates
        r2 = ex.evaluate_experiment(exp["experiment_id"], sample_size=8, baseline_metric=60.0, test_metric=78.0)
        self.assertEqual(r2["status"], "validated")

        # Unsuccessful experiment is preserved
        exp2 = ex.propose_experiment(
            hypothesis="Slow monologue intro",
            variable_tested="intro_pacing",
            control_approach="fast",
            test_approach="slow_10s",
        )
        r3 = ex.evaluate_experiment(exp2["experiment_id"], sample_size=6, baseline_metric=70.0, test_metric=50.0)
        self.assertEqual(r3["status"], "unsuccessful")
        st = ex.get_status()
        self.assertEqual(st["unsuccessful_preserved_count"], 1)

        # Diversity check catches near-duplicate topics
        self.assertTrue(ex.check_diversity("AI startup crash story", ["AI startup crash story explained"])["is_repetitive"])
        self.assertFalse(ex.check_diversity("Ancient Roman engineering mystery", ["AI startup crash story"])["is_repetitive"])

    def test_trend_and_exploration_api_endpoints(self):
        from src.dashboard.app import app

        client = TestClient(app)
        self.assertEqual(client.get("/api/trends/dashboard").status_code, 200)
        self.assertEqual(client.get("/api/exploration/status").status_code, 200)


if __name__ == "__main__":
    unittest.main()
