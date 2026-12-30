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
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.analytics.growth_db import GROWTH_DB_PATH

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
