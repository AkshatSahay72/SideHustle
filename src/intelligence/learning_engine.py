"""Adaptive Learning Engine: Prediction vs Actuals & Evidence-Backed Discoveries (Phase 1).

Extends the existing `logs/growth_intelligence.db` without deleting any historical
records or creating competing databases. Repairs the disconnected learning pipeline
by linking pre-publish predictions to actual analytics snapshots, calculating error
direction/MAE/calibration, and generating evidence-backed learning records.
"""

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.analytics.growth_db import GROWTH_DB_PATH
from src.analytics.learning_repo import PersistentLearningRepository

CURRENT_MODEL_VERSION = "score_v3.0"


class AdaptiveLearningEngine:
    """Evidence-based continuous learning & prediction calibration engine."""

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = Path(db_path or GROWTH_DB_PATH)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.repo = PersistentLearningRepository(db_path=self.db_path)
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
                CREATE TABLE IF NOT EXISTS prediction_records (
                    prediction_id TEXT PRIMARY KEY,
                    video_id TEXT DEFAULT '',
                    clip_key TEXT DEFAULT '',
                    content_format TEXT NOT NULL DEFAULT 'shorts',
                    content_type TEXT DEFAULT 'general',
                    model_version TEXT NOT NULL DEFAULT 'score_v3.0',
                    predicted_views_score REAL,
                    predicted_retention REAL,
                    predicted_engagement REAL,
                    predicted_subscriber REAL,
                    predicted_relatability REAL,
                    predicted_quality REAL,
                    confidence REAL DEFAULT 0.5,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_pred_vid ON prediction_records(video_id);

                CREATE TABLE IF NOT EXISTS prediction_evaluations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    prediction_id TEXT NOT NULL,
                    video_id TEXT NOT NULL,
                    measurement_window TEXT NOT NULL DEFAULT 'latest',
                    actual_views INTEGER,
                    actual_retention_pct REAL,
                    actual_engagement_rate REAL,
                    actual_subs_per_1k REAL,
                    predicted_composite REAL,
                    actual_composite REAL,
                    prediction_error REAL,
                    error_direction TEXT,
                    calibration_score REAL,
                    evaluated_at TEXT NOT NULL,
                    UNIQUE(prediction_id, measurement_window)
                );

                CREATE TABLE IF NOT EXISTS model_versions (
                    model_version TEXT PRIMARY KEY,
                    weights_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    mae REAL,
                    sample_count INTEGER DEFAULT 0,
                    notes TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS learning_audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_type TEXT NOT NULL,
                    component TEXT NOT NULL,
                    previous_version TEXT DEFAULT '',
                    new_version TEXT DEFAULT '',
                    evidence_json TEXT DEFAULT '{}',
                    decision TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )
            now = datetime.now(timezone.utc).isoformat()
            conn.execute(
                """
                INSERT OR IGNORE INTO model_versions (model_version, weights_json, status, notes, created_at)
                VALUES (?, ?, 'active', 'Baseline v3.0 15-dimension format-aware scoring', ?)
                """,
                (CURRENT_MODEL_VERSION, json.dumps({"mode": "format_aware_15d"}), now),
            )

    def record_prediction(
        self,
        *,
        video_id: str = "",
        clip_key: str = "",
        content_format: str = "shorts",
        content_type: str = "general",
        model_version: str = CURRENT_MODEL_VERSION,
        predicted_views_score: Optional[float] = None,
        predicted_retention: Optional[float] = None,
        predicted_engagement: Optional[float] = None,
        predicted_subscriber: Optional[float] = None,
        predicted_relatability: Optional[float] = None,
        predicted_quality: Optional[float] = None,
        confidence: float = 0.5,
    ) -> Dict[str, Any]:
        """Stores an append-only pre-publish prediction record."""
        pid = f"pred_{uuid.uuid4().hex[:12]}"
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO prediction_records (
                    prediction_id, video_id, clip_key, content_format, content_type,
                    model_version, predicted_views_score, predicted_retention,
                    predicted_engagement, predicted_subscriber, predicted_relatability,
                    predicted_quality, confidence, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pid,
                    video_id,
                    clip_key,
                    content_format,
                    content_type,
                    model_version,
                    predicted_views_score,
                    predicted_retention,
                    predicted_engagement,
                    predicted_subscriber,
                    predicted_relatability,
                    predicted_quality,
                    float(confidence),
                    now,
                ),
            )
        return {"prediction_id": pid, "video_id": video_id, "model_version": model_version, "created_at": now}

    @staticmethod
    def _actual_composite(views: int, retention: Optional[float], likes: int, comments: int, subs: Optional[int]) -> float:
        """Maps real YouTube metrics onto a transparent 0-100 performance scale."""
        v_score = min(40.0, (views / 500.0) * 40.0) if views >= 0 else 0.0
        r_score = min(30.0, ((retention or 0.0) / 100.0) * 30.0) if retention is not None else 15.0
        eng_rate = ((likes + comments) / max(1, views)) * 100.0 if views > 0 else 0.0
        e_score = min(15.0, eng_rate * 2.5)
        sub_rate = ((subs or 0) / max(1, views)) * 1000.0 if (subs is not None and views > 0) else 0.0
        s_score = min(15.0, sub_rate * 3.0)
        return round(min(100.0, v_score + r_score + e_score + s_score), 2)

    def sync_and_evaluate_historical(self) -> Dict[str, Any]:
        """
        Repairs the disconnected learning loop by backfilling prediction_records,
        prediction_evaluations, published_experiments, and evidence-backed
        learning_discoveries from existing clip_evaluations + analytics_snapshots.
        """
        now = datetime.now(timezone.utc).isoformat()
        backfilled_preds = 0
        evaluated_cnt = 0

        with self._connect() as conn:
            # Join clip_evaluations that have a video_id with latest analytics snapshot
            rows = conn.execute(
                """
                SELECT
                    ce.clip_key, ce.video_id, ce.title, ce.niche, ce.hook_type, ce.duration_sec,
                    ce.predicted_viral, ce.predicted_retention, ce.predicted_audience_identity,
                    ce.predicted_subscriber, ce.predicted_engagement, ce.composite_score,
                    ce.created_at AS eval_created_at,
                    s.views, s.avg_pct_viewed, s.likes, s.comments, s.shares,
                    s.subscribers_gained, s.returning_viewers, s.snapshot_ts
                FROM clip_evaluations ce
                INNER JOIN (
                    SELECT a.* FROM analytics_snapshots a
                    INNER JOIN (SELECT video_id, MAX(id) AS max_id FROM analytics_snapshots GROUP BY video_id) m
                    ON a.id = m.max_id
                ) s ON ce.video_id = s.video_id
                WHERE ce.video_id IS NOT NULL AND ce.video_id != ''
                """
            ).fetchall()

            seen_vids = set()
            for r in rows:
                vid = r["video_id"]
                if vid in seen_vids:
                    continue
                seen_vids.add(vid)

                # 1. Ensure prediction record exists (never overwrite existing predictions)
                existing_pred = conn.execute(
                    "SELECT prediction_id, predicted_views_score, predicted_retention, predicted_engagement, predicted_subscriber, predicted_quality FROM prediction_records WHERE video_id = ? ORDER BY created_at DESC LIMIT 1",
                    (vid,),
                ).fetchone()

                if existing_pred:
                    pid = existing_pred["prediction_id"]
                    pred_comp = float(existing_pred["predicted_quality"] or r["composite_score"] or 50.0)
                else:
                    pid = f"pred_{vid[:10]}"
                    pred_comp = float(r["composite_score"] or r["predicted_viral"] or 50.0)
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO prediction_records (
                            prediction_id, video_id, clip_key, content_format, content_type,
                            model_version, predicted_views_score, predicted_retention,
                            predicted_engagement, predicted_subscriber, predicted_relatability,
                            predicted_quality, confidence, created_at
                        ) VALUES (?, ?, ?, 'shorts', ?, 'legacy_v2', ?, ?, ?, ?, ?, ?, 0.6, ?)
                        """,
                        (
                            pid,
                            vid,
                            r["clip_key"],
                            r["niche"] or "general",
                            r["predicted_viral"],
                            r["predicted_retention"],
                            r["predicted_engagement"],
                            r["predicted_subscriber"],
                            r["predicted_audience_identity"],
                            pred_comp,
                            r["eval_created_at"] or now,
                        ),
                    )
                    backfilled_preds += 1

                # 2. Ensure published_experiments row exists
                conn.execute(
                    """
                    INSERT OR IGNORE INTO published_experiments (
                        video_id, published_at, topic, content_category, presentation_format,
                        hook_type, duration_sec, created_at
                    ) VALUES (?, ?, ?, ?, 'shorts', ?, ?, ?)
                    """,
                    (
                        vid,
                        r["eval_created_at"] or now,
                        r["title"] or vid,
                        r["niche"] or "general",
                        r["hook_type"] or "unspecified",
                        float(r["duration_sec"] or 0.0),
                        now,
                    ),
                )

                # 3. Evaluate prediction vs actual
                views = int(r["views"] or 0)
                ret = r["avg_pct_viewed"]
                likes = int(r["likes"] or 0)
                comments = int(r["comments"] or 0)
                subs = r["subscribers_gained"]
                actual_comp = self._actual_composite(views, ret, likes, comments, subs)
                err = round(pred_comp - actual_comp, 2)
                direction = "overestimated" if err > 3.0 else ("underestimated" if err < -3.0 else "calibrated")
                cal_score = round(max(0.0, 100.0 - abs(err)), 2)
                eng_rate = round(((likes + comments) / max(1, views)) * 100.0, 3) if views > 0 else 0.0
                sub_per_1k = round(((subs or 0) / max(1, views)) * 1000.0, 2) if (subs is not None and views > 0) else None

                conn.execute(
                    """
                    INSERT OR REPLACE INTO prediction_evaluations (
                        prediction_id, video_id, measurement_window, actual_views, actual_retention_pct,
                        actual_engagement_rate, actual_subs_per_1k, predicted_composite, actual_composite,
                        prediction_error, error_direction, calibration_score, evaluated_at
                    ) VALUES (?, ?, 'latest', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (pid, vid, views, ret, eng_rate, sub_per_1k, round(pred_comp, 2), actual_comp, err, direction, cal_score, now),
                )
                evaluated_cnt += 1

        discoveries_created = self._generate_evidence_backed_discoveries()
        accuracy = self.get_prediction_accuracy_report()
        return {
            "backfilled_predictions": backfilled_preds,
            "evaluated_videos": evaluated_cnt,
            "discoveries_created": discoveries_created,
            "accuracy": accuracy,
        }

    def _generate_evidence_backed_discoveries(self) -> int:
        with self._connect() as conn:
            evals = conn.execute(
                """
                SELECT pe.*, pr.content_type, pr.content_format, pr.model_version
                FROM prediction_evaluations pe
                LEFT JOIN prediction_records pr ON pe.prediction_id = pr.prediction_id
                """
            ).fetchall()
            if not evals:
                return 0

            # Clear stale auto-generated observed facts before refreshing? No — preserve history; avoid duplicate identical observations
            existing_obs = {
                r["observation"]
                for r in conn.execute("SELECT observation FROM learning_discoveries").fetchall()
            }
            created = 0
            now = datetime.now(timezone.utc).isoformat()

            n = len(evals)
            mae = sum(abs(float(e["prediction_error"] or 0.0)) for e in evals) / n
            over_cnt = sum(1 for e in evals if e["error_direction"] == "overestimated")
            bias_obs = f"Across {n} evaluated videos, scoring MAE is {mae:.1f} pts ({over_cnt}/{n} overestimated)."
            if bias_obs not in existing_obs:
                rec_type = "statistical_pattern" if n >= 10 else "observed_fact"
                conf = round(min(0.95, 0.35 + (n / 100.0) * 0.5), 2)
                conn.execute(
                    """
                    INSERT INTO learning_discoveries (
                        record_type, observation, hypothesis, supporting_videos_json,
                        observation_count, metrics_json, confidence_level, confounding_factors,
                        discovered_at, retested, still_valid
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 1)
                    """,
                    (
                        rec_type,
                        bias_obs,
                        "Recalibrating composite score downward on overestimated categories improves prediction accuracy.",
                        json.dumps([e["video_id"] for e in evals[:10]]),
                        n,
                        json.dumps({"mae": round(mae, 2), "overestimated": over_cnt, "total": n}),
                        conf,
                        "Small channel stage, variable upload timing, and unmeasured impressions/CTR.",
                        now,
                    ),
                )
                created += 1

            # Per-content-type pattern (requires >= 5 samples to avoid single-video rules)
            by_type: Dict[str, List[sqlite3.Row]] = {}
            for e in evals:
                ct = e["content_type"] or "general"
                by_type.setdefault(ct, []).append(e)
            for ct, items in by_type.items():
                if len(items) < 5:
                    continue
                avg_v = sum(int(x["actual_views"] or 0) for x in items) / len(items)
                avg_mae = sum(abs(float(x["prediction_error"] or 0.0)) for x in items) / len(items)
                obs = f"Content type '{ct}' (n={len(items)}): avg {avg_v:.0f} views, prediction MAE {avg_mae:.1f} pts."
                if obs not in existing_obs:
                    conn.execute(
                        """
                        INSERT INTO learning_discoveries (
                            record_type, observation, hypothesis, supporting_videos_json,
                            observation_count, metrics_json, confidence_level, confounding_factors,
                            discovered_at, retested, still_valid
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 1)
                        """,
                        (
                            "emerging_pattern" if len(items) < 15 else "statistical_pattern",
                            obs,
                            f"Evaluate '{ct}' with format-aware calibration weights.",
                            json.dumps([x["video_id"] for x in items[:8]]),
                            len(items),
                            json.dumps({"avg_views": round(avg_v, 1), "mae": round(avg_mae, 2)}),
                            round(min(0.9, 0.3 + len(items) * 0.03), 2),
                            "Video age differences and external Shorts feed fluctuations.",
                            now,
                        ),
                    )
                    created += 1
            return created

    def get_prediction_accuracy_report(self) -> Dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT pe.*, pr.content_type, pr.content_format, pr.model_version
                FROM prediction_evaluations pe
                LEFT JOIN prediction_records pr ON pe.prediction_id = pr.prediction_id
                """
            ).fetchall()
            active_mv = conn.execute(
                "SELECT model_version, status, notes FROM model_versions WHERE status='active' ORDER BY created_at DESC LIMIT 1"
            ).fetchone()
            disc_rows = conn.execute(
                "SELECT * FROM learning_discoveries ORDER BY discovered_at DESC LIMIT 15"
            ).fetchall()
            audit_rows = conn.execute(
                "SELECT * FROM learning_audit_log ORDER BY created_at DESC LIMIT 10"
            ).fetchall()

        if not rows:
            return {
                "evaluated_count": 0,
                "mae": None,
                "calibration_avg": None,
                "by_content_type": {},
                "by_format": {},
                "by_model_version": {},
                "active_model_version": dict(active_mv) if active_mv else {"model_version": CURRENT_MODEL_VERSION},
                "recent_discoveries": [dict(d) for d in disc_rows],
                "audit_log": [dict(a) for a in audit_rows],
            }

        def _agg(items):
            cnt = len(items)
            return {
                "count": cnt,
                "mae": round(sum(abs(float(x["prediction_error"] or 0.0)) for x in items) / cnt, 2),
                "calibration_avg": round(sum(float(x["calibration_score"] or 0.0) for x in items) / cnt, 2),
                "overestimated": sum(1 for x in items if x["error_direction"] == "overestimated"),
                "underestimated": sum(1 for x in items if x["error_direction"] == "underestimated"),
                "calibrated": sum(1 for x in items if x["error_direction"] == "calibrated"),
            }

        by_type: Dict[str, List[sqlite3.Row]] = {}
        by_fmt: Dict[str, List[sqlite3.Row]] = {}
        by_mv: Dict[str, List[sqlite3.Row]] = {}
        for r in rows:
            by_type.setdefault(r["content_type"] or "general", []).append(r)
            by_fmt.setdefault(r["content_format"] or "shorts", []).append(r)
            by_mv.setdefault(r["model_version"] or "legacy_v2", []).append(r)

        overall = _agg(rows)
        return {
            "evaluated_count": overall["count"],
            "mae": overall["mae"],
            "calibration_avg": overall["calibration_avg"],
            "error_breakdown": {
                "overestimated": overall["overestimated"],
                "underestimated": overall["underestimated"],
                "calibrated": overall["calibrated"],
            },
            "by_content_type": {k: _agg(v) for k, v in by_type.items()},
            "by_format": {k: _agg(v) for k, v in by_fmt.items()},
            "by_model_version": {k: _agg(v) for k, v in by_mv.items()},
            "active_model_version": dict(active_mv) if active_mv else {"model_version": CURRENT_MODEL_VERSION},
            "recent_discoveries": [dict(d) for d in disc_rows],
            "audit_log": [dict(a) for a in audit_rows],
        }

    def calibrate_model(self, min_samples: int = 20) -> Dict[str, Any]:
        """
        Calibrates score_v3.1_calibrated using an 80/20 train/holdout split over real
        prediction_evaluations so improvement is verified out-of-sample before promotion.
        """
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT prediction_id, video_id, predicted_composite, actual_composite
                FROM prediction_evaluations
                WHERE predicted_composite IS NOT NULL AND actual_composite IS NOT NULL
                ORDER BY evaluated_at ASC, id ASC
                """
            ).fetchall()

        if len(rows) < min_samples:
            return {"status": "insufficient_samples", "sample_count": len(rows), "promoted": False}

        split_idx = int(len(rows) * 0.8)
        train = rows[:split_idx]
        holdout = rows[split_idx:]

        # Fit simple linear bias + scale (shrunk safely to avoid overfitting)
        mean_pred = sum(float(r["predicted_composite"]) for r in train) / len(train)
        mean_act = sum(float(r["actual_composite"]) for r in train) / len(train)
        bias_offset = mean_act - mean_pred

        holdout_base_mae = sum(abs(float(r["predicted_composite"]) - float(r["actual_composite"])) for r in holdout) / len(holdout)
        holdout_cal_mae = sum(
            abs(max(0.0, min(100.0, float(r["predicted_composite"]) + bias_offset)) - float(r["actual_composite"]))
            for r in holdout
        ) / len(holdout)

        promoted = holdout_cal_mae < holdout_base_mae
        now = datetime.now(timezone.utc).isoformat()
        new_ver = "score_v3.1_calibrated"

        with self._connect() as conn:
            if promoted:
                conn.execute("UPDATE model_versions SET status='archived' WHERE status='active'")
                conn.execute(
                    """
                    INSERT OR REPLACE INTO model_versions (model_version, weights_json, status, mae, sample_count, notes, created_at)
                    VALUES (?, ?, 'active', ?, ?, ?, ?)
                    """,
                    (
                        new_ver,
                        json.dumps({"mode": "format_aware_15d_calibrated", "bias_offset": round(bias_offset, 2)}),
                        round(holdout_cal_mae, 2),
                        len(rows),
                        f"Promoted: holdout MAE {holdout_base_mae:.2f} -> {holdout_cal_mae:.2f}",
                        now,
                    ),
                )
            conn.execute(
                """
                INSERT INTO learning_audit_log (event_type, component, previous_version, new_version, evidence_json, decision, created_at)
                VALUES ('calibration', 'scoring_engine', ?, ?, ?, ?, ?)
                """,
                (
                    CURRENT_MODEL_VERSION,
                    new_ver,
                    json.dumps({
                        "train_n": len(train),
                        "holdout_n": len(holdout),
                        "bias_offset": round(bias_offset, 2),
                        "holdout_baseline_mae": round(holdout_base_mae, 2),
                        "holdout_calibrated_mae": round(holdout_cal_mae, 2),
                    }),
                    "promoted" if promoted else "rejected_no_improvement",
                    now,
                ),
            )

        return {
            "status": "promoted" if promoted else "rejected_no_improvement",
            "promoted": promoted,
            "model_version": new_ver if promoted else CURRENT_MODEL_VERSION,
            "bias_offset": round(bias_offset, 2),
            "train_samples": len(train),
            "holdout_samples": len(holdout),
            "holdout_baseline_mae": round(holdout_base_mae, 2),
            "holdout_calibrated_mae": round(holdout_cal_mae, 2),
        }
