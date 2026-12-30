import subprocess
import tempfile
import unittest
from pathlib import Path

from src.media_foundation.style_engine import AdaptiveStyleEngine
from src.media_foundation.video_qa import VideoQAAgent


class TestVideoQAAndStyleEngine(unittest.TestCase):
    def test_style_profile_selection_and_broll_gate(self):
        se = AdaptiveStyleEngine()
        self.assertEqual(se.select_profile(query="breaking tech news", is_news=True)["profile_id"], "news_explainer")
        self.assertEqual(se.select_profile(query="emotional movie story", emotion_tone="emotional")["profile_id"], "story_cinema")
        self.assertEqual(se.select_profile(query="lex fridman podcast", podcast_mode=True)["profile_id"], "podcast_clean")
        self.assertEqual(se.select_profile(query="funny gaming clutch")["profile_id"], "creator_energetic")

        self.assertTrue(se.check_broll_asset_eligibility({"license_status": "licensed"})["eligible"])
        self.assertTrue(se.check_broll_asset_eligibility({"license_status": "owned"})["eligible"])
        self.assertFalse(se.check_broll_asset_eligibility({"license_status": "unknown"})["eligible"])
        self.assertFalse(se.check_broll_asset_eligibility({"license_status": "public_youtube"})["eligible"])

    def test_qa_missing_file_rejects(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            qa = VideoQAAgent(db_path=Path(td) / "qa.db")
            res = qa.inspect_rendered_video(str(Path(td) / "does_not_exist.mp4"))
            self.assertEqual(res["verdict"], "REJECT")
            self.assertTrue(any(i["category"] == "technical" for i in res["issues"]))

    def test_qa_valid_vertical_video_passes_and_horizontal_repairs(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            p = Path(td)
            qa = VideoQAAgent(db_path=p / "qa.db")
            v_ok = p / "valid_9x16.mp4"
            subprocess.run(
                [
                    "ffmpeg", "-y",
                    "-f", "lavfi", "-i", "color=c=blue:s=360x640:d=6:r=24",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
                    "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest",
                    str(v_ok),
                ],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30, check=True,
            )
            ass_ok = p / "ok.ass"
            ass_ok.write_text(
                "[Events]\nDialogue: 0,0:00:00.50,0:00:02.50,Default,,0,0,0,,Hello world\n",
                encoding="utf-8",
            )
            res_ok = qa.inspect_rendered_video(str(v_ok), ass_subtitle_path=str(ass_ok), style_profile="creator_energetic")
            self.assertEqual(res_ok["verdict"], "PASS")
            self.assertEqual(res_ok["metrics"]["resolution"], "360x640")

            # Horizontal video expecting 9:16 should return REPAIR
            v_horiz = p / "horiz.mp4"
            subprocess.run(
                [
                    "ffmpeg", "-y",
                    "-f", "lavfi", "-i", "color=c=blue:s=640x360:d=6:r=24",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
                    "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest",
                    str(v_horiz),
                ],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30, check=True,
            )
            res_h = qa.inspect_rendered_video(str(v_horiz), expect_captions=False)
            self.assertEqual(res_h["verdict"], "REPAIR")

    def test_ass_caption_qa_catches_oob_and_empty(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            p = Path(td)
            empty_ass = p / "empty.ass"
            empty_ass.write_text("[Events]\n", encoding="utf-8")
            iss_empty = VideoQAAgent.check_ass_captions(str(empty_ass), 10.0)
            self.assertTrue(any("zero Dialogue" in i["evidence"] for i in iss_empty))

            oob_ass = p / "oob.ass"
            oob_ass.write_text(
                "[Events]\nDialogue: 0,0:00:45.00,0:00:48.00,Default,,0,0,0,,Too late\n",
                encoding="utf-8",
            )
            iss_oob = VideoQAAgent.check_ass_captions(str(oob_ass), 10.0)
            self.assertTrue(any("past video end" in i["evidence"] for i in iss_oob))


if __name__ == "__main__":
    unittest.main()
