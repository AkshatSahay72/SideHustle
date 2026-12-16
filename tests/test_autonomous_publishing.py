"""13-Scenario Verification Suite for Autonomous Publishing, Resource Scheduling & Mission Controller."""

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.analytics.learning_repo import PersistentLearningRepository
from src.core.mission_controller import DailyMissionController
from src.core.resource_manager import ResourceManager
from src.evaluation.emotional_growth import EmotionalGrowthEngine
from src.upload.publishing_queue import PublishingQueue


class _MockUploader:
    def __init__(self, behavior="published"):
        self.behavior = behavior
        self.upload_calls = 0
        self.verify_calls = 0
        self.daily_increments = 0

    def increment_today_upload_count(self):
        self.daily_increments += 1

    def upload_and_schedule(self, **kwargs):
        self.upload_calls += 1
        if self.behavior == "transient_error":
            raise RuntimeError("503 Service Unavailable")
        if self.behavior == "expired_auth":
            raise RuntimeError("YouTube OAuth token expired or revoked")
        if self.behavior == "duplicate_blocked":
            return {"status": "duplicate_blocked", "message": "Duplicate blocked"}
        return {
            "status": "success",
            "video_id": "yt_test_123",
            "url": "https://youtube.com/shorts/yt_test_123",
            "publish_at": "2026-12-16T21:00:00.000Z",
        }

    def verify_video_status(self, video_id):
        self.verify_calls += 1
        if self.behavior == "processing":
            return {"verified_published": False, "processing": True, "upload_status": "uploaded"}
        if self.behavior == "expired_auth":
            return {"verified_published": False, "processing": False, "transient_error": True, "error": "OAuth expired"}
        return {"verified_published": True, "processing": False, "upload_status": "processed"}


class TestAutonomousPublishingSuite(unittest.TestCase):
    def _make_env(self):
        tmp = Path(tempfile.mkdtemp())
        vid = tmp / "sample_short.mp4"
        vid.write_bytes(b"fake_mp4_bytes_for_hash_and_state_machine")
        q = PublishingQueue(db_path=tmp / "pub.db")
        rm = ResourceManager(state_file=tmp / "state.json")
        rm._tier_paused = {}
        repo = PersistentLearningRepository(db_path=tmp / "pub.db")
        mc = DailyMissionController(queue=q, resource_manager=rm, learning_repo=repo, insight_file=tmp / "insight.json")
        return tmp, vid, q, rm, repo, mc

    def test_01_02_03_resource_tiers_watching_series_heavy_load_and_hysteresis(self):
        _, _, _, rm, _, _ = self._make_env()
        # Scenario 1 & 3: User watching series (idle=0s) but spare resources healthy
        watching_snap = {
            "mode": "balanced", "emergency_stop": False, "disk_free_gb": 10.0, "network_ok": True,
            "idle_seconds": 0.0, "cpu_pct": 32.0,
            "ram": {"total_gb": 24.0, "available_gb": 9.5, "used_pct": 60.0},
            "gpu": {"vram_free_mb": 4200.0, "temp_c": 52.0},
            "power": {"on_ac": True, "battery_pct": 100},
        }
        self.assertTrue(rm.can_run_task_priority("light", snapshot=watching_snap)[0])
        self.assertTrue(rm.can_run_task_priority("medium", snapshot=watching_snap)[0])
        self.assertTrue(rm.can_run_task_priority("heavy", snapshot=watching_snap)[0])

        # Scenario 2: Heavy load pauses heavy tier
        heavy_load = {**watching_snap, "cpu_pct": 88.0, "ram": {"total_gb": 24.0, "available_gb": 4.8, "used_pct": 80.0}}
        self.assertFalse(rm.can_run_task_priority("heavy", snapshot=heavy_load)[0])
        self.assertTrue(rm.can_run_task_priority("light", snapshot=heavy_load)[0])

        # Hysteresis: borderline 6.1 GB RAM stays paused until >= 6.6 GB
        borderline = {**watching_snap, "cpu_pct": 50.0, "ram": {"total_gb": 24.0, "available_gb": 6.1, "used_pct": 74.0}}
        self.assertFalse(rm.can_run_task_priority("heavy", snapshot=borderline)[0])
        recovered = {**watching_snap, "cpu_pct": 50.0, "ram": {"total_gb": 24.0, "available_gb": 7.0, "used_pct": 70.0}}
        self.assertTrue(rm.can_run_task_priority("heavy", snapshot=recovered)[0])

    def test_04_render_to_verified_published(self):
        _, vid, q, _, _, _ = self._make_env()
        job = q.create_job(video_path=str(vid), title="Test Short", initial_state="QUALITY_CHECKED")
        q.transition(job["job_id"], "READY_TO_UPLOAD")
        up = _MockUploader("published")
        res = q.process_job(job["job_id"], uploader=up, delete_after_verify=True)
        self.assertEqual(res["status"], "published")
        self.assertEqual(q.get_verified_published_today(), 1)
        self.assertFalse(vid.exists())  # Cleaned only after verified PUBLISHED

    def test_05_transient_upload_failure_schedules_backoff_retry(self):
        _, vid, q, _, _, _ = self._make_env()
        job = q.create_job(video_path=str(vid), title="Transient Fail", initial_state="READY_TO_UPLOAD")
        res = q.process_job(job["job_id"], uploader=_MockUploader("transient_error"), delete_after_verify=True)
        self.assertEqual(res["status"], "retry_scheduled")
        self.assertEqual(res["job"]["state"], "RETRY_WAIT")
        self.assertEqual(q.get_verified_published_today(), 0)
        self.assertTrue(vid.exists())  # File preserved for retry!

    def test_06_youtube_processing_waits_and_does_not_count_published(self):
        _, vid, q, _, _, _ = self._make_env()
        job = q.create_job(video_path=str(vid), title="Processing Clip", initial_state="READY_TO_UPLOAD")
        res = q.process_job(job["job_id"], uploader=_MockUploader("processing"), delete_after_verify=True)
        self.assertEqual(res["status"], "youtube_processing")
        self.assertEqual(q.get_verified_published_today(), 0)

    def test_07_08_connection_loss_and_restart_recovery_without_duplicate_upload(self):
        _, vid, q, _, _, _ = self._make_env()
        # Scenario 7: Uploaded ID saved, connection dropped before verify -> restart recovers to UPLOADED -> verifies without re-uploading
        job1 = q.create_job(video_path=str(vid), title="Crash After Upload", initial_state="UPLOADING")
        q.transition(job1["job_id"], "UPLOADING", youtube_video_id="yt_already_up")
        recovered = q.recover_interrupted_jobs()
        self.assertEqual(recovered, 1)
        up = _MockUploader("published")
        res = q.process_job(job1["job_id"], uploader=up, delete_after_verify=False)
        self.assertEqual(res["status"], "published")
        self.assertEqual(up.upload_calls, 0)  # Verified existing YouTube ID, zero duplicate upload!
        self.assertEqual(up.verify_calls, 1)

        # Scenario 8: Interrupted before receiving video_id -> recovers to RETRY_WAIT
        vid2 = vid.parent / "sample_short_2.mp4"
        vid2.write_bytes(b"second_distinct_mp4_bytes")
        job2 = q.create_job(video_path=str(vid2), title="Crash Mid Stream", initial_state="UPLOADING")
        self.assertEqual(q.recover_interrupted_jobs(), 1)
        self.assertEqual(q.get_next_actionable_job()["job_id"], job2["job_id"])

    def test_09_duplicate_retry_prevention(self):
        _, vid, q, _, _, _ = self._make_env()
        job = q.create_job(video_path=str(vid), title="Dup Short", initial_state="READY_TO_UPLOAD")
        res = q.process_job(job["job_id"], uploader=_MockUploader("duplicate_blocked"), delete_after_verify=False)
        self.assertEqual(res["status"], "duplicate_blocked")
        self.assertEqual(res["job"]["state"], "FAILED")

    def test_10_11_mission_controller_goal_met_and_neglected_genre(self):
        _, vid, q, rm, repo, mc = self._make_env()
        healthy = {
            "mode": "balanced", "emergency_stop": False, "disk_free_gb": 10.0, "network_ok": True,
            "idle_seconds": 0.0, "cpu_pct": 25.0,
            "ram": {"total_gb": 24.0, "available_gb": 10.0, "used_pct": 58.0},
            "gpu": {"vram_free_mb": 4500.0, "temp_c": 50.0},
            "power": {"on_ac": True, "battery_pct": 100},
        }
        # Scenario 11: Incomplete goal + recent genre recorded -> selects different/neglected genre
        repo.record_published_experiment({
            "video_id": "prev_1", "topic": "Gaming", "content_category": "Entertainment & Gaming",
            "presentation_format": "gaming_commentary",
        })
        cycle = mc.run_cycle(daily_target=1, snapshot=healthy)
        self.assertEqual(cycle["action"], "produce_and_publish")
        self.assertNotEqual(cycle["report"]["next_diverse_plan"]["presentation_format"], "gaming_commentary")

        # Scenario 10: Once 1/1 is verified PUBLISHED, controller enters goal_met_standby
        job = q.create_job(video_path=str(vid), title="Daily Winner", initial_state="READY_TO_UPLOAD")
        q.process_job(job["job_id"], uploader=_MockUploader("published"), delete_after_verify=True)
        cycle2 = mc.run_cycle(daily_target=1, snapshot=healthy)
        self.assertEqual(cycle2["action"], "goal_met_standby")

    def test_12_no_suitable_content_never_auto_publishes_blocked_movie_clip(self):
        gate = EmotionalGrowthEngine.evaluate_movie_and_rights_gate(
            title="Best Movie Compilation", commentary_text="Short"
        )
        self.assertFalse(gate["auto_publish_allowed"])
        self.assertTrue(gate["blocked"])

    def test_13_expired_auth_diagnostic_recorded(self):
        _, vid, q, _, _, _ = self._make_env()
        job = q.create_job(video_path=str(vid), title="Auth Test", initial_state="READY_TO_UPLOAD")
        res = q.process_job(job["job_id"], uploader=_MockUploader("expired_auth"), delete_after_verify=False)
        self.assertEqual(res["status"], "retry_scheduled")
        self.assertIn("expired", res["job"]["last_error"].lower())


if __name__ == "__main__":
    unittest.main()
