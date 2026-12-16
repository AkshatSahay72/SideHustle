"""End-to-end controlled workflow tests for the Autonomous Vyro Pipeline."""

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from src.vyro.compliance import VyroComplianceEngine
from src.vyro.db import VyroDatabase
from src.vyro.discovery import VyroCampaignDiscovery
from src.vyro.feasibility import get_capability_matrix, get_platform_compatibility
from src.vyro.intelligence import VyroOpportunityIntelligence
from src.vyro.learning import VyroLearningEngine
from src.vyro.pipeline import VyroPipelineOrchestrator
from src.vyro.publisher import VyroPublishingManager


class TestVyroPipeline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "vyro_test.db"
        self.db = VyroDatabase(db_path=self.db_path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_feasibility_and_india_compatibility(self):
        matrix = get_capability_matrix()
        self.assertIn("A_fully_automatable", matrix["capability_matrix"])
        self.assertIn("B_automatable_after_auth_or_approval", matrix["capability_matrix"])
        self.assertIn("C_must_remain_manual", matrix["capability_matrix"])
        self.assertFalse(matrix["platform_facts"]["api_and_terms_restrictions"]["public_creator_api"])

        compat_in = get_platform_compatibility(["tiktok", "youtube_shorts", "instagram_reels"], region="IN")
        self.assertEqual(compat_in["usable_platforms"], ["youtube_shorts", "instagram_reels"])
        self.assertEqual(compat_in["excluded_platforms"][0]["platform"], "tiktok")

    def test_discovery_snapshots_and_opportunity_ranking(self):
        disc = VyroCampaignDiscovery(db=self.db)
        future = (datetime.now(timezone.utc) + timedelta(days=5)).isoformat()
        res = disc.ingest_campaigns(
            [
                {
                    "campaign_id": "camp_1",
                    "title": "Podcast Clipping Sprint",
                    "brand_name": "TestBrand",
                    "cpm_usd": 2.5,
                    "total_budget_usd": 2000.0,
                    "remaining_budget_usd": 1500.0,
                    "min_views": 5000,
                    "deadline_at": future,
                    "platforms": ["youtube_shorts", "tiktok"],
                    "source_urls": ["https://youtube.com/watch?v=abc123"],
                    "license_terms": "Standard campaign license with perpetual usage.",
                }
            ]
        )
        self.assertEqual(res["discovered"], 1)
        camp = self.db.get_campaign("camp_1")
        self.assertTrue(camp["unusual_license_flag"])

        self.db.register_account(platform="youtube_shorts", handle="@vyro_creator_in", region="IN", authorized=True)
        intel = VyroOpportunityIntelligence(db=self.db, creator_region="IN")
        ranked = intel.rank_campaigns()
        self.assertEqual(len(ranked), 1)
        self.assertEqual(ranked[0]["eligibility_status"], "eligible")
        self.assertTrue(ranked[0]["requires_user_authorization"])
        self.assertGreater(ranked[0]["opportunity_score"], 0.0)

        # Budget exhaustion closes campaign
        disc.ingest_campaigns([{"campaign_id": "camp_1", "remaining_budget_usd": 0.0}])
        alerts = disc.monitor_active_campaigns()
        self.assertTrue(any("exhausted" in a.lower() for a in alerts))
        self.assertEqual(self.db.get_campaign("camp_1")["status"], "closed")

    def test_compliance_engine_blocks_personal_brand_and_unauth(self):
        future = (datetime.now(timezone.utc) + timedelta(days=3)).isoformat()
        self.db.upsert_campaign(
            {
                "campaign_id": "camp_comp",
                "title": "Tech Launch",
                "cpm_usd": 2.0,
                "remaining_budget_usd": 1000.0,
                "deadline_at": future,
                "platforms": ["youtube_shorts"],
                "source_urls": ["https://youtube.com/watch?v=src1"],
                "disclosures_required": ["#ad"],
            }
        )
        self.db.authorize_campaign("camp_comp", authorized=True)
        self.db.register_account(platform="youtube_shorts", handle="@vyro_tech", region="IN", authorized=True)
        comp = VyroComplianceEngine(db=self.db)
        camp = self.db.get_campaign("camp_comp")

        bad_job = self.db.create_job(
            campaign_id="camp_comp",
            platform="youtube_shorts",
            account_identity="akisidehustle@gmail.com",
            source_url="https://youtube.com/watch?v=other",
            title="Aki SideHustle guaranteed income",
        )
        bad_job["caption_text"] = "No disclosure here"
        bad_job["clip_duration_sec"] = 35.0
        rep_bad = comp.verify_clip(camp, bad_job)
        self.assertFalse(rep_bad["passed"])
        self.assertEqual(rep_bad["recommended_state"], "PAUSED_APPROVAL")

        good_job = self.db.create_job(
            campaign_id="camp_comp",
            platform="youtube_shorts",
            account_identity="vacc_youtube_shorts_vyro_tech",
            source_url="https://youtube.com/watch?v=src1",
            title="AI Hardware Breakdown",
        )
        good_job["caption_text"] = "Amazing breakdown #ad"
        good_job["clip_duration_sec"] = 35.0
        rep_good = comp.verify_clip(camp, good_job)
        self.assertTrue(rep_good["passed"])
        self.assertEqual(rep_good["recommended_state"], "COMPLIANCE_CHECKED")

    def test_publishing_submission_earnings_and_payout_guard(self):
        future = (datetime.now(timezone.utc) + timedelta(days=5)).isoformat()
        self.db.upsert_campaign(
            {
                "campaign_id": "camp_pay",
                "title": "Creator Pay Test",
                "campaign_type": "collab",
                "cpm_usd": 3.0,
                "remaining_budget_usd": 1000.0,
                "min_views": 5000,
                "deadline_at": future,
                "platforms": ["youtube_shorts"],
                "source_urls": ["https://youtube.com/watch?v=src2"],
            }
        )
        self.db.authorize_campaign("camp_pay", authorized=True)
        self.db.register_account(platform="youtube_shorts", handle="@vyro_pay", region="IN", authorized=True)
        camp = self.db.get_campaign("camp_pay")
        pub = VyroPublishingManager(db=self.db)

        job = self.db.create_job(
            campaign_id="camp_pay",
            platform="youtube_shorts",
            account_identity="vacc_youtube_shorts_vyro_pay",
            source_url="https://youtube.com/watch?v=src2",
            title="Collab Clip",
            initial_state="COMPLIANCE_CHECKED",
        )
        # Collab campaign pauses for pre-posting review
        collab_res = pub.publish_and_prepare_submission(camp, job)
        self.assertEqual(collab_res["state"], "PAUSED_APPROVAL")

        # Confirm live post & Vyro submission
        pub.confirm_live_post(job["job_id"], "https://youtube.com/shorts/xyz123", "xyz123")
        sub = pub.confirm_vyro_submission(job["job_id"], "vyro_sub_999")
        self.assertEqual(sub["state"], "UNDER_REVIEW")
        self.assertEqual(sub["submission_id"], "vyro_sub_999")

        # Below 5,000 min views -> $0 pending
        earn_low = pub.update_performance_and_earnings(job["job_id"], verified_views=3200, approval_status="approved")
        self.assertEqual(earn_low["pending_earnings_usd"], 0.0)

        # Above 5,000 min views & verified -> $30 approved
        earn_high = pub.update_performance_and_earnings(
            job["job_id"],
            verified_views=10000,
            approval_status="approved",
            approved_earnings_usd=30.0,
        )
        self.assertEqual(earn_high["approved_earnings_usd"], 30.0)
        self.assertEqual(earn_high["actual_payout_usd"], 0.0)

        # Payout requires explicit user authorization
        with self.assertRaises(PermissionError):
            self.db.record_payout(amount_usd=30.0, authorized_by_user=False)
        payout = self.db.record_payout(amount_usd=30.0, authorized_by_user=True)
        self.assertEqual(payout["status"], "requested")

        # Shared learning insights
        learn = VyroLearningEngine(db=self.db).generate_insights()
        self.assertEqual(learn["total_jobs"], 1)
        self.assertEqual(learn["approval_rate_pct"], 100.0)

    def test_dashboard_vyro_endpoints(self):
        from src.dashboard.app import app

        client = TestClient(app)
        r = client.get("/api/vyro/status")
        self.assertEqual(r.status_code, 200)
        payload = r.json()
        self.assertIn("snapshot", payload)
        self.assertIn("feasibility", payload)


if __name__ == "__main__":
    unittest.main()
