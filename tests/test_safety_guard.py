"""Unit tests for centralized failure tracking and problematic content auto-removal."""

import tempfile
import unittest
from pathlib import Path

from src.utils.safety_guard import (
    is_problematic_content,
    list_failures,
    list_removed_content,
    record_pipeline_failure,
    remove_problematic_content,
)


class TestSafetyGuard(unittest.TestCase):
    def test_is_problematic_content_detects_policy_issues(self):
        self.assertIsNotNone(is_problematic_content("Click for free crypto giveaway right now"))
        self.assertIsNotNone(is_problematic_content("NSFW explicit content warning"))
        self.assertIsNone(is_problematic_content("Amazing podcast clip about building AI startups"))

    def test_record_failure_persists_and_lists_newest_first(self):
        with tempfile.TemporaryDirectory() as td:
            lf = Path(td) / "failures.json"
            record_pipeline_failure(stage="upload", target="clip_1", reason="timeout", log_file=lf)
            record_pipeline_failure(stage="video_qa", target="clip_2", reason="black_frames", log_file=lf)
            items = list_failures(limit=10, log_file=lf)
            self.assertEqual(len(items), 2)
            self.assertEqual(items[0]["target"], "clip_2")
            self.assertEqual(items[1]["target"], "clip_1")

    def test_remove_problematic_content_deletes_file_and_logs(self):
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "bad_clip.mp4"
            bad.write_bytes(b"fake_bad_video")
            log_f = Path(td) / "removed.json"
            res = remove_problematic_content(
                file_path=str(bad),
                title="Bad Clip",
                stage="policy_guard",
                reason="policy_match:nsfw",
                log_file=log_f,
            )
            self.assertTrue(res["file_deleted"])
            self.assertFalse(bad.exists())
            items = list_removed_content(limit=5, log_file=log_f)
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["stage"], "policy_guard")


if __name__ == "__main__":
    unittest.main()
