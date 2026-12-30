"""SideHustle Core — Learning Brain (Phase 6: Evidence-Based Adaptation & Model Comparison)

Implements Stage 2 lightweight local tabular evaluation & baseline comparison
using NumPy least-squares on linked GrowthDatabase evaluation + snapshot rows.
Strictly data-gated (min_samples=15) so it never overfits tiny sample sizes,
and never promotes a candidate unless validation MAE beats the baseline.
"""

import json
import sqlite3
import numpy as np
from pathlib import Path
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional

from src.analytics.growth_db import GrowthDatabase, GROWTH_DB_PATH
from src.utils.config import LOGS_DIR

CORE_LEARNING_DB_PATH = LOGS_DIR / "core_learning.db"


class LearningBrain:
    """Evidence-based prediction tracker, baseline comparator, and rollback manager."""

    def __init__(
        self,
        learning_db_path: Optional[Path] = None,
        growth_db_path: Optional[Path] = None,
        min_samples: int = 15,
    ):
        self.db_path = Path(learning_db_path or CORE_LEARNING_DB_PATH)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.growth_db = GrowthDatabase(db_path=growth_db_path or GROWTH_DB_PATH)
        self.min_samples = int(min_samples)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self):
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS learning_experiments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    experiment_name TEXT NOT NULL,
                    sample_count INTEGER NOT NULL,
                    baseline_mae REAL,
                    candidate_mae REAL,
                    promoted INTEGER DEFAULT 0,
                    weights_json TEXT,
                    notes TEXT,
                    created_at TEXT NOT NULL
                );
                """
            )

    def build_evaluation_dataset(self) -> List[Dict[str, Any]]:
        """Extracts linked (predicted features, actual outcome) rows from GrowthDatabase."""
        with self.growth_db._connect() as conn:
            rows = conn.execute(
                """
                SELECT ce.video_id, ce.predicted_viral, ce.predicted_retention,
                       ce.predicted_audience_identity, ce.predicted_subscriber,
                       ce.originality_score, ce.predicted_engagement, ce.predicted_series,
                       ce.composite_score, s.views, s.likes, s.comments, s.subscribers_gained
                FROM clip_evaluations ce
                INNER JOIN (
                    SELECT a.*
                    FROM analytics_snapshots a
                    INNER JOIN (
                        SELECT video_id, MAX(id) AS max_id
                        FROM analytics_snapshots
                        GROUP BY video_id
                    ) m ON a.id = m.max_id
                ) s ON ce.video_id = s.video_id
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def run_controlled_experiment(self, experiment_name: str = "stage2_ridge_views_v1") -> Dict[str, Any]:
        """
        Trains a lightweight NumPy Ridge predictor only when sample_count >= min_samples.
        Compares held-out validation MAE against the heuristic composite_score baseline.
        Promotes only if candidate_mae < baseline_mae.
        """
        dataset = self.build_evaluation_dataset()
        n = len(dataset)
        if n < self.min_samples:
            return {
                "status": "deferred_insufficient_data",
                "sample_count": n,
                "min_samples_required": self.min_samples,
                "promoted": False,
                "message": f"Need at least {self.min_samples} linked video snapshots before training (have {n}).",
            }

        # Feature matrix X (7 growth dimensions scaled 0..1) and target y (normalized log-engagement)
        X = np.array([
            [
                float(r.get("predicted_viral") or 0) / 100.0,
                float(r.get("predicted_retention") or 0) / 100.0,
                float(r.get("predicted_audience_identity") or 0) / 100.0,
                float(r.get("predicted_subscriber") or 0) / 100.0,
                float(r.get("originality_score") or 0) / 100.0,
                float(r.get("predicted_engagement") or 0) / 100.0,
                float(r.get("predicted_series") or 0) / 100.0,
            ]
            for r in dataset
        ], dtype=np.float64)

        y = np.array([
            min(100.0, float(r.get("views") or 0) + float(r.get("likes") or 0) * 5.0 + float(r.get("subscribers_gained") or 0) * 20.0)
            for r in dataset
        ], dtype=np.float64)
        baseline_preds = np.array([float(r.get("composite_score") or 0) for r in dataset], dtype=np.float64)

        # Deterministic 80/20 train/val split with unpenalized intercept (bias) term
        feature_names = [
            "viral", "retention", "audience_identity", "subscriber",
            "originality", "engagement", "series",
        ]
        split = max(1, int(n * 0.8))
        X_tr, X_val = X[:split], X[split:]
        y_tr, y_val = y[:split], y[split:]
        base_val = baseline_preds[split:]

        # Augment with bias column (intercept is unpenalized so predictions aren't shrunk to 0)
        X_tr_b = np.hstack([np.ones((X_tr.shape[0], 1), dtype=np.float64), X_tr])
        X_val_b = np.hstack([np.ones((X_val.shape[0], 1), dtype=np.float64), X_val])
        reg = np.eye(X_tr_b.shape[1], dtype=np.float64) * 1.0
        reg[0, 0] = 0.0
        theta = np.linalg.solve(X_tr_b.T @ X_tr_b + reg, X_tr_b.T @ y_tr)
        intercept = float(theta[0])
        coef = theta[1:]
        cand_val = np.clip(X_val_b @ theta, 0.0, 100.0)

        baseline_mae = round(float(np.mean(np.abs(y_val - base_val))), 3)
        candidate_mae = round(float(np.mean(np.abs(y_val - cand_val))), 3)
        promoted = bool(candidate_mae < baseline_mae)

        abs_sum = float(np.sum(np.abs(coef))) or 1.0
        feature_importance = {
            name: round(float(abs(c)) / abs_sum, 4)
            for name, c in zip(feature_names, coef)
        }
        top_dim = max(feature_importance.items(), key=lambda kv: kv[1])[0]

        notes = (
            f"Promoted: beat baseline MAE (top driver: {top_dim})"
            if promoted
            else f"Kept baseline: no measurable improvement (top driver: {top_dim})"
        )

        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO learning_experiments
                (experiment_name, sample_count, baseline_mae, candidate_mae, promoted, weights_json, notes, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    experiment_name,
                    n,
                    baseline_mae,
                    candidate_mae,
                    1 if promoted else 0,
                    json.dumps([round(float(c), 4) for c in coef]),
                    notes,
                    now,
                ),
            )

        return {
            "status": "evaluated",
            "experiment_name": experiment_name,
            "sample_count": n,
            "baseline_mae": baseline_mae,
            "candidate_mae": candidate_mae,
            "promoted": promoted,
            "intercept": round(intercept, 4),
            "feature_importance": feature_importance,
            "top_driver": top_dim,
        }

    def get_active_model(self) -> Dict[str, Any]:
        """Returns the currently promoted Stage 2 model weights, or baseline if none promoted."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM learning_experiments WHERE promoted = 1 ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if not row:
                return {"mode": "baseline_heuristic", "experiment": None}
            data = dict(row)
            return {
                "mode": "stage2_ridge",
                "experiment_id": data["id"],
                "experiment_name": data["experiment_name"],
                "sample_count": data["sample_count"],
                "candidate_mae": data["candidate_mae"],
                "baseline_mae": data["baseline_mae"],
                "weights": json.loads(data["weights_json"] or "[]"),
                "created_at": data["created_at"],
            }

    def rollback_experiment(self, experiment_id: Optional[int] = None) -> Dict[str, Any]:
        """Rolls back a promoted Stage 2 experiment (or the latest promoted one) to restore baseline/prior model."""
        with self._connect() as conn:
            if experiment_id is None:
                row = conn.execute(
                    "SELECT id, experiment_name FROM learning_experiments WHERE promoted = 1 ORDER BY id DESC LIMIT 1"
                ).fetchone()
                if not row:
                    return {"status": "noop", "message": "No promoted experiment to roll back."}
                experiment_id = int(row["id"])
            conn.execute(
                "UPDATE learning_experiments SET promoted = 0, notes = notes || ' [rolled back]' WHERE id = ?",
                (experiment_id,),
            )
        active = self.get_active_model()
        return {"status": "rolled_back", "rolled_back_id": experiment_id, "active_model": active}

    def get_status(self) -> Dict[str, Any]:
        dataset = self.build_evaluation_dataset()
        with self._connect() as conn:
            exps = [
                dict(r)
                for r in conn.execute("SELECT * FROM learning_experiments ORDER BY id DESC LIMIT 5").fetchall()
            ]
        return {
            "linked_samples": len(dataset),
            "min_samples_required": self.min_samples,
            "ready_for_stage2_ml": len(dataset) >= self.min_samples,
            "lora_qlora_enabled": False,
            "active_model": self.get_active_model(),
            "recent_experiments": exps,
        }
