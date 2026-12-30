"""Content Exploration & Experimentation Engine (Master Upgrade — Phase 3 & 4).

Balances ~60% proven content / ~40% experimental content (adaptively bounded
between 50/50 and 75/25), designs structured hypotheses inside the existing
`content_experiments` table in `logs/growth_intelligence.db`, prevents repetitive
production, and preserves unsuccessful experiments for long-term learning.
"""

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.analytics.growth_db import GROWTH_DB_PATH

EXPERIMENT_RESULTS = (
    "active",
    "promising",
    "validated",
    "inconclusive",
    "needs_improvement",
    "unsuccessful",
    "ready_for_expansion",
    "retired",
)


class ExplorationEngine:
    """Balances proven vs experimental content and evaluates structured hypotheses."""

    def __init__(self, db_path: Optional[Path] = None, proven_target_pct: float = 60.0):
        self.db_path = Path(db_path or GROWTH_DB_PATH)
        self.proven_target_pct = max(50.0, min(75.0, float(proven_target_pct)))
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
                CREATE TABLE IF NOT EXISTS content_experiments (
                    experiment_id TEXT PRIMARY KEY,
                    hypothesis TEXT NOT NULL,
                    variable_tested TEXT NOT NULL,
                    control_approach TEXT NOT NULL,
                    test_approach TEXT NOT NULL,
                    relevant_videos_json TEXT NOT NULL,
                    sample_size INTEGER DEFAULT 0,
                    results_json TEXT NOT NULL,
                    confidence REAL DEFAULT 0.0,
                    confounding_factors TEXT DEFAULT '',
                    interpretation TEXT DEFAULT '',
                    needs_retest INTEGER DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )

    def get_adaptive_allocation(self, recent_win_rate: Optional[float] = None) -> Dict[str, Any]:
        """Adapts proven/experimental split within 50/50 to 75/25."""
        proven = self.proven_target_pct
        if recent_win_rate is not None:
            if recent_win_rate >= 0.6:
                proven = max(50.0, self.proven_target_pct - 8.0)  # Strong experiments -> explore more
            elif recent_win_rate < 0.25:
                proven = min(75.0, self.proven_target_pct + 10.0)  # Weak experiments -> lean safer
        proven = round(max(50.0, min(75.0, proven)), 1)
        return {
            "proven_pct": proven,
            "experimental_pct": round(100.0 - proven, 1),
            "bounds": {"min_proven_pct": 50.0, "max_proven_pct": 75.0},
        }

    def propose_experiment(
        self,
        *,
        hypothesis: str,
        variable_tested: str,
        control_approach: str,
        test_approach: str,
        target_audience_hypothesis: str = "",
        primary_metric: str = "avg_pct_viewed",
    ) -> Dict[str, Any]:
        eid = f"exp_{uuid.uuid4().hex[:10]}"
        now = datetime.now(timezone.utc).isoformat()
        results_meta = {
            "target_audience_hypothesis": target_audience_hypothesis,
            "primary_metric": primary_metric,
            "secondary_metrics": ["likes_per_1k", "comments_per_1k", "subs_per_1k"],
        }
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO content_experiments (
                    experiment_id, hypothesis, variable_tested, control_approach, test_approach,
                    relevant_videos_json, sample_size, results_json, confidence, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, '[]', 0, ?, 0.3, 'active', ?, ?)
                """,
                (eid, hypothesis, variable_tested, control_approach, test_approach, json.dumps(results_meta), now, now),
            )
        return {"experiment_id": eid, "status": "active", "hypothesis": hypothesis, "variable_tested": variable_tested}

    def evaluate_experiment(
        self,
        experiment_id: str,
        *,
        sample_size: int,
        baseline_metric: float,
        test_metric: float,
        interpretation: str = "",
    ) -> Dict[str, Any]:
        """Classifies result honestly; never validates or kills an experiment on n=1."""
        delta_pct = ((test_metric - baseline_metric) / max(0.01, abs(baseline_metric))) * 100.0
        if sample_size < 3:
            status = "inconclusive"
            conf = 0.25
        elif delta_pct >= 20.0 and sample_size >= 6:
            status = "validated"
            conf = min(0.92, 0.55 + sample_size * 0.04)
        elif delta_pct >= 10.0:
            status = "promising"
            conf = 0.5
        elif delta_pct <= -15.0 and sample_size >= 5:
            status = "unsuccessful"
            conf = min(0.85, 0.45 + sample_size * 0.04)
        else:
            status = "needs_improvement"
            conf = 0.4

        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE content_experiments
                SET sample_size=?, confidence=?, interpretation=?, status=?, needs_retest=?, updated_at=?
                WHERE experiment_id=?
                """,
                (int(sample_size), round(conf, 2), interpretation or f"delta={delta_pct:+.1f}% vs baseline", status, int(status in ("inconclusive", "promising", "needs_improvement")), now, experiment_id),
            )
        return {"experiment_id": experiment_id, "status": status, "delta_pct": round(delta_pct, 1), "confidence": round(conf, 2)}

    @staticmethod
    def check_diversity(candidate_topic: str, recent_topics: List[str]) -> Dict[str, Any]:
        """Prevents repetitive identical subjects while allowing thematic continuity."""
        c_tokens = {w for w in (candidate_topic or "").lower().split() if len(w) > 3}
        if not c_tokens or not recent_topics:
            return {"is_repetitive": False, "max_overlap": 0.0}
        max_ov = 0.0
        for rt in recent_topics[:8]:
            r_tokens = {w for w in (rt or "").lower().split() if len(w) > 3}
            if not r_tokens:
                continue
            ov = len(c_tokens & r_tokens) / max(1, min(len(c_tokens), len(r_tokens)))
            if ov > max_ov:
                max_ov = ov
        return {"is_repetitive": max_ov >= 0.85, "max_overlap": round(max_ov, 2)}

    def get_status(self) -> Dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM content_experiments ORDER BY updated_at DESC LIMIT 30").fetchall()
        items = [dict(r) for r in rows]
        completed = [x for x in items if x["status"] in ("validated", "promising", "unsuccessful", "retired")]
        wins = [x for x in completed if x["status"] in ("validated", "promising")]
        win_rate = (len(wins) / len(completed)) if completed else None
        return {
            "allocation": self.get_adaptive_allocation(recent_win_rate=win_rate),
            "total_experiments": len(items),
            "active_count": sum(1 for x in items if x["status"] == "active"),
            "validated_count": sum(1 for x in items if x["status"] == "validated"),
            "unsuccessful_preserved_count": sum(1 for x in items if x["status"] == "unsuccessful"),
            "experiments": items,
        }
