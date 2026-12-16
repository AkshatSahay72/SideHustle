"""Module: File cleanup & rating sheet synchronization utilities

Safely cleans up zero-byte files, uploaded shorts, and synchronizes
ratings.json and checkpoint.json so no phantom cards remain in the UI.
"""

import json
from pathlib import Path
from typing import Optional
from src.utils.config import OUTPUT_DIR
from src.utils.logger import logger

REVIEW_DIR = OUTPUT_DIR / "review_batch"

def prune_clip_from_ratings(filename: str, clip_number: Optional[int] = None):
    """Removes a deleted or uploaded clip from ratings.json, checkpoint.json and RATING_SHEET.md."""
    clean_name = Path(filename).name
    ratings_file = REVIEW_DIR / "ratings.json"
    chk_file = REVIEW_DIR / "checkpoint.json"

    if ratings_file.exists():
        try:
            with open(ratings_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            new_data = [
                c for c in data 
                if c.get("filename") != clean_name and (clip_number is None or c.get("number") != clip_number)
            ]
            if len(new_data) != len(data):
                with open(ratings_file, "w", encoding="utf-8") as f:
                    json.dump(new_data, f, indent=2, ensure_ascii=False)
                try:
                    from scripts.generate_review_batch import update_rating_files
                    update_rating_files(new_data)
                except Exception:
                    pass
                logger.info(f"Pruned '{clean_name}' from ratings.json and RATING_SHEET.md.")
        except Exception as e:
            logger.warning(f"Could not prune '{clean_name}' from ratings.json: {e}")

    if chk_file.exists():
        try:
            with open(chk_file, "r", encoding="utf-8") as f:
                chk = json.load(f)
            if "successful_clips" in chk and isinstance(chk["successful_clips"], list):
                chk["successful_clips"] = [
                    c for c in chk["successful_clips"]
                    if c.get("filename") != clean_name and (clip_number is None or c.get("number") != clip_number)
                ]
                with open(chk_file, "w", encoding="utf-8") as f:
                    json.dump(chk, f, indent=2, ensure_ascii=False)
        except Exception as e:
            logger.warning(f"Could not prune '{clean_name}' from checkpoint.json: {e}")

def purge_zero_byte_mp4s():
    """Scans OUTPUT_DIR and REVIEW_DIR to delete empty/corrupt 0-byte MP4 files."""
    for folder in [OUTPUT_DIR, REVIEW_DIR]:
        if folder.exists():
            for f in folder.glob("*.mp4"):
                try:
                    if f.is_file() and f.stat().st_size == 0:
                        f.unlink()
                        logger.info(f"Purged 0-byte MP4: {f.name}")
                except Exception as e:
                    logger.warning(f"Failed to remove 0-byte file {f}: {e}")
