"""Tests for the Shared YouTube Channel + Vyro Integration Boundary."""

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from src.analytics.growth_db import GrowthDatabase
from src.core.publishing_coordinator import UnifiedPublishingCoordinator
from src.upload.publishing_queue import PublishingQueue


class TestSharedChannelBoundary(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.tmp_path = Path(self.tmp.name)
        self.db_path = self.tmp_path / "growth_shared.db"
        self.queue = PublishingQueue(db_path=self.db_path)
        self.gdb = GrowthDatabase(db_path=self.db_path)
        self.coord = UnifiedPublishingCoordinator(
            queue=self.queue,
            growth_db=self.gdb,
            max_uploads_per_day=3,
            max_uploads_per_week=15,
            max_vyro_uploads_per_day=1,
            min_spacing_minutes=90,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_content_origin_attribution_and_calendar_limits(self):
        v1 = self.tmp_path / "reg1.mp4"
        v1.write_bytes(b"regular1")
        j1 = self.queue.create_job(
            video_path=str(v1),
            title="Regular Short 1",
            content_origin="REGULAR",
            initial_state="READY_TO_UPLOAD",
        )
        self.assertEqual(j1["content_origin"], "REGULAR")
        # Simulate published 2 hours ago (outside 90m spacing)
        two_hrs_ago = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        self.queue.transition(j1["job_id"], "PUBLISHED", youtube_video_id="yt_reg_1", verified_at=two_hrs_ago)

        # Vyro candidate allowed when spacing & daily share permit
        d1 = self.coord.evaluate_upload_candidate(content_origin="VYRO_CAMPAIGN", campaign_id="camp_1")
        self.assertTrue(d1["allowed"])
        self.assertEqual(d1["decision"], "approve")

        # Stronger regular queued for last remaining slot -> Vyro deferred to avoid displacement
        v2 = self.tmp_path / "reg2.mp4"
        v2.write_bytes(b"regular2")
        j2 = self.queue.create_job(video_path=str(v2), title="Regular Short 2", content_origin="REGULAR")
        self.queue.transition(j2["job_id"], "PUBLISHED", youtube_video_id="yt_reg_2", verified_at=two_hrs_ago)

        urgent_dl = (datetime.now(timezone.utc) + timedelta(hours=8)).isoformat()
        d2 = self.coord.evaluate_upload_candidate(
            content_origin="VYRO_CAMPAIGN",
            campaign_id="camp_urgent",
            deadline_at=urgent_dl,
            has_stronger_regular_queued=True,
        )
        self.assertFalse(d2["allowed"])
        self.assertEqual(d2["decision"], "defer")
        self.assertTrue(len(d2["conflicts"]) > 0)

    def test_channel_protection_throttles_underperforming_vyro(self):
        now = datetime.now(timezone.utc).isoformat()
        with self.gdb._connect() as conn:
            for i in range(5):
                conn.execute(
                    "INSERT INTO analytics_snapshots (video_id, snapshot_ts, views, avg_pct_viewed, likes, comments, shares, subscribers_gained, content_origin) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (f"reg_{i}", now, 10000, 92.0, 400, 30, 20, 40, "REGULAR"),
                )
                conn.execute(
                    "INSERT INTO analytics_snapshots (video_id, snapshot_ts, views, avg_pct_viewed, likes, comments, shares, subscribers_gained, content_origin, campaign_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (f"vyro_{i}", now, 10000, 40.0, 50, 2, 1, 2, "VYRO_CAMPAIGN", "camp_x"),
                )

        impact = self.coord.assess_vyro_channel_impact()
        self.assertTrue(impact["throttle_vyro"])
        self.assertEqual(impact["status"], "negative_impact_detected")

        res = self.coord.evaluate_upload_candidate(content_origin="VYRO_CAMPAIGN", campaign_id="camp_x")
        self.assertFalse(res["allowed"])
        self.assertEqual(res["decision"], "throttle")

    def test_vyro_preserves_local_file_and_coordinator_endpoint(self):
        vyro_vid = self.tmp_path / "vyro_clip.mp4"
        vyro_vid.write_bytes(b"vyro_data")
        j = self.queue.create_job(
            video_path=str(vyro_vid),
            title="Vyro Clip",
            content_origin="VYRO_CAMPAIGN",
            campaign_id="camp_keep",
            initial_state="READY_TO_UPLOAD",
        )
        self.assertEqual(j["content_origin"], "VYRO_CAMPAIGN")
        self.assertTrue(vyro_vid.exists())

        from src.dashboard.app import app

        client = TestClient(app)
        r = client.get("/api/publishing/coordinator")
        self.assertEqual(r.status_code, 200)
        self.assertIn("limits", r.json())
        self.assertIn("calendar", r.json())


if __name__ == "__main__":
    unittest.main()
