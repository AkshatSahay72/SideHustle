import tempfile
import unittest
from pathlib import Path

from src.intelligence.longform_research import LongFormResearchAgent


class TestLongFormResearchAgent(unittest.TestCase):
    def test_dossier_corroboration_adaptive_duration_and_traceability(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            p = Path(td)
            agent = LongFormResearchAgent(
                db_path=p / "growth.db",
                urgent_news_file=p / "urgent.json",
            )
            extra = [
                {
                    "source_name": "bbc_world",
                    "source_tier": "established_news",
                    "title": "Global AI Regulation Summit Opens",
                    "url": "https://bbc.co.uk/news/ai-summit",
                    "summary": "Countries meet to agree on AI safety standards.",
                    "published_at": "2026-12-30T10:00:00Z",
                },
                {
                    "source_name": "nyt_world",
                    "source_tier": "established_news",
                    "title": "World Leaders Debate AI Rules",
                    "url": "https://nytimes.com/ai-rules",
                    "summary": "Safety testing requirements proposed for frontier models.",
                    "published_at": "2026-12-30T12:00:00Z",
                },
                {
                    "source_name": "arxiv_research",
                    "source_tier": "academic_research",
                    "title": "Evaluation Benchmarks for AI Systems",
                    "url": "https://arxiv.org/abs/0000.0000",
                    "summary": "Empirical review of model safety evaluation methods.",
                    "published_at": "2026-12-29T00:00:00Z",
                },
            ]
            d = agent.build_research_dossier(
                topic="Global AI Regulation",
                opportunity_id="opp_test_1",
                fetch_external=False,
                extra_sources=extra,
                persist=True,
            )
            self.assertEqual(d["completion_status"], "research_ready")
            self.assertGreaterEqual(len(d["sources"]), 3)
            self.assertTrue(all(c["verification_status"] == "corroborated" for c in d["claims"]))
            self.assertGreater(d["adaptive_duration_min"], 6.0)
            self.assertEqual(len(d["angles"]), 3)
            self.assertTrue(all(s["asset_policy"] == "authorized_or_original_graphics_only" for s in d["visual_plan"]))
            self.assertEqual(d["packaging"]["clickbait_check"], "grounded_in_dossier")

            listed = agent.list_dossiers(limit=5)
            self.assertEqual(len(listed), 1)
            self.assertEqual(listed[0]["dossier_id"], d["dossier_id"])

    def test_single_or_missing_sources_flagged_needs_more_sources(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            p = Path(td)
            agent = LongFormResearchAgent(db_path=p / "growth.db", urgent_news_file=p / "urgent.json")
            d = agent.build_research_dossier(topic="Obscure Unverified Topic XYZ", fetch_external=False, persist=False)
            self.assertEqual(d["completion_status"], "needs_more_sources")
            self.assertTrue(any("MUST NOT enter production" in r for r in d["factual_risks"]))


if __name__ == "__main__":
    unittest.main()
