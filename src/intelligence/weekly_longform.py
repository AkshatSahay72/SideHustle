"""Weekly Long-Form Publishing Experiment Scheduler (Section 10).

Manages a reliable target of 1 long-form video per week inside `logs/growth_intelligence.db`
without sacrificing Shorts reliability or publishing weak content just to hit a quota.
"""

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.analytics.growth_db import GROWTH_DB_PATH
from src.intelligence.longform_engine import LongFormWorkflowEngine

WEEKLY_STEPS = (
    "topic_selected",
    "outlined",
    "scripted",
    "visuals_planned",
    "voiced",
    "assembled",
    "captioned",
    "metadata_ready",
    "qa_passed",
    "scheduled",
    "published",
    "measured",
    "learned",
)


class WeeklyLongFormScheduler:
    """Tracks the 1/week long-form video experiment separately from Shorts thresholds."""

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = Path(db_path or GROWTH_DB_PATH)
        self.lf = LongFormWorkflowEngine(db_path=self.db_path)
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
                CREATE TABLE IF NOT EXISTS longform_weekly_plan (
                    week_key TEXT PRIMARY KEY,
                    opportunity_id TEXT DEFAULT '',
                    topic TEXT DEFAULT '',
                    current_step TEXT NOT NULL DEFAULT 'pending',
                    status TEXT NOT NULL DEFAULT 'pending',
                    rescheduled_reason TEXT DEFAULT '',
                    video_id TEXT DEFAULT '',
                    updated_at TEXT NOT NULL
                );
                """
            )

    @staticmethod
    def current_week_key(now: Optional[datetime] = None) -> str:
        dt = now or datetime.now(timezone.utc)
        iso = dt.isocalendar()
        return f"{iso.year}-W{iso.week:02d}"

    def plan_current_week(self, min_score: float = 55.0) -> Dict[str, Any]:
        wk = self.current_week_key()
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            existing = conn.execute("SELECT * FROM longform_weekly_plan WHERE week_key = ?", (wk,)).fetchone()
            if existing and existing["status"] in ("in_progress", "scheduled", "published"):
                return dict(existing)

        opps = self.lf.list_opportunities(limit=5)
        best = next((o for o in opps if float(o.get("longform_score") or 0.0) >= min_score), None)
        if not best:
            reason = f"No long-form topic met minimum quality threshold ({min_score}+); rescheduled cleanly."
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO longform_weekly_plan (week_key, opportunity_id, topic, current_step, status, rescheduled_reason, updated_at)
                    VALUES (?, '', '', 'waiting_topic', 'rescheduled', ?, ?)
                    """,
                    (wk, reason, now),
                )
            return {"week_key": wk, "status": "rescheduled", "reason": reason}

        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO longform_weekly_plan (week_key, opportunity_id, topic, current_step, status, rescheduled_reason, updated_at)
                VALUES (?, ?, ?, 'topic_selected', 'in_progress', '', ?)
                """,
                (wk, best["opportunity_id"], best["topic"], now),
            )
        return {"week_key": wk, "status": "in_progress", "current_step": "topic_selected", "opportunity": best}

    def advance_step(self, week_key: str, new_step: str, video_id: str = "") -> Dict[str, Any]:
        if new_step not in WEEKLY_STEPS:
            raise ValueError(f"Invalid weekly step: {new_step}")
        now = datetime.now(timezone.utc).isoformat()
        status = "published" if new_step in ("published", "measured", "learned") else ("scheduled" if new_step == "scheduled" else "in_progress")
        with self._connect() as conn:
            conn.execute(
                "UPDATE longform_weekly_plan SET current_step=?, status=?, video_id=COALESCE(NULLIF(?, ''), video_id), updated_at=? WHERE week_key=?",
                (new_step, status, video_id, now, week_key),
            )
            r = conn.execute("SELECT * FROM longform_weekly_plan WHERE week_key = ?", (week_key,)).fetchone()
            return dict(r) if r else {}

    def get_weekly_status(self) -> Dict[str, Any]:
        wk = self.current_week_key()
        with self._connect() as conn:
            cur = conn.execute("SELECT * FROM longform_weekly_plan WHERE week_key = ?", (wk,)).fetchone()
            hist = conn.execute("SELECT * FROM longform_weekly_plan ORDER BY week_key DESC LIMIT 8").fetchall()
        return {
            "weekly_target": 1,
            "current_week": wk,
            "plan": dict(cur) if cur else None,
            "history": [dict(h) for h in hist],
        }
