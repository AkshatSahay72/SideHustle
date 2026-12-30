"""First-Second Hook, Context Completeness & Hook Learning Library (Phase 4).

Evaluates openings for dead air, slow intros, context-dependent openings, generic
or misleading hooks, and checks who/what/why/before/payoff context completeness.
"""

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.analytics.growth_analyzer import HOOK_LIBRARY
from src.analytics.growth_db import GROWTH_DB_PATH

GENERIC_OPENERS = ("hey guys", "welcome back", "in this video", "today we are going to", "before we start", "don't forget to subscribe")
CONTEXT_DEPENDENT_STARTS = ("so then he", "and that's why it", "he did it again", "they said no to that")


class HookContextAnalyzer:
    """Analyzes opening hook quality, context completeness, and maintains hook learning stats."""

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
                CREATE TABLE IF NOT EXISTS hook_learning_library (
                    hook_pattern TEXT PRIMARY KEY,
                    description TEXT NOT NULL,
                    sample_count INTEGER DEFAULT 0,
                    avg_views REAL DEFAULT 0.0,
                    avg_retention_pct REAL,
                    status TEXT NOT NULL DEFAULT 'experimental',
                    updated_at TEXT NOT NULL
                );
                """
            )
            now = datetime.now(timezone.utc).isoformat()
            for pat, desc in HOOK_LIBRARY.items():
                conn.execute(
                    "INSERT OR IGNORE INTO hook_learning_library (hook_pattern, description, updated_at) VALUES (?, ?, ?)",
                    (pat, desc, now),
                )

    def analyze_opening(
        self,
        *,
        opening_text: str,
        full_transcript: str = "",
        opening_silence_sec: float = 0.0,
        title: str = "",
    ) -> Dict[str, Any]:
        op = (opening_text or "").strip()
        op_l = op.lower()
        issues: List[str] = []
        recommendations: List[str] = []

        hook_score = 72.0
        context_score = 75.0

        if opening_silence_sec > 1.2:
            issues.append("opening_dead_air")
            hook_score -= min(25.0, opening_silence_sec * 8.0)
            recommendations.append("Trim unnecessary opening silence (unless deliberate pacing builds tension).")

        if any(op_l.startswith(g) or g in op_l[:45] for g in GENERIC_OPENERS):
            issues.append("generic_slow_intro")
            hook_score -= 20.0
            recommendations.append("Remove generic channel intro and open directly on the core hook or tension.")

        if any(op_l.startswith(c) for c in CONTEXT_DEPENDENT_STARTS):
            issues.append("context_dependent_opening")
            context_score -= 30.0
            recommendations.append("Include 1 short setup line explaining who/what is involved before the pronoun.")

        if len(op.split()) < 4:
            issues.append("weak_or_fragmented_opening")
            hook_score -= 15.0

        # Check payoff completeness in full transcript
        ft = (full_transcript or op).strip()
        has_payoff = ft.endswith((".", "!", "?")) and len(ft.split()) >= 12
        if not has_payoff:
            issues.append("incomplete_payoff")
            context_score -= 25.0
            recommendations.append("Extend clip boundary so the sentence and narrative payoff finish cleanly.")

        # Basic hook-vs-title alignment check (avoid misleading clickbait)
        if title.strip() and ft:
            t_words = {w for w in title.lower().split() if len(w) > 3}
            f_words = {w for w in ft.lower().split() if len(w) > 3}
            if t_words and len(t_words & f_words) == 0:
                issues.append("possible_hook_misalignment")
                recommendations.append("Verify the title accurately reflects what happens in the opening and payoff.")

        return {
            "hook_score": round(max(0.0, min(100.0, hook_score)), 2),
            "context_completeness_score": round(max(0.0, min(100.0, context_score)), 2),
            "issues": issues,
            "has_payoff": has_payoff,
            "recommendations": recommendations,
        }

    def refresh_hook_stats(self) -> List[Dict[str, Any]]:
        """Updates hook_learning_library with real performance from linked videos."""
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT LOWER(COALESCE(ce.hook_type, 'curiosity')) AS ht,
                       COUNT(DISTINCT ce.video_id) AS cnt,
                       AVG(s.views) AS avg_v,
                       AVG(s.avg_pct_viewed) AS avg_ret
                FROM clip_evaluations ce
                INNER JOIN (
                    SELECT a.* FROM analytics_snapshots a
                    INNER JOIN (SELECT video_id, MAX(id) AS max_id FROM analytics_snapshots GROUP BY video_id) m
                    ON a.id = m.max_id
                ) s ON ce.video_id = s.video_id
                WHERE ce.video_id IS NOT NULL AND ce.video_id != ''
                GROUP BY LOWER(COALESCE(ce.hook_type, 'curiosity'))
                """
            ).fetchall()
            for r in rows:
                ht = r["ht"]
                cnt = int(r["cnt"] or 0)
                status = "validated" if cnt >= 10 else ("emerging" if cnt >= 3 else "experimental")
                conn.execute(
                    """
                    INSERT INTO hook_learning_library (hook_pattern, description, sample_count, avg_views, avg_retention_pct, status, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(hook_pattern) DO UPDATE SET
                        sample_count=excluded.sample_count,
                        avg_views=excluded.avg_views,
                        avg_retention_pct=excluded.avg_retention_pct,
                        status=excluded.status,
                        updated_at=excluded.updated_at
                    """,
                    (ht, HOOK_LIBRARY.get(ht, "Observed hook pattern."), cnt, round(float(r["avg_v"] or 0.0), 1), round(float(r["avg_ret"]), 2) if r["avg_ret"] is not None else None, status, now),
                )
            return [dict(r) for r in conn.execute("SELECT * FROM hook_learning_library ORDER BY sample_count DESC, avg_views DESC").fetchall()]
