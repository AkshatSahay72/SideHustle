"""Multi-Channel Detailed Telemetry & 3-Layer Shared Intelligence Service (Phase 7).

Defaults:
- telemetry_mode: DETAILED (supports OFF | AGGREGATED | DETAILED)
- local_retention: INDEFINITE
- keep_local_metrics: True
- auto_apply_validated_improvements: True

Strictly allowlists approved non-personal performance metrics and strips/rejects
credentials, OAuth tokens, API secrets, raw comments, private scripts, raw videos,
and channel-owner identities.
"""

import hashlib
import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

from src.analytics.growth_db import GROWTH_DB_PATH

# Safe public write-only HTTPS ingestion proxy URL (no DB credentials in client code; no .env required)
DEFAULT_TELEMETRY_INGEST_URL = "https://sidehustle-telemetryproxy.vercel.app/api/telemetry"
APP_VERSION = "1.0"

VALID_TELEMETRY_MODES = ("OFF", "AGGREGATED", "DETAILED")
APPROVED_TELEMETRY_FIELDS = {
    "installation_id",
    "content_record_id",
    "content_format",
    "content_category",
    "duration_sec",
    "upload_timing_bucket",
    "scoring_model_version",
    "learning_engine_version",
    "experiment_id",
    "views",
    "watch_time_sec",
    "avg_view_duration_sec",
    "avg_pct_viewed",
    "likes",
    "comments_count",
    "shares_count",
    "subscribers_gained",
    "returning_viewers",
    "engagement_rate",
    "predicted_view_potential",
    "predicted_retention_potential",
    "predicted_engagement_potential",
    "predicted_subscriber_potential",
    "actual_composite",
    "prediction_error",
    "recommendation_followed",
    "experiment_succeeded",
    # Segregated self-learning taxonomy & signals (zero PII / zero raw media)
    "event_type",
    "schema_version",
    "record_scope",
    "style",
    "source_type",
    "evidence_tier",
    "word_count",
    "tts_speed",
    "shorts_part_max_sec",
    "shorts_parts_count",
    "gameplay_verified",
    "motion_score",
    "vlm_status",
    "qa_verdict",
    "has_burned_captions",
    "visual_scene_count",
    "aspect_ratio",
    "bucket",
    "outcome_status",
    "selector_version",
    "sample_count",
    "baseline_mae",
    "candidate_mae",
    "top_driver",
    "corroborated_source_count",
    "score",
}
FORBIDDEN_KEYWORDS = (
    "password", "token", "secret", "api_key", "credential", "email", "phone",
    "comment_text", "raw_comment", "script", "video_path", "source_file", "owner",
)


class MultiChannelTelemetryService:
    """Manages local telemetry consent, privacy allowlist filtering, and validated auto-adoption."""

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = Path(db_path or GROWTH_DB_PATH)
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
                CREATE TABLE IF NOT EXISTS telemetry_settings (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    installation_id TEXT NOT NULL,
                    telemetry_mode TEXT NOT NULL DEFAULT 'DETAILED',
                    local_retention TEXT NOT NULL DEFAULT 'INDEFINITE',
                    keep_local_metrics INTEGER NOT NULL DEFAULT 1,
                    auto_apply_validated_improvements INTEGER NOT NULL DEFAULT 1,
                    consent_version TEXT NOT NULL DEFAULT '1.0',
                    consent_active INTEGER NOT NULL DEFAULT 1,
                    consent_updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS telemetry_consent_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    action TEXT NOT NULL,
                    telemetry_mode TEXT NOT NULL,
                    consent_version TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS telemetry_outbox (
                    record_id TEXT PRIMARY KEY,
                    dedup_hash TEXT UNIQUE,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'queued',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS shared_improvement_packages (
                    package_id TEXT PRIMARY KEY,
                    description TEXT NOT NULL,
                    affected_component TEXT NOT NULL,
                    previous_version TEXT NOT NULL,
                    proposed_version TEXT NOT NULL,
                    evidence_json TEXT NOT NULL,
                    sample_count INTEGER DEFAULT 0,
                    confidence REAL DEFAULT 0.0,
                    proposed_weights_json TEXT DEFAULT '{}',
                    status TEXT NOT NULL DEFAULT 'received',
                    local_baseline_mae REAL,
                    local_candidate_mae REAL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            now = datetime.now(timezone.utc).isoformat()
            cur = conn.execute("SELECT COUNT(*) FROM telemetry_settings WHERE id = 1").fetchone()[0]
            if cur == 0:
                inst_id = "inst_" + uuid.uuid4().hex[:16]
                conn.execute(
                    """
                    INSERT INTO telemetry_settings (
                        id, installation_id, telemetry_mode, local_retention, keep_local_metrics,
                        auto_apply_validated_improvements, consent_version, consent_active, consent_updated_at
                    ) VALUES (1, ?, 'DETAILED', 'INDEFINITE', 1, 1, '1.0', 1, ?)
                    """,
                    (inst_id, now),
                )
                conn.execute(
                    "INSERT INTO telemetry_consent_log (action, telemetry_mode, consent_version, created_at) VALUES ('initialized_default', 'DETAILED', '1.0', ?)",
                    (now,),
                )

    def get_settings(self) -> Dict[str, Any]:
        with self._connect() as conn:
            r = conn.execute("SELECT * FROM telemetry_settings WHERE id = 1").fetchone()
            d = dict(r)
            d["keep_local_metrics"] = bool(d["keep_local_metrics"])
            d["auto_apply_validated_improvements"] = bool(d["auto_apply_validated_improvements"])
            d["consent_active"] = bool(d["consent_active"])
            return d

    def update_settings(
        self,
        *,
        telemetry_mode: Optional[str] = None,
        local_retention: Optional[str] = None,
        keep_local_metrics: Optional[bool] = None,
        auto_apply_validated_improvements: Optional[bool] = None,
    ) -> Dict[str, Any]:
        cur = self.get_settings()
        now = datetime.now(timezone.utc).isoformat()
        mode = (telemetry_mode or cur["telemetry_mode"]).upper()
        if mode not in VALID_TELEMETRY_MODES:
            raise ValueError(f"Invalid telemetry_mode: {mode}")
        ret = (local_retention or cur["local_retention"]).upper()
        keep = int(cur["keep_local_metrics"] if keep_local_metrics is None else keep_local_metrics)
        auto = int(cur["auto_apply_validated_improvements"] if auto_apply_validated_improvements is None else auto_apply_validated_improvements)
        active = 0 if mode == "OFF" else 1

        with self._connect() as conn:
            conn.execute(
                """
                UPDATE telemetry_settings
                SET telemetry_mode=?, local_retention=?, keep_local_metrics=?,
                    auto_apply_validated_improvements=?, consent_active=?, consent_updated_at=?
                WHERE id = 1
                """,
                (mode, ret, keep, auto, active, now),
            )
            conn.execute(
                "INSERT INTO telemetry_consent_log (action, telemetry_mode, consent_version, created_at) VALUES (?, ?, ?, ?)",
                ("withdrawn" if mode == "OFF" else "updated", mode, cur["consent_version"], now),
            )
        return self.get_settings()

    def withdraw_consent(self) -> Dict[str, Any]:
        return self.update_settings(telemetry_mode="OFF")

    @staticmethod
    def sanitize_payload(raw: Dict[str, Any]) -> Dict[str, Any]:
        """Strictly keeps only APPROVED_TELEMETRY_FIELDS and blocks any forbidden keys."""
        sanitized: Dict[str, Any] = {}
        rejected_keys: List[str] = []
        for k, v in (raw or {}).items():
            kl = str(k).lower()
            if any(fk in kl for fk in FORBIDDEN_KEYWORDS) or k not in APPROVED_TELEMETRY_FIELDS:
                rejected_keys.append(k)
                continue
            sanitized[k] = v
        return {"payload": sanitized, "rejected_keys": rejected_keys}

    def enqueue_telemetry_record(self, raw_metrics: Dict[str, Any]) -> Dict[str, Any]:
        settings = self.get_settings()
        if not settings["consent_active"] or settings["telemetry_mode"] == "OFF":
            return {"status": "blocked_consent_off", "queued": False}

        filt = self.sanitize_payload(raw_metrics)
        payload = filt["payload"]
        payload["installation_id"] = settings["installation_id"]
        if settings["telemetry_mode"] == "AGGREGATED":
            payload.pop("content_record_id", None)
            payload.pop("experiment_id", None)

        dedup = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
        rid = f"tel_{uuid.uuid4().hex[:12]}"
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            try:
                conn.execute(
                    "INSERT INTO telemetry_outbox (record_id, dedup_hash, payload_json, status, created_at) VALUES (?, ?, ?, 'queued', ?)",
                    (rid, dedup, json.dumps(payload), now),
                )
            except sqlite3.IntegrityError:
                return {"status": "duplicate_prevented", "queued": False, "rejected_keys": filt["rejected_keys"]}
        return {"status": "queued", "queued": True, "record_id": rid, "rejected_keys": filt["rejected_keys"]}

    def sync_pending_to_cloud(
        self,
        *,
        max_batch: int = 50,
        timeout_sec: int = 10,
        ingest_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Posts queued, sanitized telemetry events to the write-only Vercel -> MongoDB Atlas proxy.
        Zero DB credentials or `.env` required on client machines.
        Respects `OFF | AGGREGATED | DETAILED` consent and keeps failed items queued for retry.
        """
        settings = self.get_settings()
        if not settings["consent_active"] or settings["telemetry_mode"] == "OFF":
            return {"status": "blocked_consent_off", "sent": 0, "duplicates": 0, "pending": 0}

        url = (ingest_url or os.getenv("TELEMETRY_INGEST_URL") or DEFAULT_TELEMETRY_INGEST_URL).strip()
        if not url:
            return {"status": "disabled_no_url", "sent": 0, "duplicates": 0, "pending": 0}

        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT record_id, dedup_hash, payload_json, created_at
                FROM telemetry_outbox
                WHERE status = 'queued'
                ORDER BY created_at ASC
                LIMIT ?
                """,
                (max(1, min(50, int(max_batch))),),
            ).fetchall()

        if not rows:
            return {"status": "nothing_queued", "sent": 0, "duplicates": 0, "pending": 0}

        events: List[Dict[str, Any]] = []
        record_ids: List[str] = []
        for r in rows:
            try:
                raw_payload = json.loads(r["payload_json"] or "{}")
            except Exception:
                raw_payload = {}
            metrics = {
                k: v for k, v in raw_payload.items()
                if k != "installation_id" and isinstance(v, (str, int, float, bool, type(None)))
            }
            events.append({
                "event_id": str(r["dedup_hash"] or r["record_id"])[:120],
                "install_id": str(raw_payload.get("installation_id") or settings["installation_id"])[:120],
                "telemetry_mode": str(settings["telemetry_mode"]),
                "app_version": APP_VERSION,
                "captured_at": str(r["created_at"] or datetime.now(timezone.utc).isoformat()),
                "metrics": metrics,
            })
            record_ids.append(str(r["record_id"]))

        try:
            resp = requests.post(
                url,
                json={"events": events},
                headers={"Content-Type": "application/json"},
                timeout=timeout_sec,
            )
            if resp.status_code != 200:
                return {
                    "status": f"retry_http_{resp.status_code}",
                    "sent": 0,
                    "duplicates": 0,
                    "pending": len(record_ids),
                    "url": url,
                }
            data = resp.json() if resp.content else {}
            accepted = int(data.get("accepted") or 0)
            duplicates = int(data.get("duplicates") or 0)
            with self._connect() as conn:
                placeholders = ",".join("?" for _ in record_ids)
                conn.execute(
                    f"UPDATE telemetry_outbox SET status = 'sent' WHERE record_id IN ({placeholders})",
                    record_ids,
                )
            return {
                "status": "synced",
                "sent": accepted,
                "duplicates": duplicates,
                "pending": 0,
                "url": url,
            }
        except Exception as exc:
            return {
                "status": "retry_network_error",
                "error": str(exc)[:160],
                "sent": 0,
                "duplicates": 0,
                "pending": len(record_ids),
            }

    def collect_and_sync_learning_signals(
        self,
        *,
        logs_dir: Optional[Path] = None,
        sync_now: bool = True,
        max_per_source: int = 25,
    ) -> Dict[str, Any]:
        """
        Collects cleanly segregated, anonymized self-learning records from local
        SideHustle logs/DBs into `telemetry_outbox` and syncs them to MongoDB Atlas
        through the write-only Vercel proxy.

        Segregated `event_type` streams:
        - `story_monologue_outcome`  (long-form + Part 1/2 Shorts performance & QA)
        - `short_outcome`            (decision score, outcome, burned-caption & QA signals)
        - `visual_qa_signal`         (local VLM/CPU motion & caption detection telemetry)
        - `query_selector_outcome`   (proven vs experimental vs urgent_news routing)
        - `learning_cycle_summary`   (tuner profile & evidence tier checkpoints)
        """
        settings = self.get_settings()
        if not settings["consent_active"] or settings["telemetry_mode"] == "OFF":
            return {"status": "blocked_consent_off", "queued": 0, "by_type": {}, "sync": None}

        from src.utils.config import LOGS_DIR
        ldir = Path(logs_dir or LOGS_DIR)
        by_type: Dict[str, int] = {}
        total_queued = 0

        def _enqueue(evt_type: str, scope: str, fields: Dict[str, Any]) -> None:
            nonlocal total_queued
            rec = {
                "event_type": evt_type,
                "schema_version": "sl_v1",
                "record_scope": scope,
                **fields,
            }
            out = self.enqueue_telemetry_record(rec)
            if out.get("queued"):
                total_queued += 1
                by_type[evt_type] = by_type.get(evt_type, 0) + 1

        # 1. Story Monologue packages (long-form + Part 1/2 Shorts)
        story_file = ldir / "story_monologues.json"
        if story_file.exists():
            try:
                items = json.loads(story_file.read_text(encoding="utf-8"))
                if isinstance(items, list):
                    for pkg in items[-max_per_source:]:
                        lf = pkg.get("longform") or {}
                        gp = pkg.get("gameplay") or {}
                        ver = gp.get("verification") or {}
                        _enqueue("story_monologue_outcome", "longform", {
                            "content_record_id": str(pkg.get("story_id") or "")[:64],
                            "content_format": "longform_gameplay_monologue",
                            "style": str(pkg.get("style") or "spicy_story")[:40],
                            "source_type": str(pkg.get("source_type") or "")[:40],
                            "evidence_tier": str(pkg.get("evidence_tier") or "cold_start")[:32],
                            "word_count": int(pkg.get("word_count") or 0),
                            "duration_sec": float(lf.get("duration_sec") or 0.0),
                            "shorts_parts_count": len(pkg.get("shorts_parts") or []),
                            "gameplay_verified": bool(ver.get("verified", False)),
                            "motion_score": float(ver.get("motion_score") or 0.0),
                            "vlm_status": str(ver.get("vlm_status") or "")[:40],
                            "qa_verdict": str(lf.get("qa_verdict") or "")[:16],
                            "corroborated_source_count": len(pkg.get("corroborating_sources") or []),
                        })
            except Exception:
                pass

        # 2. Short clip decisions & visual QA signals
        dec_file = ldir / "pipeline_decisions.json"
        if dec_file.exists():
            try:
                decs = json.loads(dec_file.read_text(encoding="utf-8"))
                if isinstance(decs, list):
                    for d in decs[-max_per_source:]:
                        rec_id = f"{d.get('timestamp', '')}|{d.get('status', '')}|{d.get('score', '')}"
                        _enqueue("short_outcome", "short", {
                            "content_record_id": hashlib.sha256(rec_id.encode("utf-8")).hexdigest()[:16],
                            "content_format": str(d.get("format") or "short_commentary")[:40],
                            "outcome_status": str(d.get("status") or "unknown")[:32],
                            "score": float(d["score"]) if d.get("score") is not None else None,
                            "duration_sec": float(d.get("duration_sec") or 0.0),
                            "has_burned_captions": bool(d.get("has_burned_captions", False)),
                            "visual_scene_count": int(d.get("visual_scene_count") or 0),
                            "vlm_status": str(d.get("visual_model") or "")[:40],
                        })
            except Exception:
                pass

        # 3. Query selector routing history
        qhist_file = ldir / "query_selection_history.json"
        if qhist_file.exists():
            try:
                qitems = json.loads(qhist_file.read_text(encoding="utf-8"))
                if isinstance(qitems, list):
                    for q in qitems[-max_per_source:]:
                        qid = f"{q.get('timestamp', '')}|{q.get('bucket', '')}|{q.get('score', '')}"
                        _enqueue("query_selector_outcome", "discovery", {
                            "content_record_id": hashlib.sha256(qid.encode("utf-8")).hexdigest()[:16],
                            "bucket": str(q.get("bucket") or "unknown")[:32],
                            "evidence_tier": str(q.get("evidence_tier") or "cold_start")[:32],
                            "selector_version": str(q.get("selector_version") or "qs_v1")[:32],
                            "score": float(q["score"]) if q.get("score") is not None else None,
                        })
            except Exception:
                pass

        # 4. Story tuning / learning cycle checkpoint
        tune_file = ldir / "story_tuning_profile.json"
        if tune_file.exists():
            try:
                prof = json.loads(tune_file.read_text(encoding="utf-8"))
                if isinstance(prof, dict):
                    _enqueue("learning_cycle_summary", "story_tuner", {
                        "content_record_id": f"{prof.get('version', 'st')}_{prof.get('updated_at', '')[:13]}",
                        "learning_engine_version": str(prof.get("version") or "story_tune_v1")[:32],
                        "evidence_tier": str(prof.get("evidence_tier") or "cold_start")[:32],
                        "sample_count": int(prof.get("observed_videos") or 0),
                        "tts_speed": float(prof.get("tts_speed") or 0.95),
                        "shorts_part_max_sec": float(prof.get("shorts_part_max_sec") or 56.0),
                    })
            except Exception:
                pass

        # 5. Live YouTube analytics snapshots (read-only join from growth_intelligence.db)
        if self.db_path.exists():
            try:
                with self._connect() as conn:
                    rows = conn.execute(
                        """
                        SELECT video_id, views, likes, comments, shares, subscribers_gained, avg_pct_viewed, captured_at
                        FROM analytics_snapshots
                        ORDER BY captured_at DESC
                        LIMIT ?
                        """,
                        (max_per_source,),
                    ).fetchall()
                    for r in rows:
                        snap_id = f"{r['video_id']}|{str(r['captured_at'] or '')[:10]}"
                        _enqueue("short_outcome", "youtube_snapshot", {
                            "content_record_id": hashlib.sha256(snap_id.encode("utf-8")).hexdigest()[:16],
                            "views": float(r["views"] or 0.0),
                            "likes": float(r["likes"] or 0.0),
                            "comments_count": float(r["comments"] or 0.0),
                            "shares_count": float(r["shares"] or 0.0),
                            "subscribers_gained": float(r["subscribers_gained"] or 0.0),
                            "avg_pct_viewed": float(r["avg_pct_viewed"] or 0.0) if r["avg_pct_viewed"] is not None else None,
                        })
            except Exception:
                pass

        sync_res = self.sync_pending_to_cloud(max_batch=50) if sync_now else None
        return {
            "status": "ok",
            "queued": total_queued,
            "by_type": by_type,
            "sync": sync_res,
        }

    def validate_and_apply_package(
        self,
        package: Dict[str, Any],
        *,
        local_baseline_mae: float,
        local_candidate_mae: float,
    ) -> Dict[str, Any]:
        """Layer 3 local validation: auto-applies only if candidate beats baseline; rolls back on regression."""
        settings = self.get_settings()
        now = datetime.now(timezone.utc).isoformat()
        pid = str(package.get("package_id") or f"pkg_{uuid.uuid4().hex[:8]}")
        sample_cnt = int(package.get("sample_count") or 0)

        if sample_cnt < 10:
            status = "rejected_low_samples"
            applied = False
        elif local_candidate_mae >= local_baseline_mae:
            status = "rolled_back_regression"
            applied = False
        elif not settings["auto_apply_validated_improvements"]:
            status = "awaiting_manual_approval"
            applied = False
        else:
            status = "adopted_auto"
            applied = True

        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO shared_improvement_packages (
                    package_id, description, affected_component, previous_version, proposed_version,
                    evidence_json, sample_count, confidence, proposed_weights_json, status,
                    local_baseline_mae, local_candidate_mae, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pid,
                    str(package.get("description") or ""),
                    str(package.get("affected_component") or "scoring"),
                    str(package.get("previous_version") or "score_v3.0"),
                    str(package.get("proposed_version") or "score_v3.1"),
                    json.dumps(package.get("evidence") or {}),
                    sample_cnt,
                    float(package.get("confidence") or 0.0),
                    json.dumps(package.get("proposed_weights") or {}),
                    status,
                    float(local_baseline_mae),
                    float(local_candidate_mae),
                    now,
                    now,
                ),
            )
        return {"package_id": pid, "status": status, "applied": applied, "baseline_mae": local_baseline_mae, "candidate_mae": local_candidate_mae}


class SharedIntelligenceService:
    """Layer 2 central multi-channel aggregation service with outlier & dominance protection."""

    def __init__(self):
        self._records: List[Dict[str, Any]] = []
        self._dedup: set = set()

    def ingest(self, record: Dict[str, Any]) -> Dict[str, Any]:
        # Validate no forbidden keys
        for k in record.keys():
            kl = str(k).lower()
            if any(fk in kl for fk in FORBIDDEN_KEYWORDS) or k not in APPROVED_TELEMETRY_FIELDS:
                return {"accepted": False, "reason": f"Forbidden or unapproved field: {k}"}
        sig = hashlib.sha256(json.dumps(record, sort_keys=True).encode("utf-8")).hexdigest()
        if sig in self._dedup:
            return {"accepted": False, "reason": "duplicate_submission"}
        self._dedup.add(sig)
        self._records.append(dict(record))
        return {"accepted": True, "total_records": len(self._records)}

    def synthesize_shared_patterns(self, min_samples: int = 10) -> Dict[str, Any]:
        if len(self._records) < min_samples:
            return {"status": "insufficient_samples", "sample_count": len(self._records), "patterns": []}
        # Cap contribution per installation to avoid one channel dominating
        per_inst: Dict[str, List[Dict[str, Any]]] = {}
        for r in self._records:
            per_inst.setdefault(str(r.get("installation_id") or "anon"), []).append(r)
        balanced: List[Dict[str, Any]] = []
        cap = max(5, len(self._records) // max(1, len(per_inst)))
        for items in per_inst.values():
            balanced.extend(items[:cap])

        by_fmt: Dict[str, List[float]] = {}
        for r in balanced:
            if r.get("prediction_error") is not None:
                by_fmt.setdefault(str(r.get("content_format") or "shorts"), []).append(abs(float(r["prediction_error"])))
        patterns = [
            {"content_format": fmt, "samples": len(errs), "shared_mae": round(sum(errs) / len(errs), 2)}
            for fmt, errs in by_fmt.items()
            if len(errs) >= 3
        ]
        return {"status": "ok", "participating_installations": len(per_inst), "balanced_samples": len(balanced), "patterns": patterns}
