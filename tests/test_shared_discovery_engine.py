"""Tests for the Shared Intelligent Clip Discovery Engine & Vyro Strategies A-D."""

import tempfile
import unittest
from pathlib import Path

import numpy as np
from fastapi.testclient import TestClient

from src.discovery.audio_timeline import AudioTimelineAnalyzer
from src.discovery.candidate_engine import SharedClipDiscoveryEngine
from src.discovery.rag_indexer import TranscriptRAGIndexer
from src.discovery.source_store import SharedDiscoveryDB
from src.vyro.db import VyroDatabase
from src.vyro.discovery import VyroCampaignDiscovery
from src.vyro.strategies import VyroCampaignStrategyRouter


class TestSharedDiscoveryEngine(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.tmp_path = Path(self.tmp.name)
        self.store = SharedDiscoveryDB(db_path=self.tmp_path / "shared.db")
        self.rag = TranscriptRAGIndexer(store=self.store)
        self.audio = AudioTimelineAnalyzer(store=self.store)
        self.engine = SharedClipDiscoveryEngine(store=self.store, rag=self.rag, audio=self.audio)

    def tearDown(self):
        self.tmp.cleanup()

    def test_source_rights_and_resumable_transcript_chunks(self):
        with self.assertRaises(PermissionError):
            self.store.register_source(
                source_url_or_path="https://youtube.com/watch?v=1",
                source_owner="creator",
                permission_basis="",
            )

        src = self.store.register_source(
            source_url_or_path="https://youtube.com/watch?v=full_pod_1",
            source_owner="PodHost",
            permission_basis="vyro_campaign:camp_a",
            workspace_scope="shared",
            allowed_platforms=["youtube_shorts"],
        )
        sid = src["source_id"]

        self.store.save_transcript_chunk_segments(
            sid,
            chunk_index=0,
            segments=[
                {"start": 0.0, "end": 12.0, "speaker": "Host", "text": "Welcome back everyone, today we have a crazy story."},
                {"start": 12.5, "end": 28.0, "speaker": "Guest", "text": "Nobody believed what happened when our server crashed right before launch!"},
                {"start": 28.5, "end": 44.0, "speaker": "Guest", "text": "Wait, turns out the backup saved the entire company in five seconds."},
            ],
            language="en",
        )
        fin = self.store.finalize_transcript(sid)
        self.assertEqual(fin["segment_count"], 3)
        self.assertEqual(fin["primary_language"], "en")

        chunks = self.rag.build_chunks(sid, target_window_sec=30.0, overlap_sec=10.0)
        self.assertGreaterEqual(len(chunks), 1)
        hits = self.rag.semantic_search(sid, "surprising revelation server crashed backup saved company", top_k=3)
        self.assertGreaterEqual(len(hits), 1)
        self.assertGreater(hits[0]["completeness_score"], 0.5)

    def test_audio_timeline_and_13_dimension_candidate_scoring(self):
        src = self.store.register_source(
            source_url_or_path="local_pod.mp4",
            source_owner="Creator",
            permission_basis="original_owned",
        )
        sid = src["source_id"]
        self.store.save_transcript_chunk_segments(
            sid,
            0,
            [
                {"start": 0.0, "end": 15.0, "text": "Wait, you will not believe this funny joke about our startup."},
                {"start": 15.5, "end": 32.0, "text": "We accidentally shipped to a million users and everyone laughed!"},
            ],
        )
        self.store.finalize_transcript(sid)
        self.rag.build_chunks(sid, target_window_sec=25.0, overlap_sec=5.0)

        # Synthesize 34s of 8kHz audio with a quiet-to-strong burst
        sr = 8000
        t = np.linspace(0, 34, sr * 34, endpoint=False)
        samples = 0.04 * np.sin(2 * np.pi * 220 * t).astype(np.float32)
        samples[sr * 15 : sr * 20] *= 4.0
        frames = self.audio.analyze_samples(sid, samples)
        self.assertGreater(len(frames), 10)
        a_sum = self.audio.summarize_window(sid, 0.0, 32.0)
        self.assertIn("audio_clarity_score", a_sum)

        cands = self.engine.discover_candidates(sid, brief_text="funny startup story", max_candidates=3)
        self.assertGreaterEqual(len(cands), 1)
        self.assertEqual(len(cands[0]["scoring_breakdown"]), 13)
        self.assertGreater(cands[0]["score_total"], 0.0)

        # Both YouTube and Vyro can record separate decisions on the same candidate
        self.store.record_workspace_decision(cands[0]["candidate_id"], "youtube_sidehustle", "selected")
        self.store.record_workspace_decision(cands[0]["candidate_id"], "vyro_campaigns", "rejected", campaign_id="c1")
        summary = self.store.get_engine_summary()
        self.assertEqual(summary["decisions_by_workspace"]["youtube_sidehustle"], 1)
        self.assertEqual(summary["decisions_by_workspace"]["vyro_campaigns"], 1)

    def test_vyro_idle_monitoring_and_strategies_abcd(self):
        vdb = VyroDatabase(db_path=self.tmp_path / "vyro.db")
        disc = VyroCampaignDiscovery(db=vdb, state_file=self.tmp_path / "vyro_mon.json")
        res_empty = disc.run_discovery_cycle()
        self.assertEqual(res_empty["monitor_state"]["availability_state"], "no_campaigns_available")

        router = VyroCampaignStrategyRouter(db=vdb, discovery_engine=self.engine)
        self.assertEqual(router.select_strategy({"campaign_type": "collab"})["strategy"], "strategy_d_collab")
        self.assertEqual(
            router.select_strategy({"campaign_type": "standard", "content_requirements": {"requires_original_content": True}})["strategy"],
            "strategy_c_original_ugc",
        )
        self.assertEqual(
            router.select_strategy({"campaign_type": "standard", "content_requirements": {"preselected_clips": ["clip1.mp4"], "editing_allowed": False}})["strategy"],
            "strategy_b_preselected_clips",
        )
        self.assertEqual(
            router.select_strategy({"campaign_type": "standard", "source_urls": ["https://youtube.com/watch?v=long1"]})["strategy"],
            "strategy_a_long_form",
        )

    def test_dashboard_discovery_endpoint(self):
        from src.dashboard.app import app

        client = TestClient(app)
        r = client.get("/api/discovery/status")
        self.assertEqual(r.status_code, 200)
        self.assertIn("summary", r.json())


if __name__ == "__main__":
    unittest.main()
