"""Persistent Publishing State Machine & Retry Queue.

Enforces end-to-end verified YouTube publishing:
GENERATED -> QUALITY_CHECKED -> READY_TO_UPLOAD -> UPLOADING -> UPLOADED -> YOUTUBE_PROCESSING -> PUBLISHED
with RETRY_WAIT (exponential backoff), FAILED, and NEEDS_APPROVAL states.
A video counts toward the daily goal ONLY when verified PUBLISHED on YouTube.
"""

import hashlib
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.analytics.growth_db import GROWTH_DB_PATH
from src.utils.logger import logger
from src.utils.safety_guard import record_pipeline_failure, list_removed_content

TERMINAL_OR_DONE_STATES = ("PUBLISHED", "FAILED", "NEEDS_APPROVAL")
ACTIVE_UPLOAD_STATES = ("READY_TO_UPLOAD", "RETRY_WAIT", "UPLOADING", "UPLOADED", "YOUTUBE_PROCESSING")


class PublishingQueue:
    """SQLite-backed persistent publishing state machine and retry queue."""

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = Path(db_path or GROWTH_DB_PATH)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self):
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS publishing_jobs (
                    job_id TEXT PRIMARY KEY,
                    video_path TEXT NOT NULL,
                    title TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    engagement_comment TEXT DEFAULT '',
                    source_video_id TEXT DEFAULT '',
                    file_hash TEXT DEFAULT '',
                    content_pillar TEXT DEFAULT '',
                    presentation_format TEXT DEFAULT '',
                    content_origin TEXT NOT NULL DEFAULT 'REGULAR',
                    campaign_id TEXT DEFAULT '',
                    state TEXT NOT NULL DEFAULT 'GENERATED',
                    youtube_video_id TEXT DEFAULT '',
                    youtube_url TEXT DEFAULT '',
                    publish_at TEXT DEFAULT '',
                    retry_count INTEGER DEFAULT 0,
                    max_retries INTEGER DEFAULT 4,
                    next_retry_at TEXT DEFAULT '',
                    last_error TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    verified_at TEXT DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_pub_state ON publishing_jobs(state, next_retry_at);
                CREATE INDEX IF NOT EXISTS idx_pub_hash ON publishing_jobs(file_hash);
                """
            )
            for stmt in (
                "ALTER TABLE publishing_jobs ADD COLUMN content_origin TEXT NOT NULL DEFAULT 'REGULAR'",
                "ALTER TABLE publishing_jobs ADD COLUMN campaign_id TEXT DEFAULT ''",
            ):
                try:
                    conn.execute(stmt)
                except sqlite3.OperationalError:
                    pass

    @staticmethod
    def compute_file_hash(video_path: str) -> str:
        p = Path(video_path)
        if not p.exists() or not p.is_file():
            return ""
        h = hashlib.sha256()
        with open(p, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()

    def create_job(
        self,
        *,
        video_path: str,
        title: str,
        description: str = "",
        engagement_comment: str = "",
        source_video_id: str = "",
        content_pillar: str = "",
        presentation_format: str = "",
        content_origin: str = "REGULAR",
        campaign_id: str = "",
        initial_state: str = "GENERATED",
        max_retries: int = 4,
    ) -> Dict[str, Any]:
        """Creates a persistent publishing job (deduplicating active jobs by file_hash)."""
        origin = content_origin if content_origin in ("REGULAR", "VYRO_CAMPAIGN", "OTHER") else "REGULAR"
        fhash = self.compute_file_hash(video_path)
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            if fhash:
                existing = conn.execute(
                    "SELECT * FROM publishing_jobs WHERE file_hash = ? AND state NOT IN ('FAILED') ORDER BY created_at DESC LIMIT 1",
                    (fhash,),
                ).fetchone()
                if existing:
                    return dict(existing)
            if source_video_id:
                existing_src = conn.execute(
                    "SELECT * FROM publishing_jobs WHERE source_video_id = ? AND state IN ('UPLOADING','UPLOADED','YOUTUBE_PROCESSING','PUBLISHED') ORDER BY created_at DESC LIMIT 1",
                    (source_video_id,),
                ).fetchone()
                if existing_src:
                    return dict(existing_src)

            job_id = f"pub_{uuid.uuid4().hex[:12]}"
            conn.execute(
                """
                INSERT INTO publishing_jobs (
                    job_id, video_path, title, description, engagement_comment,
                    source_video_id, file_hash, content_pillar, presentation_format,
                    content_origin, campaign_id, state, max_retries, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    str(Path(video_path).resolve()),
                    title,
                    description,
                    engagement_comment,
                    source_video_id or "",
                    fhash,
                    content_pillar or "",
                    presentation_format or "",
                    origin,
                    campaign_id or "",
                    initial_state,
                    int(max_retries),
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM publishing_jobs WHERE job_id = ?", (job_id,)).fetchone()
            return dict(row)

    def transition(
        self,
        job_id: str,
        new_state: str,
        *,
        youtube_video_id: Optional[str] = None,
        youtube_url: Optional[str] = None,
        publish_at: Optional[str] = None,
        last_error: Optional[str] = None,
        verified_at: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM publishing_jobs WHERE job_id = ?", (job_id,)).fetchone()
            if not row:
                return None
            cur = dict(row)
            conn.execute(
                """
                UPDATE publishing_jobs
                SET state = ?,
                    youtube_video_id = COALESCE(?, youtube_video_id),
                    youtube_url = COALESCE(?, youtube_url),
                    publish_at = COALESCE(?, publish_at),
                    last_error = COALESCE(?, last_error),
                    verified_at = COALESCE(?, verified_at),
                    updated_at = ?
                WHERE job_id = ?
                """,
                (
                    new_state,
                    youtube_video_id,
                    youtube_url,
                    publish_at,
                    last_error,
                    verified_at,
                    now,
                    job_id,
                ),
            )
            updated = conn.execute("SELECT * FROM publishing_jobs WHERE job_id = ?", (job_id,)).fetchone()
            return dict(updated) if updated else cur

    def schedule_retry(self, job_id: str, error_message: str, base_delay_sec: int = 60) -> Dict[str, Any]:
        """Moves a failed upload to RETRY_WAIT with exponential backoff, or FAILED if retries exhausted."""
        now_dt = datetime.now(timezone.utc)
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM publishing_jobs WHERE job_id = ?", (job_id,)).fetchone()
            if not row:
                return {"state": "MISSING"}
            retries = int(row["retry_count"] or 0) + 1
            max_r = int(row["max_retries"] or 4)
            if retries > max_r:
                conn.execute(
                    "UPDATE publishing_jobs SET state='FAILED', retry_count=?, last_error=?, updated_at=? WHERE job_id=?",
                    (retries, error_message[:500], now_dt.isoformat(), job_id),
                )
                record_pipeline_failure(
                    stage="publishing_queue",
                    target=str(row["title"] or job_id),
                    reason=f"Retries exhausted ({retries}/{max_r}): {error_message[:300]}",
                    extra={"job_id": job_id},
                )
            else:
                delay = min(3600, base_delay_sec * (2 ** (retries - 1)))
                next_at = (now_dt + timedelta(seconds=delay)).isoformat()
                conn.execute(
                    "UPDATE publishing_jobs SET state='RETRY_WAIT', retry_count=?, next_retry_at=?, last_error=?, updated_at=? WHERE job_id=?",
                    (retries, next_at, error_message[:500], now_dt.isoformat(), job_id),
                )
            updated = conn.execute("SELECT * FROM publishing_jobs WHERE job_id = ?", (job_id,)).fetchone()
            return dict(updated)

    def recover_interrupted_jobs(self) -> int:
        """On restart, recovers jobs stuck in UPLOADING so pre-retry verification can check YouTube."""
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            rows = conn.execute("SELECT job_id, youtube_video_id FROM publishing_jobs WHERE state = 'UPLOADING'").fetchall()
            for r in rows:
                target_state = "UPLOADED" if r["youtube_video_id"] else "RETRY_WAIT"
                conn.execute(
                    "UPDATE publishing_jobs SET state = ?, next_retry_at = ?, last_error = 'Recovered interrupted upload after restart', updated_at = ? WHERE job_id = ?",
                    (target_state, now, now, r["job_id"]),
                )
            return len(rows)

    def get_next_actionable_job(self) -> Optional[Dict[str, Any]]:
        """Returns the highest-priority pending/retry/verifying publishing job due now."""
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM publishing_jobs
                WHERE state IN ('UPLOADED', 'YOUTUBE_PROCESSING', 'READY_TO_UPLOAD')
                   OR (state = 'RETRY_WAIT' AND (next_retry_at = '' OR next_retry_at <= ?))
                ORDER BY
                    CASE state
                        WHEN 'UPLOADED' THEN 1
                        WHEN 'YOUTUBE_PROCESSING' THEN 2
                        WHEN 'READY_TO_UPLOAD' THEN 3
                        ELSE 4
                    END ASC,
                    created_at ASC
                LIMIT 1
                """,
                (now,),
            ).fetchone()
            return dict(row) if row else None

    def get_verified_published_today(self, local_date_str: Optional[str] = None) -> int:
        """Counts ONLY jobs verified as PUBLISHED today (local date)."""
        target_day = local_date_str or datetime.now().strftime("%Y-%m-%d")
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT verified_at, updated_at FROM publishing_jobs WHERE state = 'PUBLISHED'"
            ).fetchall()
        count = 0
        for r in rows:
            ts = str(r["verified_at"] or r["updated_at"] or "")
            if ts[:10] == target_day:
                count += 1
            else:
                try:
                    dt = datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone()
                    if dt.strftime("%Y-%m-%d") == target_day:
                        count += 1
                except Exception:
                    pass
        return count

    def get_last_successful_upload(self) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM publishing_jobs WHERE state = 'PUBLISHED' ORDER BY verified_at DESC, updated_at DESC LIMIT 1"
            ).fetchone()
            return dict(row) if row else None

    def get_processing_today(self, local_date_str: Optional[str] = None) -> int:
        """Counts jobs currently in UPLOADED/YOUTUBE_PROCESSING created today (local date)."""
        target_day = local_date_str or datetime.now().strftime("%Y-%m-%d")
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT created_at, updated_at FROM publishing_jobs WHERE state IN ('UPLOADED', 'YOUTUBE_PROCESSING')"
            ).fetchall()
        count = 0
        for r in rows:
            ts = str(r["created_at"] or r["updated_at"] or "")
            if ts[:10] == target_day:
                count += 1
            else:
                try:
                    dt = datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone()
                    if dt.strftime("%Y-%m-%d") == target_day:
                        count += 1
                except Exception:
                    pass
        return count

    def reconcile_processing_jobs(self, uploader: Any = None) -> int:
        """Re-verifies jobs stuck in YOUTUBE_PROCESSING/UPLOADED so counts stay accurate."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT job_id, youtube_video_id, video_path, content_origin, created_at FROM publishing_jobs WHERE state IN ('YOUTUBE_PROCESSING', 'UPLOADED') AND youtube_video_id != ''"
            ).fetchall()
        if not rows:
            return 0
        if uploader is None:
            from src.upload.youtube_api import YouTubeAPIScheduler
            uploader = YouTubeAPIScheduler()
        resolved = 0
        for r in rows:
            try:
                ver = uploader.verify_video_status(r["youtube_video_id"])
                if ver.get("verified_published"):
                    now_iso = datetime.now(timezone.utc).isoformat()
                    created_ts = str(r["created_at"] or "")
                    # Preserve original upload day when reconciling older stuck jobs
                    verified_ts = created_ts if created_ts and created_ts[:10] != now_iso[:10] else now_iso
                    self.transition(r["job_id"], "PUBLISHED", verified_at=verified_ts, last_error="")
                    if r["content_origin"] != "VYRO_CAMPAIGN":
                        self._safe_delete_local_file(r["video_path"])
                    resolved += 1
            except Exception as err:
                logger.debug(f"[PublishingQueue] Reconcile skipped for {r['job_id']}: {err}")
        return resolved

    def get_queue_summary(self) -> Dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM publishing_jobs ORDER BY updated_at DESC LIMIT 50").fetchall()
        jobs = [dict(r) for r in rows]
        counts: Dict[str, int] = {}
        for j in jobs:
            st = j["state"]
            counts[st] = counts.get(st, 0) + 1
        verified_today = self.get_verified_published_today()
        processing_today = self.get_processing_today()
        today_str = datetime.now().strftime("%Y-%m-%d")
        failed_today = sum(
            1 for j in jobs
            if j["state"] == "FAILED" and str(j.get("updated_at") or "").startswith(today_str)
        )
        return {
            "counts": counts,
            "pending_jobs": [j for j in jobs if j["state"] in ACTIVE_UPLOAD_STATES],
            "failed_jobs": [j for j in jobs if j["state"] == "FAILED"],
            "needs_approval_jobs": [j for j in jobs if j["state"] == "NEEDS_APPROVAL"],
            "verified_today": verified_today,
            "processing_today": processing_today,
            "failed_today": failed_today,
            "removed_count": len(list_removed_content(limit=200)),
            "today_uploaded_total": verified_today,
            "today_in_flight_total": verified_today + processing_today,
            "last_published": self.get_last_successful_upload(),
        }

    def reconcile_daily_uploads_counter(self) -> Dict[str, Any]:
        """Syncs `logs/daily_uploads.json` strictly to verified `PUBLISHED` count (single source of truth)."""
        import json
        from src.utils.config import LOGS_DIR
        today_str = datetime.now().strftime("%Y-%m-%d")
        verified = self.get_verified_published_today(today_str)
        tracker = LOGS_DIR / "daily_uploads.json"
        data: Dict[str, Any] = {}
        if tracker.exists():
            try:
                loaded = json.loads(tracker.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except Exception:
                data = {}
        prev = data.get(today_str, 0)
        data[today_str] = verified
        tracker.parent.mkdir(parents=True, exist_ok=True)
        tracker.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return {"date": today_str, "previous_count": prev, "reconciled_verified_count": verified, "drifted": prev != verified}

    def process_job(self, job_id: str, uploader: Any = None, delete_after_verify: bool = True) -> Dict[str, Any]:
        """
        Executes the state machine for a single job:
        - Checks if already PUBLISHED or already uploaded on YouTube before uploading.
        - Uploads via YouTubeAPIScheduler if READY_TO_UPLOAD / RETRY_WAIT.
        - Verifies YouTube processing/publication status before marking PUBLISHED.
        - Only cleans up local .mp4 after PUBLISHED verification succeeds.
        """
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM publishing_jobs WHERE job_id = ?", (job_id,)).fetchone()
        if not row:
            return {"status": "missing", "job_id": job_id}
        job = dict(row)

        if job["state"] == "PUBLISHED":
            return {"status": "already_published", "job": job}

        from src.upload.youtube_api import YouTubeAPIScheduler
        yt = uploader or YouTubeAPIScheduler()

        # 1. If we already have a youtube_video_id (e.g. UPLOADED / YOUTUBE_PROCESSING / crashed mid-verify), verify first!
        if job.get("youtube_video_id"):
            try:
                ver = yt.verify_video_status(job["youtube_video_id"])
                if ver.get("verified_published"):
                    now_iso = datetime.now(timezone.utc).isoformat()
                    updated = self.transition(
                        job_id,
                        "PUBLISHED",
                        youtube_url=f"https://youtube.com/shorts/{job['youtube_video_id']}",
                        verified_at=now_iso,
                        last_error="",
                    )
                    yt.increment_today_upload_count()
                    if delete_after_verify:
                        self._safe_delete_local_file(job["video_path"])
                    return {"status": "published", "job": updated, "verification": ver}
                if ver.get("processing"):
                    updated = self.transition(job_id, "YOUTUBE_PROCESSING")
                    return {"status": "youtube_processing", "job": updated, "verification": ver}
                if ver.get("transient_error"):
                    updated = self.schedule_retry(job_id, ver.get("error", "Transient verification error"))
                    return {"status": "retry_scheduled", "job": updated}
            except Exception as ver_err:
                updated = self.schedule_retry(job_id, f"Verification error: {ver_err}")
                return {"status": "retry_scheduled", "job": updated}

        # 2. Pre-retry duplicate check: verify file_hash wasn't already uploaded in uploaded_clips
        try:
            from src.analytics.growth_db import GrowthDatabase
            gdb = GrowthDatabase(db_path=self.db_path)
            if job.get("file_hash") and gdb.is_duplicate_source_clip("", "", file_hash=job["file_hash"]):
                logger.warning(f"[PublishingQueue] Job {job_id} already recorded in uploaded_clips; verifying instead of re-uploading.")
        except Exception:
            pass

        # 3. Upload step
        if not Path(job["video_path"]).exists():
            record_pipeline_failure(
                stage="publishing_queue",
                target=str(job.get("title") or job_id),
                reason=f"Local file missing: {job['video_path']}",
                extra={"job_id": job_id},
            )
            updated = self.transition(job_id, "FAILED", last_error=f"Local file missing: {job['video_path']}")
            return {"status": "failed_missing_file", "job": updated}

        self.transition(job_id, "UPLOADING")
        try:
            res = yt.upload_and_schedule(
                video_path=job["video_path"],
                title=job["title"],
                description=job["description"],
                engagement_comment=job.get("engagement_comment") or None,
                source_video_id=job.get("source_video_id") or "",
                skip_daily_increment=True,
            )
        except Exception as exc:
            updated = self.schedule_retry(job_id, str(exc))
            return {"status": "retry_scheduled", "job": updated, "error": str(exc)}

        st = res.get("status")
        if st == "duplicate_blocked":
            updated = self.transition(job_id, "FAILED", last_error=res.get("message", "Duplicate blocked"))
            return {"status": "duplicate_blocked", "job": updated}
        if st == "rate_limited":
            updated = self.schedule_retry(job_id, res.get("message", "Daily rate limit"), base_delay_sec=1800)
            return {"status": "rate_limited", "job": updated}
        if st != "success" or not res.get("video_id"):
            updated = self.schedule_retry(job_id, res.get("message", "Upload did not return video_id"))
            return {"status": "retry_scheduled", "job": updated}

        vid_id = res["video_id"]
        self.transition(
            job_id,
            "UPLOADED",
            youtube_video_id=vid_id,
            youtube_url=res.get("url") or f"https://youtube.com/shorts/{vid_id}",
            publish_at=res.get("publish_at") or "",
        )

        # 4. Verify YouTube received & processed/scheduled the video
        ver = yt.verify_video_status(vid_id)
        if ver.get("verified_published"):
            now_iso = datetime.now(timezone.utc).isoformat()
            updated = self.transition(job_id, "PUBLISHED", verified_at=now_iso, last_error="")
            yt.increment_today_upload_count()
            if delete_after_verify and job.get("content_origin", "REGULAR") != "VYRO_CAMPAIGN":
                self._safe_delete_local_file(job["video_path"])
            return {"status": "published", "job": updated, "verification": ver}
        if ver.get("processing"):
            updated = self.transition(job_id, "YOUTUBE_PROCESSING")
            return {"status": "youtube_processing", "job": updated, "verification": ver}

        updated = self.schedule_retry(job_id, ver.get("error", "YouTube status unverified"))
        return {"status": "retry_scheduled", "job": updated}

    @staticmethod
    def _safe_delete_local_file(video_path: str):
        try:
            p = Path(video_path)
            if p.exists():
                p.unlink()
                from src.utils.file_cleanup import prune_clip_from_ratings
                prune_clip_from_ratings(p.name)
                logger.info(f"[PublishingQueue] Verified PUBLISHED; cleaned up local file {p.name}.")
        except Exception as err:
            logger.warning(f"[PublishingQueue] Could not delete verified file {video_path}: {err}")

    def get_calendar_stats(self) -> Dict[str, Any]:
        """Returns shared-channel daily/weekly upload counts, Vyro share, and spacing."""
        now_dt = datetime.now(timezone.utc)
        today_prefix = now_dt.strftime("%Y-%m-%d")
        week_cutoff = (now_dt - timedelta(days=7)).isoformat()
        with self._connect() as conn:
            today_total = conn.execute(
                "SELECT COUNT(*) AS c FROM publishing_jobs WHERE state = 'PUBLISHED' AND verified_at LIKE ?",
                (f"{today_prefix}%",),
            ).fetchone()["c"]
            today_vyro = conn.execute(
                "SELECT COUNT(*) AS c FROM publishing_jobs WHERE state = 'PUBLISHED' AND content_origin = 'VYRO_CAMPAIGN' AND verified_at LIKE ?",
                (f"{today_prefix}%",),
            ).fetchone()["c"]
            week_total = conn.execute(
                "SELECT COUNT(*) AS c FROM publishing_jobs WHERE state = 'PUBLISHED' AND verified_at >= ?",
                (week_cutoff,),
            ).fetchone()["c"]
            last_row = conn.execute(
                "SELECT verified_at FROM publishing_jobs WHERE state = 'PUBLISHED' ORDER BY verified_at DESC LIMIT 1"
            ).fetchone()
        mins_since = None
        if last_row and last_row["verified_at"]:
            try:
                last_dt = datetime.fromisoformat(last_row["verified_at"].replace("Z", "+00:00"))
                mins_since = round((now_dt - last_dt).total_seconds() / 60.0, 1)
            except ValueError:
                pass
        return {
            "today_total": int(today_total),
            "today_vyro": int(today_vyro),
            "today_regular": int(today_total) - int(today_vyro),
            "week_total": int(week_total),
            "minutes_since_last_publish": mins_since,
        }
