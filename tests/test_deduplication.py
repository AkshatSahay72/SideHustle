"""Tests for persistent source-ID, normalized-title, and file-hash upload deduplication."""

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.analytics.growth_db import GrowthDatabase


class TestUploadDeduplication(unittest.TestCase):
    def test_source_title_and_hash_dedup(self):
        tmp_db = Path(tempfile.mkdtemp()) / "dedup_test.db"
        gdb = GrowthDatabase(db_path=tmp_db)

        self.assertFalse(gdb.is_duplicate_source_clip("vid_abc123", "Crazy AI Breakthrough #Shorts", "hash_111"))

        gdb.record_uploaded_clip(
            source_video_id="vid_abc123",
            title="Crazy AI Breakthrough #Shorts",
            file_hash="hash_111",
            youtube_video_id="yt_short_001",
        )

        # 1. Same source video ID -> blocked
        self.assertTrue(gdb.is_duplicate_source_clip("vid_abc123", "Different Title", "hash_other"))
        # 2. Same normalized title (without #Shorts, different case) -> blocked
        self.assertTrue(gdb.is_duplicate_source_clip("vid_new", "crazy ai breakthrough!", "hash_other"))
        # 3. Same file hash -> blocked
        self.assertTrue(gdb.is_duplicate_source_clip("vid_new", "Completely Different Title", "hash_111"))
        # 4. Unique source, title, and hash -> allowed
        self.assertFalse(gdb.is_duplicate_source_clip("vid_xyz789", "Brand New Unique Topic", "hash_222"))


if __name__ == "__main__":
    unittest.main()
