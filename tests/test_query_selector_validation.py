import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.intelligence.query_selector import AdaptiveQuerySelector


class TestQuerySelectorValidation(unittest.TestCase):
    def _make_selector(self, tmpdir: Path, **kwargs) -> AdaptiveQuerySelector:
        return AdaptiveQuerySelector(
            growth_db_path=tmpdir / "growth.db",
            learning_db_path=tmpdir / "learning.db",
            dev_db_path=tmpdir / "dev.db",
            memory_db_path=tmpdir / "mem.db",
            urgent_news_file=tmpdir / "urgent_news.json",
            history_file=tmpdir / "history.json",
            **kwargs,
        )

    def test_attribution_windows_and_format_separation(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            p = Path(td)
            qs = self._make_selector(p, min_samples=2)
            now = datetime.now(timezone.utc)
            pub_28d = (now - timedelta(days=30)).isoformat()
            pub_24h = (now - timedelta(hours=30)).isoformat()

            conn = qs.growth_db._connect()
            try:
                conn.execute(
                    "INSERT INTO uploaded_clips (source_video_id, normalized_title, file_hash, youtube_video_id, uploaded_at) VALUES (?, ?, ?, ?, ?)",
                    ("src1", "t1", "h1", "vid_short_1", pub_28d),
                )
                conn.execute(
                    "INSERT INTO uploaded_clips (source_video_id, normalized_title, file_hash, youtube_video_id, uploaded_at) VALUES (?, ?, ?, ?, ?)",
                    ("src2", "t2", "h2", "vid_long_1", pub_24h),
                )
                conn.execute(
                    "INSERT INTO uploaded_clips (source_video_id, normalized_title, file_hash, youtube_video_id, uploaded_at) VALUES (?, ?, ?, ?, ?)",
                    ("src3", "t3", "h3", "vid_unattributed", pub_24h),
                )
                conn.execute(
                    "INSERT INTO analytics_snapshots (video_id, snapshot_ts, views, likes, comments, shares, subscribers_gained, avg_pct_viewed) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    ("vid_short_1", now.isoformat(), 1000, 50, 10, 5, 4, 82.5),
                )
                conn.execute(
                    "INSERT INTO analytics_snapshots (video_id, snapshot_ts, views, likes, comments, shares, subscribers_gained, avg_pct_viewed) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    ("vid_long_1", now.isoformat(), 200, 12, 2, 1, 1, 45.0),
                )
                conn.commit()
            finally:
                conn.close()

            qs.record_attribution(
                selection_meta={"original_query": "q1", "adjusted_query": "q1", "selection_score": 68.0, "bucket": "proven", "evidence_tier": "repeated"},
                video_id="vid_short_1",
                content_pillar="Tech & AI",
                presentation_format="short_commentary",
                outcome_status="published",
                published_at=pub_28d,
            )
            qs.record_attribution(
                selection_meta={"original_query": "q2", "adjusted_query": "q2", "selection_score": 56.0, "bucket": "experimental", "evidence_tier": "untested"},
                video_id="vid_long_1",
                content_pillar="History",
                presentation_format="long_form_explainer",
                outcome_status="published",
                published_at=pub_24h,
            )
            # Interrupted/failed run without video_id must NOT inflate published count
            qs.record_attribution(
                selection_meta={"original_query": "q3", "adjusted_query": "q3", "selection_score": 52.0, "bucket": "experimental", "evidence_tier": "untested"},
                video_id="",
                content_pillar="Science",
                presentation_format="short_commentary",
                outcome_status="upload_failed",
            )

            full = qs.generate_attribution_report()
            self.assertEqual(full["attribution"]["total_uploads"], 3)
            self.assertEqual(full["attribution"]["attributed_uploads"], 2)
            self.assertEqual(full["attribution"]["missing_attribution"], 1)
            self.assertEqual(full["observation_windows"]["28d"], 1)
            self.assertEqual(full["observation_windows"]["24h"], 1)
            self.assertEqual(full["observation_windows"]["incomplete"], 1)
            self.assertEqual(full["buckets"]["proven"]["subs_per_1k_views"], 4.0)
            self.assertEqual(full["buckets"]["experimental"]["published_with_video_id"], 1)

            shorts_only = qs.generate_attribution_report(format_filter="shorts")
            self.assertIn("proven", shorts_only["buckets"])
            self.assertEqual(shorts_only["buckets"]["experimental"]["published_with_video_id"], 0)

            long_only = qs.generate_attribution_report(format_filter="long_form")
            self.assertNotIn("proven", long_only["buckets"])
            self.assertEqual(long_only["buckets"]["experimental"]["views"], 200)

    def test_missing_analytics_returns_null_rates_not_fake_zeros(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            p = Path(td)
            qs = self._make_selector(p)
            qs.record_attribution(
                selection_meta={"original_query": "no stats yet", "adjusted_query": "no stats yet", "bucket": "experimental", "evidence_tier": "untested"},
                video_id="vid_no_snap",
                outcome_status="published",
            )
            rep = qs.generate_attribution_report()
            b = rep["buckets"]["experimental"]
            self.assertIsNone(b["likes_per_view"])
            self.assertIsNone(b["subs_per_1k_views"])
            self.assertIsNone(b["avg_pct_viewed"])
            self.assertEqual(b["sample_status"], "insufficient_data")


if __name__ == "__main__":
    unittest.main()
