"""Comprehensive tests for Master Upgrade: Adaptive Intelligence, Long-Form & Multi-Channel Telemetry."""

import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from src.analytics.growth_db import GrowthDatabase
from src.intelligence import (
    AdaptiveLearningEngine,
    AudienceLoyaltyEngine,
    DynamicIdentityEngine,
    HookContextAnalyzer,
    LongFormWorkflowEngine,
    MultiChannelTelemetryService,
    MultiDimensionalScorer,
    SharedIntelligenceService,
)
from src.vyro.db import VyroDatabase
from src.vyro.discovery import VyroCampaignDiscovery


class TestMasterIntelligence(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = Path(self.tmp.name) / "growth_test.db"
        self.gdb = GrowthDatabase(db_path=self.db_path)

    def tearDown(self):
        self.tmp.cleanup()

    def _seed_linked_videos(self, count: int = 6):
        with self.gdb._connect() as conn:
            for i in range(count):
                vid = f"vid_{i}"
                conn.execute(
                    """
                    INSERT INTO clip_evaluations (
                        clip_key, video_id, title, niche, hook_type, duration_sec,
                        predicted_viral, predicted_retention, predicted_audience_identity,
                        predicted_subscriber, predicted_engagement, composite_score, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (f"ck_{i}", vid, f"AI Story {i} #Shorts", "Tech & AI", "curiosity", 35.0, 80, 75, 70, 65, 72, 78.0, "2026-12-01T00:00:00+00:00"),
                )
                conn.execute(
                    """
                    INSERT INTO analytics_snapshots (
                        video_id, snapshot_ts, views, avg_pct_viewed, likes, comments, shares, subscribers_gained
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (vid, "2026-12-10T00:00:00+00:00", 120 + i * 20, 82.0, 12, 2, 1, None),
                )

    def test_learning_engine_prediction_vs_actual_and_discoveries(self):
        self._seed_linked_videos(6)
        le = AdaptiveLearningEngine(db_path=self.db_path)
        res = le.sync_and_evaluate_historical()
        self.assertEqual(res["backfilled_predictions"], 6)
        self.assertEqual(res["evaluated_videos"], 6)
        self.assertGreaterEqual(res["discoveries_created"], 1)
        self.assertIsNotNone(res["accuracy"]["mae"])

    def test_15d_format_aware_scoring_and_weakness_flags(self):
        scorer = MultiDimensionalScorer()
        sh = scorer.score_candidate(
            {"view_discovery": 85, "context_completeness": 30, "originality_compliance": 90, "hook_strength": 40},
            content_format="shorts",
        )
        self.assertIn("high_views_poor_context", sh["weakness_flags"])
        self.assertIn("weak_shorts_hook", sh["weakness_flags"])

        lf = scorer.score_candidate(
            {"storytelling": 40, "originality_compliance": 50},
            content_format="long_form",
        )
        self.assertFalse(lf["eligible_for_auto_publish"])
        self.assertIn("weak_longform_story_arc", lf["weakness_flags"])

    def test_dynamic_identities_hooks_loyalty_and_longform(self):
        self._seed_linked_videos(5)
        ids = DynamicIdentityEngine(db_path=self.db_path, min_samples_to_create=3).discover_identities()
        self.assertEqual(ids["identities_count"], 1)
        self.assertEqual(ids["identities"][0]["lifecycle_state"], "emerging")

        ha = HookContextAnalyzer(db_path=self.db_path)
        weak = ha.analyze_opening(opening_text="Hey guys welcome back", full_transcript="Short incomplete", opening_silence_sec=2.0)
        self.assertIn("generic_slow_intro", weak["issues"])
        self.assertIn("opening_dead_air", weak["issues"])
        self.assertFalse(weak["has_payoff"])
        self.assertGreaterEqual(len(ha.refresh_hook_stats()), 1)

        loy = AudienceLoyaltyEngine(db_path=self.db_path).analyze_loyalty()
        self.assertEqual(loy["total_videos"], 5)
        self.assertIsNone(loy["total_returning_viewers"])  # Never fabricated as 0

        lf_eng = LongFormWorkflowEngine(db_path=self.db_path)
        opps = lf_eng.evaluate_shorts_for_longform(min_views=50, limit=3)
        self.assertEqual(len(opps), 3)

    def test_multichannel_telemetry_privacy_consent_and_rollback(self):
        tel = MultiChannelTelemetryService(db_path=self.db_path)
        st = tel.get_settings()
        self.assertEqual(st["telemetry_mode"], "DETAILED")
        self.assertEqual(st["local_retention"], "INDEFINITE")
        self.assertTrue(st["keep_local_metrics"])
        self.assertTrue(st["auto_apply_validated_improvements"])

        q = tel.enqueue_telemetry_record({
            "content_format": "shorts",
            "views": 500,
            "oauth_token": "SECRET_DO_NOT_SEND",
            "raw_comment_text": "private comment",
            "prediction_error": 12.5,
        })
        self.assertTrue(q["queued"])
        self.assertIn("oauth_token", q["rejected_keys"])
        self.assertIn("raw_comment_text", q["rejected_keys"])

        # Shared central service rejects forbidden fields & duplicates
        svc = SharedIntelligenceService()
        self.assertFalse(svc.ingest({"api_key": "123"})["accepted"])
        self.assertTrue(svc.ingest({"installation_id": "i1", "content_format": "shorts", "views": 100})["accepted"])
        self.assertFalse(svc.ingest({"installation_id": "i1", "content_format": "shorts", "views": 100})["accepted"])

        # Regression triggers auto-rollback; improvement auto-adopts
        bad_pkg = tel.validate_and_apply_package({"package_id": "p_bad", "sample_count": 20}, local_baseline_mae=15.0, local_candidate_mae=18.0)
        self.assertEqual(bad_pkg["status"], "rolled_back_regression")
        self.assertFalse(bad_pkg["applied"])

        good_pkg = tel.validate_and_apply_package({"package_id": "p_good", "sample_count": 20}, local_baseline_mae=15.0, local_candidate_mae=11.0)
        self.assertEqual(good_pkg["status"], "adopted_auto")
        self.assertTrue(good_pkg["applied"])

        # Consent withdrawal stops future transmissions
        tel.withdraw_consent()
        blocked = tel.enqueue_telemetry_record({"content_format": "shorts", "views": 999})
        self.assertEqual(blocked["status"], "blocked_consent_off")

    def test_vyro_dormant_state_and_dashboard_endpoints(self):
        vdb = VyroDatabase(db_path=Path(self.tmp.name) / "v.db")
        disc = VyroCampaignDiscovery(db=vdb, state_file=Path(self.tmp.name) / "v_state.json")
        disc.set_dormant()
        self.assertTrue(disc.is_dormant())
        self.assertEqual(disc.run_discovery_cycle()["status"], "dormant")
        disc.reactivate()
        self.assertFalse(disc.is_dormant())

        from src.dashboard.app import app

        client = TestClient(app)
        self.assertEqual(client.get("/api/intelligence/dashboard").status_code, 200)
        self.assertEqual(client.get("/api/intelligence/telemetry").status_code, 200)


if __name__ == "__main__":
    unittest.main()
