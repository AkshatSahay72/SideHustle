"""Isolated SQLite database for the Autonomous Vyro Pipeline.

Stores campaigns, historical campaign snapshots, 17-state persistent clip/submission
jobs, independent per-campaign earnings, payout records, connected Vyro social accounts,
and explicit user authorization records. Never mixes with personal channel growth_intelligence.db.
"""

import hashlib
import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.utils.config import LOGS_DIR

VYRO_DB_PATH = LOGS_DIR / "vyro_pipeline.db"

VYRO_STATES = (
    "DISCOVERED",
    "RESEARCHED",
    "ELIGIBILITY_VERIFIED",
    "AUTHORIZED",
    "SELECTED",
    "SOURCE_READY",
    "CLIP_GENERATED",
    "QUALITY_CHECKED",
    "COMPLIANCE_CHECKED",
    "READY_TO_PUBLISH",
    "PUBLISHED",
    "SUBMITTED",
    "UNDER_REVIEW",
    "APPROVED",
    "REJECTED",
    "PERFORMANCE_TRACKING",
    "EARNINGS_VERIFIED",
    "PAYOUT_RECORDED",
    "PAUSED_APPROVAL",
    "RETRY_WAIT",
    "FAILED",
)


class VyroDatabase:
    """SQLite persistence layer for the Vyro autonomous pipeline."""

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = Path(db_path or VYRO_DB_PATH)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self):
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS vyro_campaigns (
                    campaign_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    brand_name TEXT DEFAULT '',
                    campaign_type TEXT NOT NULL DEFAULT 'standard',
                    brief_text TEXT DEFAULT '',
                    brief_hash TEXT DEFAULT '',
                    cpm_usd REAL DEFAULT 0.0,
                    total_budget_usd REAL DEFAULT 0.0,
                    remaining_budget_usd REAL DEFAULT 0.0,
                    max_payout_per_clip_usd REAL DEFAULT 1000.0,
                    min_views INTEGER DEFAULT 5000,
                    deadline_at TEXT DEFAULT '',
                    platforms_json TEXT DEFAULT '[]',
                    source_urls_json TEXT DEFAULT '[]',
                    content_requirements_json TEXT DEFAULT '{}',
                    disclosures_required_json TEXT DEFAULT '[]',
                    license_terms TEXT DEFAULT '',
                    unusual_license_flag INTEGER DEFAULT 0,
                    eligibility_status TEXT DEFAULT 'unknown',
                    authorization_status TEXT DEFAULT 'pending',
                    authorized_at TEXT DEFAULT '',
                    opportunity_score REAL DEFAULT 0.0,
                    expected_earnings_per_hour REAL DEFAULT 0.0,
                    status TEXT NOT NULL DEFAULT 'active',
                    discovery_source TEXT DEFAULT 'assisted_import',
                    first_seen_at TEXT NOT NULL,
                    last_checked_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS vyro_campaign_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    campaign_id TEXT NOT NULL,
                    remaining_budget_usd REAL DEFAULT 0.0,
                    cpm_usd REAL DEFAULT 0.0,
                    brief_hash TEXT DEFAULT '',
                    status TEXT NOT NULL,
                    change_summary TEXT DEFAULT '',
                    snapshot_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS vyro_jobs (
                    job_id TEXT PRIMARY KEY,
                    campaign_id TEXT NOT NULL,
                    platform TEXT DEFAULT 'youtube_shorts',
                    account_identity TEXT DEFAULT '',
                    source_url TEXT DEFAULT '',
                    clip_path TEXT DEFAULT '',
                    source_preserved_path TEXT DEFAULT '',
                    file_hash TEXT DEFAULT '',
                    title TEXT DEFAULT '',
                    caption_text TEXT DEFAULT '',
                    hook_type TEXT DEFAULT '',
                    clip_duration_sec REAL DEFAULT 0.0,
                    production_seconds REAL DEFAULT 0.0,
                    state TEXT NOT NULL DEFAULT 'DISCOVERED',
                    compliance_report_json TEXT DEFAULT '{}',
                    published_url TEXT DEFAULT '',
                    platform_post_id TEXT DEFAULT '',
                    published_at TEXT DEFAULT '',
                    submission_id TEXT DEFAULT '',
                    submission_status TEXT DEFAULT '',
                    rejection_reason TEXT DEFAULT '',
                    retry_count INTEGER DEFAULT 0,
                    max_retries INTEGER DEFAULT 4,
                    next_retry_at TEXT DEFAULT '',
                    last_error TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_vyro_jobs_state ON vyro_jobs(state, next_retry_at);
                CREATE INDEX IF NOT EXISTS idx_vyro_jobs_hash ON vyro_jobs(file_hash);

                CREATE TABLE IF NOT EXISTS vyro_earnings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    campaign_id TEXT NOT NULL,
                    job_id TEXT NOT NULL,
                    submission_id TEXT DEFAULT '',
                    video_id TEXT DEFAULT '',
                    social_platform TEXT DEFAULT '',
                    published_url TEXT DEFAULT '',
                    publication_time TEXT DEFAULT '',
                    verified_views INTEGER DEFAULT 0,
                    min_view_threshold INTEGER DEFAULT 5000,
                    campaign_rate_cpm REAL DEFAULT 0.0,
                    remaining_budget_usd REAL DEFAULT 0.0,
                    approval_status TEXT DEFAULT 'pending',
                    pending_earnings_usd REAL DEFAULT 0.0,
                    approved_earnings_usd REAL DEFAULT 0.0,
                    available_balance_usd REAL DEFAULT 0.0,
                    actual_payout_usd REAL DEFAULT 0.0,
                    payment_date TEXT DEFAULT '',
                    currency TEXT DEFAULT 'USD',
                    recorded_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS vyro_payouts (
                    payout_id TEXT PRIMARY KEY,
                    provider TEXT DEFAULT 'whop',
                    amount_usd REAL NOT NULL,
                    currency TEXT DEFAULT 'USD',
                    status TEXT NOT NULL DEFAULT 'requested',
                    authorized_by_user INTEGER DEFAULT 0,
                    notes TEXT DEFAULT '',
                    requested_at TEXT NOT NULL,
                    completed_at TEXT DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS vyro_accounts (
                    account_id TEXT PRIMARY KEY,
                    platform TEXT NOT NULL,
                    handle TEXT NOT NULL,
                    region TEXT DEFAULT 'IN',
                    is_business_account INTEGER DEFAULT 1,
                    authorized INTEGER DEFAULT 0,
                    daily_post_cap INTEGER DEFAULT 5,
                    token_path TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS vyro_authorizations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    auth_type TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    details_json TEXT DEFAULT '{}',
                    authorized_by_user INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                );
                """
            )

    @staticmethod
    def compute_file_hash(file_path: str) -> str:
        p = Path(file_path)
        if not p.exists() or not p.is_file():
            return ""
        h = hashlib.sha256()
        with open(p, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()

    def upsert_campaign(self, data: Dict[str, Any]) -> Dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        cid = str(data.get("campaign_id") or f"vyro_{uuid.uuid4().hex[:10]}")
        brief_text = str(data.get("brief_text") or "")
        brief_hash = hashlib.sha256(brief_text.encode("utf-8")).hexdigest()[:16]
        platforms_json = json.dumps(data.get("platforms") or [], ensure_ascii=False)
        source_urls_json = json.dumps(data.get("source_urls") or [], ensure_ascii=False)
        reqs_json = json.dumps(data.get("content_requirements") or {}, ensure_ascii=False)
        disclosures_json = json.dumps(data.get("disclosures_required") or ["#ad"], ensure_ascii=False)
        license_terms = str(data.get("license_terms") or "")
        unusual = int(bool(data.get("unusual_license_flag", False)))
        for kw in ("perpetual", "irrevocable", "unlimited usage", "worldwide transfer"):
            if kw in license_terms.lower() or kw in brief_text.lower():
                unusual = 1

        with self._connect() as conn:
            existing = conn.execute("SELECT * FROM vyro_campaigns WHERE campaign_id = ?", (cid,)).fetchone()
            changes = []
            if existing:
                if existing["brief_hash"] != brief_hash:
                    changes.append("brief_changed")
                if abs(float(existing["remaining_budget_usd"]) - float(data.get("remaining_budget_usd", existing["remaining_budget_usd"]))) > 0.01:
                    changes.append("budget_changed")
                if existing["status"] != data.get("status", existing["status"]):
                    changes.append(f"status:{existing['status']}->{data.get('status')}")

                conn.execute(
                    """
                    UPDATE vyro_campaigns SET
                        title=?, brand_name=?, campaign_type=?, brief_text=?, brief_hash=?,
                        cpm_usd=?, total_budget_usd=?, remaining_budget_usd=?, max_payout_per_clip_usd=?,
                        min_views=?, deadline_at=?, platforms_json=?, source_urls_json=?,
                        content_requirements_json=?, disclosures_required_json=?, license_terms=?,
                        unusual_license_flag=?, status=?, discovery_source=?, last_checked_at=?
                    WHERE campaign_id=?
                    """,
                    (
                        data.get("title", existing["title"]),
                        data.get("brand_name", existing["brand_name"]),
                        data.get("campaign_type", existing["campaign_type"]),
                        brief_text or existing["brief_text"],
                        brief_hash if brief_text else existing["brief_hash"],
                        float(data.get("cpm_usd", existing["cpm_usd"])),
                        float(data.get("total_budget_usd", existing["total_budget_usd"])),
                        float(data.get("remaining_budget_usd", existing["remaining_budget_usd"])),
                        float(data.get("max_payout_per_clip_usd", existing["max_payout_per_clip_usd"])),
                        int(data.get("min_views", existing["min_views"])),
                        str(data.get("deadline_at", existing["deadline_at"])),
                        platforms_json if "platforms" in data else existing["platforms_json"],
                        source_urls_json if "source_urls" in data else existing["source_urls_json"],
                        reqs_json if "content_requirements" in data else existing["content_requirements_json"],
                        disclosures_json if "disclosures_required" in data else existing["disclosures_required_json"],
                        license_terms or existing["license_terms"],
                        max(unusual, int(existing["unusual_license_flag"])),
                        data.get("status", existing["status"]),
                        data.get("discovery_source", existing["discovery_source"]),
                        now,
                        cid,
                    ),
                )
            else:
                changes.append("discovered")
                conn.execute(
                    """
                    INSERT INTO vyro_campaigns (
                        campaign_id, title, brand_name, campaign_type, brief_text, brief_hash,
                        cpm_usd, total_budget_usd, remaining_budget_usd, max_payout_per_clip_usd,
                        min_views, deadline_at, platforms_json, source_urls_json,
                        content_requirements_json, disclosures_required_json, license_terms,
                        unusual_license_flag, eligibility_status, authorization_status,
                        status, discovery_source, first_seen_at, last_checked_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        cid,
                        data.get("title", "Untitled Campaign"),
                        data.get("brand_name", ""),
                        data.get("campaign_type", "standard"),
                        brief_text,
                        brief_hash,
                        float(data.get("cpm_usd", 0.0)),
                        float(data.get("total_budget_usd", 0.0)),
                        float(data.get("remaining_budget_usd", data.get("total_budget_usd", 0.0))),
                        float(data.get("max_payout_per_clip_usd", 1000.0)),
                        int(data.get("min_views", 5000)),
                        str(data.get("deadline_at", "")),
                        platforms_json,
                        source_urls_json,
                        reqs_json,
                        disclosures_json,
                        license_terms,
                        unusual,
                        data.get("eligibility_status", "unknown"),
                        data.get("authorization_status", "pending"),
                        data.get("status", "active"),
                        data.get("discovery_source", "assisted_import"),
                        now,
                        now,
                    ),
                )

            if changes:
                conn.execute(
                    """
                    INSERT INTO vyro_campaign_snapshots (
                        campaign_id, remaining_budget_usd, cpm_usd, brief_hash, status, change_summary, snapshot_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        cid,
                        float(data.get("remaining_budget_usd", data.get("total_budget_usd", 0.0))),
                        float(data.get("cpm_usd", 0.0)),
                        brief_hash,
                        data.get("status", "active"),
                        ",".join(changes),
                        now,
                    ),
                )
        row = self.get_campaign(cid)
        if row:
            row["changes"] = changes
        return row or {"campaign_id": cid, "changes": changes}

    def get_campaign(self, campaign_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            r = conn.execute("SELECT * FROM vyro_campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone()
            return self._row_to_campaign(r) if r else None

    def list_campaigns(self, status: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM vyro_campaigns WHERE status = ? ORDER BY opportunity_score DESC, last_checked_at DESC LIMIT ?",
                    (status, int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM vyro_campaigns ORDER BY status ASC, opportunity_score DESC, last_checked_at DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
            return [self._row_to_campaign(r) for r in rows]

    @staticmethod
    def _row_to_campaign(r: sqlite3.Row) -> Dict[str, Any]:
        d = dict(r)
        d["platforms"] = json.loads(d.pop("platforms_json", "[]") or "[]")
        d["source_urls"] = json.loads(d.pop("source_urls_json", "[]") or "[]")
        d["content_requirements"] = json.loads(d.pop("content_requirements_json", "{}") or "{}")
        d["disclosures_required"] = json.loads(d.pop("disclosures_required_json", "[]") or "[]")
        d["unusual_license_flag"] = bool(d.get("unusual_license_flag"))
        return d

    def update_campaign_evaluation(
        self,
        campaign_id: str,
        *,
        eligibility_status: str,
        opportunity_score: float,
        expected_earnings_per_hour: float,
    ):
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE vyro_campaigns
                SET eligibility_status=?, opportunity_score=?, expected_earnings_per_hour=?, last_checked_at=?
                WHERE campaign_id=?
                """,
                (eligibility_status, float(opportunity_score), float(expected_earnings_per_hour), now, campaign_id),
            )

    def authorize_campaign(self, campaign_id: str, authorized: bool = True, notes: str = "") -> Optional[Dict[str, Any]]:
        now = datetime.now(timezone.utc).isoformat()
        status = "authorized" if authorized else "rejected"
        with self._connect() as conn:
            conn.execute(
                "UPDATE vyro_campaigns SET authorization_status=?, authorized_at=?, last_checked_at=? WHERE campaign_id=?",
                (status, now if authorized else "", now, campaign_id),
            )
            conn.execute(
                "INSERT INTO vyro_authorizations (auth_type, target_id, details_json, authorized_by_user, created_at) VALUES (?, ?, ?, ?, ?)",
                ("campaign_participation", campaign_id, json.dumps({"authorized": authorized, "notes": notes}), int(authorized), now),
            )
        return self.get_campaign(campaign_id)

    # --- Jobs State Machine ---
    def create_job(
        self,
        *,
        campaign_id: str,
        platform: str = "youtube_shorts",
        account_identity: str = "",
        source_url: str = "",
        title: str = "",
        initial_state: str = "DISCOVERED",
    ) -> Dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        job_id = f"vjob_{uuid.uuid4().hex[:12]}"
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO vyro_jobs (
                    job_id, campaign_id, platform, account_identity, source_url, title, state, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (job_id, campaign_id, platform, account_identity, source_url, title, initial_state, now, now),
            )
        return self.get_job(job_id) or {"job_id": job_id}

    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            r = conn.execute("SELECT * FROM vyro_jobs WHERE job_id = ?", (job_id,)).fetchone()
            if not r:
                return None
            d = dict(r)
            d["compliance_report"] = json.loads(d.pop("compliance_report_json", "{}") or "{}")
            return d

    def list_jobs(self, campaign_id: Optional[str] = None, state: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        clauses, params = [], []
        if campaign_id:
            clauses.append("campaign_id = ?")
            params.append(campaign_id)
        if state:
            clauses.append("state = ?")
            params.append(state)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(int(limit))
        with self._connect() as conn:
            rows = conn.execute(f"SELECT * FROM vyro_jobs {where} ORDER BY updated_at DESC LIMIT ?", params).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["compliance_report"] = json.loads(d.pop("compliance_report_json", "{}") or "{}")
                out.append(d)
            return out

    def transition_job(self, job_id: str, new_state: str, **fields: Any) -> Optional[Dict[str, Any]]:
        if new_state not in VYRO_STATES:
            raise ValueError(f"Invalid Vyro job state: {new_state}")
        now = datetime.now(timezone.utc).isoformat()
        allowed = {
            "platform", "account_identity", "source_url", "clip_path", "source_preserved_path",
            "file_hash", "title", "caption_text", "hook_type", "clip_duration_sec",
            "production_seconds", "compliance_report_json", "published_url", "platform_post_id",
            "published_at", "submission_id", "submission_status", "rejection_reason",
            "retry_count", "max_retries", "next_retry_at", "last_error",
        }
        sets = ["state = ?", "updated_at = ?"]
        vals: List[Any] = [new_state, now]
        for k, v in fields.items():
            if k == "compliance_report":
                sets.append("compliance_report_json = ?")
                vals.append(json.dumps(v, ensure_ascii=False))
            elif k in allowed:
                sets.append(f"{k} = ?")
                vals.append(v)
        vals.append(job_id)
        with self._connect() as conn:
            conn.execute(f"UPDATE vyro_jobs SET {', '.join(sets)} WHERE job_id = ?", vals)
        return self.get_job(job_id)

    def schedule_job_retry(self, job_id: str, error_msg: str) -> Dict[str, Any]:
        job = self.get_job(job_id)
        if not job:
            return {"error": "Job not found"}
        retries = int(job.get("retry_count", 0)) + 1
        max_r = int(job.get("max_retries", 4))
        if retries > max_r:
            return self.transition_job(job_id, "FAILED", retry_count=retries, last_error=error_msg[:400]) or {}
        backoff_sec = min(3600, 60 * (2 ** (retries - 1)))
        next_at = (datetime.now(timezone.utc) + timedelta(seconds=backoff_sec)).isoformat()
        return self.transition_job(job_id, "RETRY_WAIT", retry_count=retries, next_retry_at=next_at, last_error=error_msg[:400]) or {}

    def recover_interrupted_jobs(self) -> int:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            rows = conn.execute("SELECT job_id FROM vyro_jobs WHERE state IN ('SOURCE_READY', 'READY_TO_PUBLISH')").fetchall()
            for r in rows:
                conn.execute("UPDATE vyro_jobs SET next_retry_at = ?, updated_at = ? WHERE job_id = ?", (now, now, r["job_id"]))
            return len(rows)

    def count_posts_last_24h(self, account_identity: str, campaign_id: str) -> int:
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS cnt FROM vyro_jobs
                WHERE account_identity = ? AND campaign_id = ?
                  AND state IN ('PUBLISHED', 'SUBMITTED', 'UNDER_REVIEW', 'APPROVED', 'PERFORMANCE_TRACKING', 'EARNINGS_VERIFIED', 'PAYOUT_RECORDED')
                  AND published_at >= ?
                """,
                (account_identity, campaign_id, cutoff),
            ).fetchone()
            return int(row["cnt"]) if row else 0

    def is_duplicate_file_hash(self, file_hash: str, exclude_job_id: str = "") -> bool:
        if not file_hash:
            return False
        with self._connect() as conn:
            row = conn.execute(
                "SELECT job_id FROM vyro_jobs WHERE file_hash = ? AND job_id != ? AND state NOT IN ('FAILED', 'REJECTED') LIMIT 1",
                (file_hash, exclude_job_id),
            ).fetchone()
            return row is not None

    # --- Accounts & Authorizations ---
    def register_account(
        self,
        *,
        platform: str,
        handle: str,
        region: str = "IN",
        is_business_account: bool = True,
        authorized: bool = False,
        token_path: str = "",
    ) -> Dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        aid = f"vacc_{platform}_{handle.strip('@').lower()}"
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO vyro_accounts (
                    account_id, platform, handle, region, is_business_account, authorized, token_path, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, COALESCE((SELECT created_at FROM vyro_accounts WHERE account_id=?), ?), ?)
                """,
                (aid, platform, handle, region.upper(), int(is_business_account), int(authorized), token_path, aid, now, now),
            )
            if authorized:
                conn.execute(
                    "INSERT INTO vyro_authorizations (auth_type, target_id, details_json, authorized_by_user, created_at) VALUES (?, ?, ?, 1, ?)",
                    ("social_account_connect", aid, json.dumps({"platform": platform, "handle": handle}), now),
                )
        return self.get_account(aid) or {"account_id": aid}

    def get_account(self, account_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            r = conn.execute("SELECT * FROM vyro_accounts WHERE account_id = ?", (account_id,)).fetchone()
            return dict(r) if r else None

    def list_accounts(self, platform: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            if platform:
                rows = conn.execute("SELECT * FROM vyro_accounts WHERE platform = ? ORDER BY authorized DESC", (platform,)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM vyro_accounts ORDER BY platform ASC, authorized DESC").fetchall()
            return [dict(r) for r in rows]

    # --- Earnings & Payouts ---
    def record_earnings(self, data: Dict[str, Any]) -> Dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        job_id = str(data["job_id"])
        with self._connect() as conn:
            existing = conn.execute("SELECT id FROM vyro_earnings WHERE job_id = ?", (job_id,)).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE vyro_earnings SET
                        verified_views=?, remaining_budget_usd=?, approval_status=?,
                        pending_earnings_usd=?, approved_earnings_usd=?, available_balance_usd=?,
                        actual_payout_usd=?, payment_date=?, updated_at=?
                    WHERE job_id=?
                    """,
                    (
                        int(data.get("verified_views", 0)),
                        float(data.get("remaining_budget_usd", 0.0)),
                        data.get("approval_status", "pending"),
                        float(data.get("pending_earnings_usd", 0.0)),
                        float(data.get("approved_earnings_usd", 0.0)),
                        float(data.get("available_balance_usd", 0.0)),
                        float(data.get("actual_payout_usd", 0.0)),
                        str(data.get("payment_date", "")),
                        now,
                        job_id,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO vyro_earnings (
                        campaign_id, job_id, submission_id, video_id, social_platform, published_url,
                        publication_time, verified_views, min_view_threshold, campaign_rate_cpm,
                        remaining_budget_usd, approval_status, pending_earnings_usd, approved_earnings_usd,
                        available_balance_usd, actual_payout_usd, payment_date, currency, recorded_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(data.get("campaign_id", "")),
                        job_id,
                        str(data.get("submission_id", "")),
                        str(data.get("video_id", "")),
                        str(data.get("social_platform", "")),
                        str(data.get("published_url", "")),
                        str(data.get("publication_time", "")),
                        int(data.get("verified_views", 0)),
                        int(data.get("min_view_threshold", 5000)),
                        float(data.get("campaign_rate_cpm", 0.0)),
                        float(data.get("remaining_budget_usd", 0.0)),
                        data.get("approval_status", "pending"),
                        float(data.get("pending_earnings_usd", 0.0)),
                        float(data.get("approved_earnings_usd", 0.0)),
                        float(data.get("available_balance_usd", 0.0)),
                        float(data.get("actual_payout_usd", 0.0)),
                        str(data.get("payment_date", "")),
                        data.get("currency", "USD"),
                        now,
                        now,
                    ),
                )
        return self.get_earnings_summary()

    def record_payout(self, amount_usd: float, provider: str = "whop", authorized_by_user: bool = False, notes: str = "") -> Dict[str, Any]:
        if not authorized_by_user:
            raise PermissionError("Manual user authorization is required before initiating any Vyro/Whop payout.")
        now = datetime.now(timezone.utc).isoformat()
        pid = f"vpayout_{uuid.uuid4().hex[:10]}"
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO vyro_payouts (payout_id, provider, amount_usd, currency, status, authorized_by_user, notes, requested_at)
                VALUES (?, ?, ?, 'USD', 'requested', 1, ?, ?)
                """,
                (pid, provider, float(amount_usd), notes, now),
            )
            conn.execute(
                "INSERT INTO vyro_authorizations (auth_type, target_id, details_json, authorized_by_user, created_at) VALUES (?, ?, ?, 1, ?)",
                ("payout_withdrawal", pid, json.dumps({"amount_usd": amount_usd, "provider": provider}), now),
            )
        return {"payout_id": pid, "amount_usd": float(amount_usd), "provider": provider, "status": "requested", "requested_at": now}

    def get_earnings_summary(self) -> Dict[str, Any]:
        with self._connect() as conn:
            agg = conn.execute(
                """
                SELECT
                    COUNT(*) AS tracked_submissions,
                    COALESCE(SUM(verified_views), 0) AS total_verified_views,
                    COALESCE(SUM(pending_earnings_usd), 0.0) AS pending_earnings_usd,
                    COALESCE(SUM(approved_earnings_usd), 0.0) AS approved_earnings_usd,
                    COALESCE(SUM(available_balance_usd), 0.0) AS available_balance_usd,
                    COALESCE(SUM(actual_payout_usd), 0.0) AS actual_payout_usd
                FROM vyro_earnings
                """
            ).fetchone()
            rows = conn.execute("SELECT * FROM vyro_earnings ORDER BY updated_at DESC LIMIT 30").fetchall()
            payouts = conn.execute("SELECT * FROM vyro_payouts ORDER BY requested_at DESC LIMIT 20").fetchall()
        return {
            "tracked_submissions": int(agg["tracked_submissions"]) if agg else 0,
            "total_verified_views": int(agg["total_verified_views"]) if agg else 0,
            "pending_earnings_usd": round(float(agg["pending_earnings_usd"] or 0.0), 2) if agg else 0.0,
            "approved_earnings_usd": round(float(agg["approved_earnings_usd"] or 0.0), 2) if agg else 0.0,
            "available_balance_usd": round(float(agg["available_balance_usd"] or 0.0), 2) if agg else 0.0,
            "actual_payout_usd": round(float(agg["actual_payout_usd"] or 0.0), 2) if agg else 0.0,
            "currency": "USD",
            "records": [dict(r) for r in rows],
            "payouts": [dict(p) for p in payouts],
        }
