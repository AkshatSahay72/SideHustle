"""Module: Official YouTube Data API v3 Uploader & Auto-Scheduler

Handles official API video uploads for YouTube Shorts with automatic
scheduled publishing times (staggered across 5 slots daily).
Enforces max 5 videos/day limit to stay well within the free 10,000 quota units.
"""

import os
import json
import random
import subprocess
import webbrowser
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import Dict, Any, Optional, List

from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request
from google.auth.exceptions import RefreshError
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

from src.utils.config import ROOT_DIR, OUTPUT_DIR
from src.utils.logger import logger

# OAuth 2.0 Scopes for YouTube Upload, Management & Analytics (read-only)
SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
]

CLIENT_SECRETS_FILE = ROOT_DIR / "client_secrets.json"
TOKEN_FILE = ROOT_DIR / "token.json"
DAILY_TRACKER_FILE = ROOT_DIR / "logs" / "daily_uploads.json"

MAX_DAILY_UPLOADS = 12  # 8 base daily clips + up to 4 experimental / urgent-news / long-form uploads on top

class YouTubeAPIScheduler:
    def __init__(self):
        self.service = None

    def get_authenticated_service(self, allow_interactive: bool = False):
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
            refreshed = False
            if creds and creds.expired and creds.refresh_token:
                try:
                    logger.info("Refreshing expired YouTube OAuth token...")
                    creds.refresh(Request())
                    refreshed = True
                except RefreshError as ref_err:
                    logger.warning(f"YouTube OAuth token expired/revoked ({ref_err}).")
                    creds = None

            if not refreshed:
                if not allow_interactive:
                    raise RuntimeError(
                        "YouTube OAuth token expired or revoked. Run `python -m src.upload.auth_youtube_api` to re-authorize."
                    )
                if not CLIENT_SECRETS_FILE.exists():
                    raise FileNotFoundError(
                        f"Missing '{CLIENT_SECRETS_FILE.name}'! "
                        "Please download your OAuth client JSON from Google Cloud Console "
                        "and save it as 'client_secrets.json' in the project root."
                    )
                logger.info("Initiating browser authorization flow for YouTube Data API v3 (Profile 2: SideHustle)...")
                flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRETS_FILE), SCOPES)
                chrome_exe = next(
                    (
                        str(p) for p in (
                            Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google/Chrome/Application/chrome.exe",
                            Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Google/Chrome/Application/chrome.exe",
                            Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
                        ) if p.exists()
                    ),
                    None,
                )
                browser_name = None
                if chrome_exe:
                    class _SideHustleBrowser(webbrowser.BaseBrowser):
                        def open(self, url, new=0, autoraise=True):
                            subprocess.Popen([chrome_exe, "--profile-directory=Profile 2", url])
                            return True
                    webbrowser.register("sidehustle-chrome", None, _SideHustleBrowser())
                    browser_name = "sidehustle-chrome"

                creds = flow.run_local_server(
                    port=0,
                    browser=browser_name,
                    access_type="offline",
                    prompt="consent",
                    timeout_seconds=180,
                )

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
            2 * 60 + 30,  # 2:30 AM IST (US Peak)
            3 * 60 + 25,  # 3:25 AM IST
            4 * 60 + 15,  # 4:15 AM IST
            5 * 60 + 5,   # 5:05 AM IST
            5 * 60 + 55,  # 5:55 AM IST
            18 * 60 + 30, # 6:30 PM IST (Evening Peak)
            19 * 60 + 45, # 7:45 PM IST
            21 * 60 + 0,  # 9:00 PM IST
            22 * 60 + 15, # 10:15 PM IST
            23 * 60 + 30, # 11:30 PM IST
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

    def post_engagement_comment(self, video_id: str, comment_text: str) -> bool:
        """Posts an engagement-driving first comment on a newly uploaded Short."""
        if not video_id or not comment_text or not comment_text.strip():
            return False
        try:
            youtube = self.get_authenticated_service()
            youtube.commentThreads().insert(
                part="snippet",
                body={
                    "snippet": {
                        "videoId": video_id,
                        "topLevelComment": {
                            "snippet": {
                                "textOriginal": comment_text.strip()
                            }
                        }
                    }
                }
            ).execute()
            logger.info(f"Posted engagement first comment on {video_id}: '{comment_text.strip()}'")
            return True
        except Exception as err:
            logger.debug(f"Could not post engagement comment on {video_id}: {err}")
            return False

    def verify_video_status(self, video_id: str) -> Dict[str, Any]:
        """Verifies actual YouTube upload & processing/scheduled status via videos().list."""
        if not video_id:
            return {"verified_published": False, "processing": False, "error": "Missing video_id"}
        try:
            youtube = self.get_authenticated_service()
            resp = youtube.videos().list(part="status,processingDetails", id=video_id).execute()
            items = resp.get("items") or []
            if not items:
                return {"verified_published": False, "processing": False, "error": f"Video {video_id} not found on YouTube"}
            item = items[0]
            status = item.get("status", {})
            proc = item.get("processingDetails", {})
            upload_status = status.get("uploadStatus", "")
            proc_status = proc.get("processingStatus", "")
            privacy = status.get("privacyStatus", "")
            publish_at = status.get("publishAt", "")

            if upload_status in ("failed", "rejected", "deleted"):
                return {
                    "verified_published": False,
                    "processing": False,
                    "error": f"YouTube rejected/failed upload: {upload_status} ({status.get('rejectionReason', '')})",
                }
            if proc_status == "processing" and upload_status == "uploaded":
                return {
                    "verified_published": False,
                    "processing": True,
                    "upload_status": upload_status,
                    "processing_status": proc_status,
                }
            verified = (
                upload_status in ("processed", "uploaded")
                and (privacy in ("public", "unlisted") or bool(publish_at))
            )
            return {
                "verified_published": verified,
                "processing": False,
                "upload_status": upload_status,
                "processing_status": proc_status,
                "privacy_status": privacy,
                "publish_at": publish_at,
            }
        except Exception as err:
            return {"verified_published": False, "processing": False, "transient_error": True, "error": str(err)}

    def upload_and_schedule(
        self,
        video_path: str,
        title: str,
        description: str,
        tags: Optional[List[str]] = None,
        schedule_time: Optional[datetime] = None,
        engagement_comment: Optional[str] = None,
        source_video_id: str = "",
        skip_daily_increment: bool = False,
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

        import hashlib
        file_hash = hashlib.sha256(v_path.read_bytes()).hexdigest()
        full_title = title if "#Shorts" in title else f"{title} #Shorts"
        if len(full_title) > 100:
            full_title = full_title[:97] + "..."

        try:
            from src.analytics.growth_db import GrowthDatabase
            if GrowthDatabase().is_duplicate_source_clip(source_video_id, full_title, file_hash=file_hash):
                logger.warning(f"Duplicate upload blocked before YouTube API call: '{full_title}' (source={source_video_id})")
                return {
                    "status": "duplicate_blocked",
                    "message": f"Duplicate video blocked: '{full_title}' already uploaded.",
                }
        except Exception as dup_err:
            logger.debug(f"Duplicate guard check skipped: {dup_err}")

        youtube = self.get_authenticated_service()

        if not schedule_time:
            schedule_time = self.calculate_staggered_slot(video_index=count)

        # Convert schedule_time to ISO 8601 UTC string (required by YouTube Data API)
        publish_at_utc = schedule_time.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")

        # Adapt tags and YouTube category dynamically to the video's niche
        blob = f"{full_title} {' '.join(tags or [])}".lower()
        if any(k in blob for k in ("gta", "gaming", "rp", "stream", "minecraft", "valorant", "npc")):
            category_id = "20"  # Gaming
            default_tags = ["Gaming", "Shorts", "Viral", "Funny Moments", "Clips"]
        elif any(k in blob for k in ("ai", "tech", "software", "science", "coding", "robot", "space")):
            category_id = "28"  # Science & Technology
            default_tags = ["Tech", "AI", "Science", "Shorts", "Viral"]
        elif any(k in blob for k in ("comedy", "standup", "laugh", "roast", "prank", "flagrant")):
            category_id = "23"  # Comedy
            default_tags = ["Comedy", "Funny", "Shorts", "Viral"]
        else:
            category_id = "22"  # People & Blogs (Podcasts, Business, Mindset, IRL)
            default_tags = ["Podcast", "Insights", "Shorts", "Viral", "Trending"]

        combined_tags = list(set((tags or []) + default_tags))

        body = {
            "snippet": {
                "title": full_title,
                "description": description,
                "tags": combined_tags,
                "categoryId": category_id,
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
        if not skip_daily_increment:
            self.increment_today_upload_count()
        try:
            from src.analytics.growth_db import GrowthDatabase
            GrowthDatabase().record_uploaded_clip(
                source_video_id=source_video_id,
                title=full_title,
                file_hash=file_hash,
                youtube_video_id=video_id or "",
            )
        except Exception as rec_err:
            logger.debug(f"Could not record uploaded clip fingerprint: {rec_err}")
        logger.info(f"Successfully uploaded & scheduled video! ID: {video_id} (Today: {count + 1}/{MAX_DAILY_UPLOADS})")

        if engagement_comment:
            self.post_engagement_comment(video_id, engagement_comment)

        return {
            "status": "success",
            "video_id": video_id,
            "url": f"https://youtube.com/shorts/{video_id}",
            "publish_at": publish_at_utc,
            "daily_count": count + 1
        }
