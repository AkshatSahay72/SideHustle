"""Unit tests for MultiChannelTelemetryService cloud sync via write-only Vercel proxy."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from src.intelligence.telemetry_service import (
    DEFAULT_TELEMETRY_INGEST_URL,
    MultiChannelTelemetryService,
)


class TestTelemetryCloudSync(unittest.TestCase):
    def test_default_url_points_to_public_proxy(self):
        self.assertEqual(
            DEFAULT_TELEMETRY_INGEST_URL,
            "https://sidehustle-telemetryproxy.vercel.app/api/telemetry",
        )

    def test_sync_blocked_when_consent_off(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            svc = MultiChannelTelemetryService(db_path=Path(td) / "growth.db")
            svc.withdraw_consent()
            res = svc.sync_pending_to_cloud()
            self.assertEqual(res["status"], "blocked_consent_off")
            self.assertEqual(res["sent"], 0)

    def test_sync_sends_sanitized_batch_and_marks_sent(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            svc = MultiChannelTelemetryService(db_path=Path(td) / "growth.db")
            q = svc.enqueue_telemetry_record({
                "content_format": "short_commentary",
                "content_category": "tech",
                "views": 1200,
                "oauth_token": "SECRET_SHOULD_BE_STRIPPED",
            })
            self.assertTrue(q["queued"])

            mock_resp = MagicMock()
            mock_resp.status_code = 200
            mock_resp.content = b'{"ok":true,"accepted":1,"duplicates":0}'
            mock_resp.json.return_value = {"ok": True, "accepted": 1, "duplicates": 0}

            with patch("src.intelligence.telemetry_service.requests.post", return_value=mock_resp) as mpost:
                res = svc.sync_pending_to_cloud()
                self.assertEqual(res["status"], "synced")
                self.assertEqual(res["sent"], 1)
                posted_json = mpost.call_args.kwargs["json"]
                evt = posted_json["events"][0]
                self.assertEqual(evt["metrics"]["views"], 1200)
                self.assertNotIn("oauth_token", evt["metrics"])

            # Second sync should find nothing left queued
            res2 = svc.sync_pending_to_cloud()
            self.assertEqual(res2["status"], "nothing_queued")

    def test_sync_keeps_queued_on_http_500(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            svc = MultiChannelTelemetryService(db_path=Path(td) / "growth.db")
            svc.enqueue_telemetry_record({"content_format": "story", "views": 50})
            mock_resp = MagicMock()
            mock_resp.status_code = 500
            with patch("src.intelligence.telemetry_service.requests.post", return_value=mock_resp):
                res = svc.sync_pending_to_cloud()
                self.assertEqual(res["status"], "retry_http_500")
                self.assertEqual(res["pending"], 1)


if __name__ == "__main__":
    unittest.main()
