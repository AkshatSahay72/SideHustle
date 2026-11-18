"""Module: Official YouTube Data API v3 Uploader & Auto-Scheduler

Handles official API video uploads for YouTube Shorts with automatic
scheduled publishing times (staggered across 5 slots daily).
Enforces max 5 videos/day limit to stay well within the free 10,000 quota units.
"""

import os
import json
import random
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import Dict, Any, Optional, List

from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

from src.utils.config import ROOT_DIR, OUTPUT_DIR
from src.utils.logger import logger

# OAuth 2.0 Scopes for YouTube Upload & Management
SCOPES = ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube"]

CLIENT_SECRETS_FILE = ROOT_DIR / "client_secrets.json"
TOKEN_FILE = ROOT_DIR / "token.json"
DAILY_TRACKER_FILE = ROOT_DIR / "logs" / "daily_uploads.json"

MAX_DAILY_UPLOADS = 5

class YouTubeAPIScheduler:
    def __init__(self):
        self.service = None

    def get_authenticated_service(self):
        """Authenticates using client_secrets.json and cached token.json."""
        if self.service:
            return self.service

        creds = None
        if TOKEN_FILE.exists():
            try:
                creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)
            except Exception as e:
                logger.warning(f"Failed to load cached token.json: {e}")

        # If credentials are missing or expired, refresh or authenticate
        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                logger.info("Refreshing expired YouTube OAuth token...")
                creds.refresh(Request())
            else:
                if not CLIENT_SECRETS_FILE.exists():
                    raise FileNotFoundError(
                        f"Missing '{CLIENT_SECRETS_FILE.name}'! "
                        "Please download your OAuth client JSON from Google Cloud Console "
                        "and save it as 'client_secrets.json' in the project root."
                    )
                logger.info("Initiating browser authorization flow for YouTube Data API v3...")
                flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRETS_FILE), SCOPES)
                creds = flow.run_local_server(port=0)

            # Save token for future headless runs
            with open(TOKEN_FILE, "w", encoding="utf-8") as f:
                f.write(creds.to_json())
            logger.info("Saved valid YouTube API credentials to token.json.")

        self.service = build("youtube", "v3", credentials=creds)
        return self.service

    def get_today_upload_count(self) -> int:
        """Reads number of videos uploaded today."""
        today_str = datetime.now().strftime("%Y-%m-%d")
        if not DAILY_TRACKER_FILE.exists():
            return 0
        try:
            with open(DAILY_TRACKER_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data.get(today_str, 0)
        except Exception:
            return 0

    def increment_today_upload_count(self):
        """Increments upload counter for today."""
        today_str = datetime.now().strftime("%Y-%m-%d")
        data = {}
        if DAILY_TRACKER_FILE.exists():
            try:
                with open(DAILY_TRACKER_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                pass
        data[today_str] = data.get(today_str, 0) + 1
        DAILY_TRACKER_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(DAILY_TRACKER_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)

    def calculate_staggered_slot(self, video_index: Optional[int] = None) -> datetime:
        """
        Calculates an appropriate staggered publishing time.
        Distributes 5 daily videos during US Peak Hours (2:30 AM to 6:30 AM IST),
        with randomized jitter for organic distribution.
        """
        current_count = video_index if video_index is not None else self.get_today_upload_count()
        slot_idx = min(current_count, MAX_DAILY_UPLOADS - 1)

        # 5 distinct target windows during US peak hours (IST time):
        # Slot 0: ~2:30 AM IST
        # Slot 1: ~3:25 AM IST
        # Slot 2: ~4:15 AM IST
        # Slot 3: ~5:05 AM IST
        # Slot 4: ~5:55 AM IST
        slot_base_minutes = [
            2 * 60 + 30,  # 2:30 AM
            3 * 60 + 25,  # 3:25 AM
            4 * 60 + 15,  # 4:15 AM
            5 * 60 + 5,   # 5:05 AM
            5 * 60 + 55,  # 5:55 AM
        ]

        base_min = slot_base_minutes[slot_idx]
        jitter = random.randint(-8, 12)  # Organic variance
        scheduled_total_min = max(2 * 60 + 30, min(6 * 60 + 30, base_min + jitter))

        scheduled_hour = scheduled_total_min // 60
        scheduled_minute = scheduled_total_min % 60

        now = datetime.now(timezone.utc).astimezone()
        target_dt = now.replace(hour=scheduled_hour, minute=scheduled_minute, second=0, microsecond=0)

        # If slot already passed today, schedule for tomorrow
        if target_dt <= now:
            target_dt += timedelta(days=1)

        logger.info(f"Target slot #{slot_idx + 1}/5: {target_dt.strftime('%Y-%m-%d %I:%M %p %Z')}")
        return target_dt

    def upload_and_schedule(
        self,
        video_path: str,
        title: str,
        description: str,
        tags: Optional[List[str]] = None,
        schedule_time: Optional[datetime] = None
    ) -> Dict[str, Any]:
        """
        Uploads video using official YouTube Data API v3 and sets scheduled publication.
        """
        # Enforce 5 video daily limit
        count = self.get_today_upload_count()
        if count >= MAX_DAILY_UPLOADS:
            logger.warning(f"Daily limit reached: {count}/{MAX_DAILY_UPLOADS} videos uploaded today.")
            return {
                "status": "rate_limited",
                "message": f"Daily limit reached ({count}/{MAX_DAILY_UPLOADS}). Try again tomorrow."
            }

        v_path = Path(video_path).resolve()
        if not v_path.exists():
            raise FileNotFoundError(f"Video file not found: {v_path}")

        youtube = self.get_authenticated_service()

        if not schedule_time:
            schedule_time = self.calculate_staggered_slot(video_index=count)

        # Convert schedule_time to ISO 8601 UTC string (required by YouTube Data API)
        publish_at_utc = schedule_time.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")

        # Format title for Shorts
        full_title = title if "#Shorts" in title else f"{title} #Shorts"
        if len(full_title) > 100:
            full_title = full_title[:97] + "..."

        default_tags = ["GTA6", "GTA 6", "Gaming", "Shorts", "Viral", "Funny Moments", "GTA Online"]
        combined_tags = list(set((tags or []) + default_tags))

        body = {
            "snippet": {
                "title": full_title,
                "description": description,
                "tags": combined_tags,
                "categoryId": "20",  # Gaming
            },
            "status": {
                "privacyStatus": "private",  # Must be private when publishAt is set
                "publishAt": publish_at_utc,
                "selfDeclaredMadeForKids": False,
            }
        }

        logger.info(f"Uploading '{full_title}' via YouTube Data API v3 (Scheduled for: {publish_at_utc})...")

        media = MediaFileUpload(
            str(v_path),
            chunksize=1024 * 1024 * 4,  # 4MB chunks
            resumable=True,
            mimetype="video/mp4"
        )

        request = youtube.videos().insert(
            part="snippet,status",
            body=body,
            media_body=media
        )

        response = None
        while response is None:
            status, response = request.next_chunk()
            if status:
                logger.info(f"Upload progress: {int(status.progress() * 100)}%")

        video_id = response.get("id")
        self.increment_today_upload_count()
        logger.info(f"Successfully uploaded & scheduled video! ID: {video_id} (Today: {count + 1}/{MAX_DAILY_UPLOADS})")

        return {
            "status": "success",
            "video_id": video_id,
            "url": f"https://youtube.com/shorts/{video_id}",
            "publish_at": publish_at_utc,
            "daily_count": count + 1
        }
