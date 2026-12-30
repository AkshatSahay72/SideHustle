"""Functional tests for the Autonomous Media Production Foundation."""

import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np
from fastapi.testclient import TestClient

from src.media_foundation import (
    AdaptiveProductionPlanner,
    AdaptiveVoiceIntelligence,
    AutonomousEditingEngine,
    CapabilitiesRegistry,
    MediaUnderstandingLayer,
)


class TestMediaFoundation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.tmp_path = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_capabilities_registry_and_production_planner(self):
        reg = CapabilitiesRegistry()
        caps = reg.list_capabilities()
        self.assertGreaterEqual(len(caps), 10)
        self.assertIsNotNone(reg.get("editing_intelligence"))

        planner = AdaptiveProductionPlanner(registry=reg)
        plan = planner.build_plan(
            content_objective="Tech AI breakdown",
            content_format="long_form",
            needs_voiceover=True,
            requires_rights_approval=True,
        )
        self.assertEqual(plan["content_format"], "long_form")
        self.assertTrue(plan["source_media_preserved"])
        self.assertEqual(plan["execution_policy"], "sequential_heavy_only")
        self.assertTrue(plan["steps"][-1]["requires_approval"])
        self.assertIsNone(plan["steps"][0]["depends_on"])
        self.assertEqual(plan["steps"][1]["depends_on"], plan["steps"][0]["step_id"])

    def test_media_understanding_caching_and_semantic_structure(self):
        mu = MediaUnderstandingLayer(db_path=self.tmp_path / "shared_mu.db")
        segs = [
            {"start": 0.0, "end": 10.0, "text": "Here is why most startups fail early."},
            {"start": 10.5, "end": 22.0, "text": "They spend months building without talking to users."},
            {"start": 22.5, "end": 35.0, "text": "Once we shipped fast, retention doubled overnight."},
        ]
        r1 = mu.understand_media(source_id="s1", transcript_segments=segs, content_hash="abc123")
        self.assertFalse(r1["cached"])
        self.assertTrue(r1["semantic"]["narrative_complete"])
        r2 = mu.understand_media(source_id="s1", transcript_segments=segs, content_hash="abc123")
        self.assertTrue(r2["cached"])

    def test_autonomous_editing_intelligence_and_quality_revision(self):
        eng = AutonomousEditingEngine()
        audio_frames = [
            {"start_sec": 0.0, "end_sec": 1.5, "voice_activity": False},  # opening dead air
            {"start_sec": 1.5, "end_sec": 12.0, "voice_activity": True},
            {"start_sec": 12.0, "end_sec": 13.0, "voice_activity": False},  # meaningful pause
            {"start_sec": 13.0, "end_sec": 30.0, "voice_activity": True},
        ]
        res = eng.build_and_verify_with_revision(
            source_id="s1",
            start_sec=0.0,
            end_sec=30.0,
            content_format="shorts",
            audio_frames=audio_frames,
            understanding={"semantic": {"narrative_complete": True}},
        )
        self.assertTrue(res["edl"]["source_media_preserved"])
        self.assertGreater(res["edl"]["trimmed_opening_silence_sec"], 0.0)
        self.assertTrue(any(s["reason"] == "meaningful_pause" for s in res["edl"]["segments"]))
        self.assertTrue(res["quality"]["passed"])

    def test_adaptive_voice_intelligence_and_wav_qa(self):
        vi = AdaptiveVoiceIntelligence()
        p_hi = vi.select_voice_profile(script_text="Bhai kya scene hai dekho yeh kaise hua", content_objective="gaming chaos")
        self.assertEqual(p_hi["language"], "hinglish")
        self.assertEqual(p_hi["emotion"], "energetic")
        self.assertTrue(p_hi["preserve_production_default"])

        # Create clean synthetic 2s WAV
        wav_p = self.tmp_path / "clean.wav"
        sr = 16000
        t = np.linspace(0, 2.0, sr * 2, endpoint=False)
        sig = (0.2 * np.sin(2 * np.pi * 220 * t) * 32767).astype(np.int16)
        with wave.open(str(wav_p), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(sig.tobytes())
        qa = vi.evaluate_wav_quality(str(wav_p))
        self.assertTrue(qa["ok"])
        self.assertEqual(qa["clipped_pct"], 0.0)

    def test_foundation_api_endpoints(self):
        from src.dashboard.app import app

        client = TestClient(app)
        self.assertEqual(client.get("/api/foundation/status").status_code, 200)
        pr = client.post("/api/foundation/plan", json={"content_objective": "AI explainer", "content_format": "shorts"})
        self.assertEqual(pr.status_code, 200)
        self.assertIn("steps", pr.json())


if __name__ == "__main__":
    unittest.main()
