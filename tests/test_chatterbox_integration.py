"""Validation tests for Chatterbox Adaptive Male Narration Service (Milestones 4-8)."""

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.voice.chatterbox_service import ChatterboxAdaptiveNarrator, MissingMaleReferenceError


class TestChatterboxIntegration(unittest.TestCase):
    def test_language_detection_preserves_text(self):
        en = ChatterboxAdaptiveNarrator.detect_script_language("This AI model changed everything in 2026.")
        hi = ChatterboxAdaptiveNarrator.detect_script_language("यह नया मॉडल वाकई कमाल का है और बहुत तेज़ चलता है।")
        hg = ChatterboxAdaptiveNarrator.detect_script_language("Bhai yeh AI model dekho, matlab literally next level hai!")

        self.assertEqual(en["detected"], "en")
        self.assertEqual(en["chatterbox_lang"], "en")
        self.assertEqual(hi["detected"], "hi")
        self.assertEqual(hi["chatterbox_lang"], "hi")
        self.assertEqual(hg["detected"], "hinglish")
        self.assertEqual(hg["chatterbox_lang"], "hi")

    def test_missing_male_reference_fails_closed(self):
        tmp_path = Path(tempfile.mkdtemp())
        narrator = ChatterboxAdaptiveNarrator(
            english_ref=tmp_path / "missing_en.wav",
            hindi_ref=tmp_path / "missing_hi.wav",
        )
        with self.assertRaises(MissingMaleReferenceError):
            narrator.resolve_male_reference("en")
        with self.assertRaises(MissingMaleReferenceError):
            narrator.resolve_male_reference("hi")
        with self.assertRaises(MissingMaleReferenceError):
            narrator.resolve_male_reference("hinglish")

    def test_adaptive_narration_profiles(self):
        tech = ChatterboxAdaptiveNarrator.analyze_narration_profile("New GPU architecture benchmark", topic="Technology AI")
        biz = ChatterboxAdaptiveNarrator.analyze_narration_profile("Startup revenue doubled", topic="Business Finance")
        gaming = ChatterboxAdaptiveNarrator.analyze_narration_profile("Crazy GTA stream comeback", topic="Gaming")
        suspense = ChatterboxAdaptiveNarrator.analyze_narration_profile("The dark secret nobody noticed", topic="Mystery")

        self.assertEqual(tech["profile"], "technology_ai")
        self.assertEqual(biz["profile"], "business_money")
        self.assertEqual(gaming["profile"], "gaming_internet")
        self.assertEqual(suspense["profile"], "mystery_suspense")
        self.assertGreater(gaming["exaggeration"], suspense["exaggeration"])
        self.assertGreater(suspense["chunk_pause_sec"], gaming["chunk_pause_sec"])


if __name__ == "__main__":
    unittest.main()
