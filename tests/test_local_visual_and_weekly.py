"""Functional tests & FFmpeg benchmark for Local Visual Analyzer, Audiovisual Fusion & Weekly Long-Form."""

import subprocess
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from src.intelligence.weekly_longform import WeeklyLongFormScheduler
from src.media_foundation.audiovisual_fusion import AudiovisualFusionEngine
from src.media_foundation.local_visual_analyzer import LocalVisualAnalyzer


class TestLocalVisualAndWeekly(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.tmp_path = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _make_test_video(self, out_path: Path):
        # Generate a 10s 320x240 synthetic video with a scene switch (blue -> red)
        subprocess.run(
            [
                "ffmpeg", "-y",
                "-f", "lavfi", "-i", "color=c=blue:s=320x240:d=5",
                "-f", "lavfi", "-i", "color=c=red:s=320x240:d=5",
                "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[outv]",
                "-map", "[outv]", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                str(out_path),
            ],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
        )

    def test_4_stage_local_visual_analysis_and_caching(self):
        vid = self.tmp_path / "sample.mp4"
        self._make_test_video(vid)

        lv = LocalVisualAnalyzer(db_path=self.tmp_path / "lv.db")
        res = lv.analyze_video(
            source_id="src_bench_1",
            media_path=str(vid),
            audio_event_timestamps=[2.0, 5.2],
            scan_interval_sec=4.0,
        )
        self.assertFalse(res["cached"])
        self.assertFalse(res["cloud_vision_used"])  # Zero cloud vision!
        self.assertGreater(res["duration_sec"], 9.0)
        self.assertEqual(res["aspect_ratio"], "16:9")
        self.assertGreaterEqual(res["frames_extracted"], 2)

        # Cached second call skips re-processing
        res2 = lv.analyze_video(source_id="src_bench_1", media_path=str(vid))
        self.assertTrue(res2["cached"])

        # Stage 4 sequence context inspection
        seq = lv.inspect_sequence_context(str(vid), start_sec=4.0, end_sec=6.0)
        self.assertTrue(seq["continuity_preserved"])

    def test_audiovisual_fusion_classification(self):
        fus = AudiovisualFusionEngine()
        boosted = fus.fuse_candidate(
            start_sec=0.0,
            end_sec=10.0,
            audio_summary={"events": ["raised_emphasis"], "voice_activity_ratio": 0.8},
            visual_scan={"scenes": [5.0], "black_frames": [], "keyframes": [{"timestamp_sec": 2.0}, {"timestamp_sec": 5.2}]},
        )
        self.assertEqual(boosted["signal_type"], "audiovisual_boosted")
        self.assertGreater(boosted["score_adjustment"], 0)

        risky = fus.fuse_candidate(
            start_sec=0.0,
            end_sec=10.0,
            audio_summary={"events": ["laughter_or_burst"], "voice_activity_ratio": 0.8},
            visual_scan={"scenes": [], "black_frames": [{"start": 2.0, "end": 4.0}], "keyframes": []},
        )
        self.assertEqual(risky["signal_type"], "weak_payoff_risk")
        self.assertLess(risky["score_adjustment"], 0)

        bench = fus.benchmark_audio_vs_audiovisual([boosted, risky])
        self.assertEqual(bench["false_positives_flagged"], 1)

    def test_weekly_longform_scheduler_and_endpoints(self):
        ws = WeeklyLongFormScheduler(db_path=self.tmp_path / "growth_wf.db")
        # No opportunities -> cleanly reschedules rather than publishing weak content
        p_empty = ws.plan_current_week(min_score=55.0)
        self.assertEqual(p_empty["status"], "rescheduled")

        # Seed a qualified opportunity and plan
        with ws._connect() as conn:
            conn.execute(
                "INSERT INTO longform_opportunities (opportunity_id, topic, longform_score, status, created_at) VALUES ('lf_1', 'AI Agents Deep Dive', 74.0, 'candidate', '2026-12-30T00:00:00+00:00')"
            )
        p_ok = ws.plan_current_week(min_score=55.0)
        self.assertEqual(p_ok["status"], "in_progress")
        self.assertEqual(p_ok["current_step"], "topic_selected")

        adv = ws.advance_step(p_ok["week_key"], "published", video_id="yt_lf_1")
        self.assertEqual(adv["status"], "published")

        from src.dashboard.app import app

        client = TestClient(app)
        self.assertEqual(client.get("/api/visual/status").status_code, 200)
        self.assertEqual(client.get("/api/longform/weekly").status_code, 200)


if __name__ == "__main__":
    unittest.main()
