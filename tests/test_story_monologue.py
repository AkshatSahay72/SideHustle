"""Unit tests for StoryMonologueEngine and LocalVisualAnalyzer.verify_video_matches_query."""

import tempfile
import unittest
from pathlib import Path

from src.intelligence.story_monologue import (
    StoryMonologueEngine,
    _clean_text,
    _is_safe_story_text,
)
from src.media_foundation.local_visual_analyzer import LocalVisualAnalyzer


class TestStoryMonologue(unittest.TestCase):
    def test_clean_text_strips_html_entities(self):
        self.assertEqual(_clean_text("Hello&nbsp;<b>world</b>\xa0test"), "Hello world test")

    def test_safety_filter_blocks_nsfw_and_allows_clean(self):
        self.assertFalse(_is_safe_story_text("Explicit NSFW graphic violence story"))
        self.assertTrue(_is_safe_story_text("I found a folded sticky note taped under my kitchen drawer on moving day."))

    def test_fallback_stories_have_5_chapters_and_hooks(self):
        for style in ("spicy_story", "motivation"):
            st = StoryMonologueEngine._fallback_story(style=style)
            self.assertEqual(len(st.chapters), 5)
            self.assertGreater(st.word_count, 400)
            self.assertIn("PART 1", st.part1_hook)
            self.assertIn("PART 2", st.part2_hook)

    def test_write_ass_captions_for_longform_and_shorts(self):
        words = [
            {"word": "Wait", "start": 0.0, "end": 0.4},
            {"word": "until", "start": 0.4, "end": 0.8},
            {"word": "you", "start": 0.8, "end": 1.0},
            {"word": "hear", "start": 1.0, "end": 1.4},
            {"word": "this", "start": 1.4, "end": 1.8},
        ]
        with tempfile.TemporaryDirectory() as td:
            out_lf = Path(td) / "lf.ass"
            StoryMonologueEngine._write_ass_captions(
                out_lf, words, play_res_x=1280, play_res_y=720, top_banner="Test Story"
            )
            txt = out_lf.read_text(encoding="utf-8")
            self.assertIn("PlayResX: 1280", txt)
            self.assertIn("TEST STORY", txt)
            self.assertIn("WAIT", txt)

            out_sh = Path(td) / "sh.ass"
            StoryMonologueEngine._write_ass_captions(
                out_sh, words, play_res_x=1080, play_res_y=1920, top_banner="PART 1 • TEST",
                window_start=0.4, window_end=1.8,
            )
            txt_sh = out_sh.read_text(encoding="utf-8")
            self.assertIn("PlayResX: 1080", txt_sh)
            self.assertIn("PART 1", txt_sh)
            self.assertNotIn("WAIT", txt_sh)
            self.assertIn("UNTIL", txt_sh)

    def test_verify_video_matches_query_missing_file(self):
        lva = LocalVisualAnalyzer()
        res = lva.verify_video_matches_query("nonexistent_video_xyz.mp4", expected_kind="gameplay")
        self.assertFalse(res["verified"])
        self.assertEqual(res["vlm_status"], "file_missing")


if __name__ == "__main__":
    unittest.main()
