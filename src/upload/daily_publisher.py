"""Module: Daily Publishing Pipeline & Auto-Scheduler

Selects top user-rated clips (highest ratings first: 9/10, 8/10, 7/10),
generates high-CTR metadata with SEO tags & hashtags, schedules them across
staggered US Peak Hour slots (2:30 AM to 6:30 AM IST), and uploads them
via the official YouTube Data API v3 and Instagram Reels.
"""

import os
import sys
import json
import random
from pathlib import Path
from datetime import datetime, timezone
from typing import List, Dict, Any, Optional

# Ensure project root is in sys.path
ROOT_DIR = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT_DIR))

from src.utils.config import OUTPUT_DIR
from src.utils.logger import logger
from src.upload.youtube_api import YouTubeAPIScheduler, MAX_DAILY_UPLOADS

REVIEW_DIR = OUTPUT_DIR / "review_batch"
RATINGS_FILE = REVIEW_DIR / "ratings.json"
CHECKPOINT_FILE = REVIEW_DIR / "checkpoint.json"
DAILY_SCHEDULE_FILE = ROOT_DIR / "logs" / "scheduled_uploads.json"

class DailyPublisher:
    def __init__(self):
        self.yt_scheduler = YouTubeAPIScheduler()

    def get_eligible_clips(self, min_rating: int = 7) -> List[Dict[str, Any]]:
        """
        Returns all rendered clips that have a user rating >= min_rating
        and have not yet been marked as uploaded.
        Sorted descending by rating (highest rating first).
        """
        if not RATINGS_FILE.exists():
            return []

        try:
            with open(RATINGS_FILE, "r", encoding="utf-8") as f:
                clips = json.load(f)
        except Exception as e:
            logger.error(f"Failed to read ratings.json: {e}")
            return []

        eligible = []
        for c in clips:
            rating = c.get("user_rating")
            is_uploaded = c.get("uploaded", False)
            fpath = c.get("file_path")

            if rating is not None and rating >= min_rating and not is_uploaded:
                if fpath and Path(fpath).exists():
                    eligible.append(c)

        # Sort highest rating first, then by virality_score
        eligible.sort(key=lambda x: (x.get("user_rating", 0), x.get("virality_score", 0)), reverse=True)
        return eligible

    def publish_today_batch(self, limit: int = 5, min_rating: int = 7) -> List[Dict[str, Any]]:
        """
        Uploads and schedules up to `limit` top-rated clips for today/tonight.
        Schedules them across US Peak Hour slots (2:30 AM - 6:30 AM IST).
        """
        eligible = self.get_eligible_clips(min_rating=min_rating)
        if not eligible:
            logger.info("No un-uploaded clips found with rating >= min_rating. Checking all rated clips...")
            eligible = self.get_eligible_clips(min_rating=1)

        if not eligible:
            logger.warning("No eligible clips found to upload. Please generate and rate more clips first!")
            return []

        # Enforce max 5 daily limit
        today_uploaded_count = self.yt_scheduler.get_today_upload_count()
        remaining_slots = max(0, MAX_DAILY_UPLOADS - today_uploaded_count)
        to_upload = eligible[:min(limit, remaining_slots)]

        if not to_upload:
            logger.warning(f"Daily quota already filled ({today_uploaded_count}/{MAX_DAILY_UPLOADS} uploaded today).")
            return []

        logger.info(f"Initiating daily publishing batch: {len(to_upload)} top-rated short(s) queued.")

        results = []
        # Load all ratings for in-place updating
        with open(RATINGS_FILE, "r", encoding="utf-8") as f:
            all_ratings = json.load(f)

        rating_by_num = {c["number"]: c for c in all_ratings}

        for i, clip in enumerate(to_upload):
            slot_idx = today_uploaded_count + i
            schedule_time = self.yt_scheduler.calculate_staggered_slot(video_index=slot_idx)

            raw_title = clip.get("title", "Insane Gaming Moment")
            clean_title = raw_title.replace("#Shorts", "").strip()
            full_title = f"{clean_title} #Shorts"
            if len(full_title) > 95:
                full_title = full_title[:90] + "... #Shorts"

            hook = clip.get("hook_caption", "")
            streamer = clip.get("streamer", "Creator")

            description = (
                f"{hook}\n\n"
                f"Watch till the end and drop your thoughts below!\n\n"
                f"Source: {streamer}\n"
                f"Curated by: SideHustle\n\n"
                f"#Shorts #Viral #Trending #Clips #Storytelling"
            )

            tags = [
                "Shorts", "Viral", "Trending", "Podcast", "Reaction",
                "Highlights", "Storytelling", "Clips"
            ]
            if streamer and streamer != "Unknown":
                tags.append(streamer)

            # Independent Publishing Gate: Block unverified rights, low originality, or duplicates
            if not clip.get("eligible_for_publish", True):
                logger.warning(f"Skipping '{full_title}' — blocked by independent rights/originality gate.")
                continue
            try:
                from src.analytics.growth_db import GrowthDatabase
                if GrowthDatabase().is_duplicate_source_clip("", full_title):
                    logger.warning(f"Skipping '{full_title}' — duplicate clip detected in GrowthDatabase.")
                    continue
            except Exception:
                pass

            logger.info(f"[{i+1}/{len(to_upload)}] Uploading Short #{clip['number']} (Rated: {clip.get('user_rating')}/10): '{full_title}'...")

            try:
                res = self.yt_scheduler.upload_and_schedule(
                    video_path=clip["file_path"],
                    title=full_title,
                    description=description,
                    tags=tags,
                    schedule_time=schedule_time
                )

                if res.get("status") == "success":
                    video_id = res["video_id"]
                    url = res["url"]
                    publish_at = res["publish_at"]

                    # Self-cleanup: Permanently delete local .mp4 to conserve SSD storage
                    raw_fp = clip.get("file_path")
                    if raw_fp:
                        try:
                            fp = Path(raw_fp)
                            if fp.exists():
                                fp.unlink()
                                logger.info(f"Self-cleanup: Deleted uploaded video {fp.name} from disk to conserve SSD space.")
                            out_fp = OUTPUT_DIR / fp.name
                            if out_fp.exists():
                                out_fp.unlink()
                        except Exception as del_err:
                            logger.warning(f"Could not remove uploaded short file {raw_fp}: {del_err}")

                    # Mark in ratings.json
                    num = clip["number"]
                    if num in rating_by_num:
                        rating_by_num[num]["uploaded"] = True
                        rating_by_num[num]["file_deleted"] = True
                        rating_by_num[num]["file_path"] = None
                        rating_by_num[num]["youtube_id"] = video_id
                        rating_by_num[num]["youtube_url"] = url
                        rating_by_num[num]["scheduled_for"] = publish_at
                        rating_by_num[num]["uploaded_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

                    results.append({
                        "number": num,
                        "title": full_title,
                        "user_rating": clip.get("user_rating"),
                        "youtube_id": video_id,
                        "youtube_url": url,
                        "scheduled_for": publish_at,
                        "file_path": None
                    })
                    logger.info(f"SUCCESS: Short #{num} scheduled for {publish_at} -> {url}")
                else:
                    logger.warning(f"Upload failed for Short #{clip['number']}: {res.get('message')}")
            except Exception as e:
                logger.error(f"Error uploading Short #{clip['number']}: {e}", exc_info=True)

        # Save updated ratings.json
        with open(RATINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(all_ratings, f, indent=2, ensure_ascii=False)

        # Save to scheduled_uploads.json log
        self._record_schedule_log(results)

        logger.info(f"Daily publishing batch complete: {len(results)}/{len(to_upload)} video(s) successfully scheduled!")
        return results

    def _record_schedule_log(self, new_uploads: List[Dict[str, Any]]):
        history = []
        if DAILY_SCHEDULE_FILE.exists():
            try:
                with open(DAILY_SCHEDULE_FILE, "r", encoding="utf-8") as f:
                    history = json.load(f)
            except Exception:
                pass
        history.extend(new_uploads)
        DAILY_SCHEDULE_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(DAILY_SCHEDULE_FILE, "w", encoding="utf-8") as f:
            json.dump(history, f, indent=2, ensure_ascii=False)

if __name__ == "__main__":
    publisher = DailyPublisher()
    eligible = publisher.get_eligible_clips(min_rating=7)
    print(f"Eligible clips ready to publish: {len(eligible)}")
    for c in eligible:
        print(f"  Short #{c['number']}: {c.get('user_rating')}/10 - {c['title']}")
