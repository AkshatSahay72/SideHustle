"""Persistent Learning Repository, Structured Discoveries & Data Science Export.

Stores full per-video experiment metadata, structured discovery records
(distinguishing observed facts, statistical patterns, AI hypotheses, and confirmed findings),
privacy-safe aggregate comment insights, and CSV/Parquet dataset exports.
"""

import csv
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.analytics.growth_db import GROWTH_DB_PATH
from src.utils.config import LOGS_DIR
from src.utils.logger import logger

EXPORTS_DIR = LOGS_DIR / "exports"


class PersistentLearningRepository:
    """SQLite-backed experiment ledger, discovery journal, and dataset exporter."""

    VALID_RECORD_TYPES = ("observed_fact", "statistical_pattern", "ai_hypothesis", "confirmed_finding")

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
                CREATE TABLE IF NOT EXISTS published_experiments (
                    video_id TEXT PRIMARY KEY,
                    published_at TEXT NOT NULL,
                    topic TEXT NOT NULL,
                    content_category TEXT NOT NULL,
                    presentation_format TEXT NOT NULL,
                    emotional_theme TEXT DEFAULT '',
                    target_audience TEXT DEFAULT '',
                    hook_type TEXT DEFAULT '',
                    storytelling_structure TEXT DEFAULT '',
                    narration_language TEXT DEFAULT 'en',
                    narration_profile TEXT DEFAULT '',
                    duration_sec REAL DEFAULT 0.0,
                    background_visual_type TEXT DEFAULT '',
                    publish_slot TEXT DEFAULT '',
                    experiment_id TEXT DEFAULT '',
                    hypothesis TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS learning_discoveries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    record_type TEXT NOT NULL,
                    observation TEXT NOT NULL,
                    hypothesis TEXT NOT NULL,
                    supporting_videos_json TEXT NOT NULL,
                    observation_count INTEGER DEFAULT 0,
                    metrics_json TEXT NOT NULL,
                    confidence_level REAL DEFAULT 0.0,
                    confounding_factors TEXT DEFAULT '',
                    discovered_at TEXT NOT NULL,
                    retested INTEGER DEFAULT 0,
                    still_valid INTEGER DEFAULT 1
                );

                CREATE TABLE IF NOT EXISTS comment_theme_insights (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    video_id TEXT NOT NULL,
                    themes_json TEXT NOT NULL,
                    questions_json TEXT NOT NULL,
                    reactions_summary TEXT DEFAULT '',
                    future_requests_json TEXT NOT NULL,
                    comment_count INTEGER DEFAULT 0,
                    analyzed_at TEXT NOT NULL
                );
                """
            )

    def record_published_experiment(self, meta: Dict[str, Any]):
        """Records full metadata and experiment hypothesis for a published video."""
        vid = str(meta.get("video_id") or "").strip()
        if not vid:
            raise ValueError("video_id is required to record published experiment")
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO published_experiments (
                    video_id, published_at, topic, content_category, presentation_format,
                    emotional_theme, target_audience, hook_type, storytelling_structure,
                    narration_language, narration_profile, duration_sec, background_visual_type,
                    publish_slot, experiment_id, hypothesis, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    vid,
                    meta.get("published_at") or now,
                    meta.get("topic", ""),
                    meta.get("content_category", ""),
                    meta.get("presentation_format", "short_commentary"),
                    meta.get("emotional_theme", ""),
                    meta.get("target_audience", ""),
                    meta.get("hook_type", ""),
                    meta.get("storytelling_structure", ""),
                    meta.get("narration_language", "en"),
                    meta.get("narration_profile", ""),
                    float(meta.get("duration_sec", 0.0) or 0.0),
                    meta.get("background_visual_type", ""),
                    meta.get("publish_slot", ""),
                    meta.get("experiment_id", ""),
                    meta.get("hypothesis", ""),
                    now,
                ),
            )

    def get_recent_publishing_history(self, limit: int = 15) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM published_experiments ORDER BY published_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def save_learning_discovery(self, record: Dict[str, Any]) -> int:
        """Persists a structured discovery (preserving failed experiments too)."""
        rec_type = str(record.get("record_type", "ai_hypothesis"))
        if rec_type not in self.VALID_RECORD_TYPES:
            raise ValueError(f"Invalid record_type '{rec_type}'; expected one of {self.VALID_RECORD_TYPES}")

        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO learning_discoveries (
                    record_type, observation, hypothesis, supporting_videos_json,
                    observation_count, metrics_json, confidence_level, confounding_factors,
                    discovered_at, retested, still_valid
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec_type,
                    record.get("observation", ""),
                    record.get("hypothesis", ""),
                    json.dumps(record.get("supporting_videos") or []),
                    int(record.get("observation_count", 0) or 0),
                    json.dumps(record.get("metrics") or {}),
                    float(record.get("confidence_level", 0.0) or 0.0),
                    record.get("confounding_factors", ""),
                    record.get("discovered_at") or now,
                    1 if record.get("retested", False) else 0,
                    1 if record.get("still_valid", True) else 0,
                ),
            )
            return int(cur.lastrowid)

    @staticmethod
    def analyze_comment_themes(video_id: str, comments: List[str]) -> Dict[str, Any]:
        """
        Extracts privacy-safe aggregate comment themes without profiling individual viewers.
        Redacts @handles and email addresses before analysis.
        """
        redacted = [
            re.sub(r"@[A-Za-z0-9_.-]+|\S+@\S+\.\S+", "[user]", str(c or "").strip())
            for c in comments
            if str(c or "").strip()
        ]
        questions = [c for c in redacted if "?" in c][:5]
        requests_list = [
            c for c in redacted if any(k in c.lower() for k in ("part 2", "next", "make a video", "do more", "please cover"))
        ][:5]

        pos_hits = sum(1 for c in redacted if any(w in c.lower() for w in ("love", "great", "relatable", "true", "best", "subscribed", "amazing")))
        neg_hits = sum(1 for c in redacted if any(w in c.lower() for w in ("boring", "fake", "clickbait", "disagree", "bad", "stop")))

        return {
            "video_id": video_id,
            "comment_count": len(redacted),
            "questions": questions,
            "future_requests": requests_list,
            "reactions_summary": f"positive_signals={pos_hits}, critical_signals={neg_hits}",
            "themes": ["audience_questions" if questions else "general_discussion"],
        }

    def generate_learning_report(self) -> Dict[str, Any]:
        """Generates a structured summary across formats, categories, and hypotheses."""
        with self._connect() as conn:
            exp_rows = conn.execute(
                """
                SELECT pe.*, s.views, s.engaged_views, s.stayed_to_watch_pct,
                       s.avg_pct_viewed, s.likes, s.comments, s.shares, s.subscribers_gained
                FROM published_experiments pe
                LEFT JOIN (
                    SELECT a.*
                    FROM analytics_snapshots a
                    INNER JOIN (
                        SELECT video_id, MAX(id) AS max_id FROM analytics_snapshots GROUP BY video_id
                    ) m ON a.id = m.max_id
                ) s ON pe.video_id = s.video_id
                """
            ).fetchall()
            discoveries = [
                dict(r) for r in conn.execute("SELECT * FROM learning_discoveries ORDER BY id DESC").fetchall()
            ]

        by_format: Dict[str, Dict[str, Any]] = {}
        by_category: Dict[str, Dict[str, Any]] = {}
        for r in exp_rows:
            d = dict(r)
            views = int(d.get("views") or 0)
            subs = int(d.get("subscribers_gained") or 0)
            likes = int(d.get("likes") or 0)
            for key_col, bucket_map in (("presentation_format", by_format), ("content_category", by_category)):
                k = str(d.get(key_col) or "unknown")
                b = bucket_map.setdefault(k, {"videos": 0, "views": 0, "likes": 0, "subs": 0})
                b["videos"] += 1
                b["views"] += views
                b["likes"] += likes
                b["subs"] += subs

        for b_map in (by_format, by_category):
            for k, b in b_map.items():
                v = max(1, b["views"])
                b["likes_per_1k"] = round((b["likes"] / v) * 1000.0, 2)
                b["subs_per_1k"] = round((b["subs"] / v) * 1000.0, 2)

        successful = [d for d in discoveries if d.get("still_valid") == 1]
        failed = [d for d in discoveries if d.get("still_valid") == 0]
        return {
            "total_experiments": len(exp_rows),
            "by_format": by_format,
            "by_category": by_category,
            "successful_hypotheses": successful[:10],
            "failed_hypotheses": failed[:10],
        }

    def export_learning_dataset(self, output_dir: Optional[Path] = None) -> Dict[str, Any]:
        """Exports joined experiment + metrics dataset to CSV (and Parquet if pyarrow/pandas available)."""
        out_dir = Path(output_dir or EXPORTS_DIR)
        out_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        csv_path = out_dir / f"sidehustle_learning_{ts}.csv"

        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT pe.video_id, pe.published_at, pe.topic, pe.content_category,
                       pe.presentation_format, pe.emotional_theme, pe.hook_type,
                       pe.narration_language, pe.duration_sec, pe.experiment_id, pe.hypothesis,
                       s.views, s.engaged_views, s.stayed_to_watch_pct, s.avg_pct_viewed,
                       s.likes, s.comments, s.shares, s.subscribers_gained, s.returning_viewers
                FROM published_experiments pe
                LEFT JOIN (
                    SELECT a.*
                    FROM analytics_snapshots a
                    INNER JOIN (
                        SELECT video_id, MAX(id) AS max_id FROM analytics_snapshots GROUP BY video_id
                    ) m ON a.id = m.max_id
                ) s ON pe.video_id = s.video_id
                ORDER BY pe.published_at DESC
                """
            ).fetchall()

        records = [dict(r) for r in rows]
        fieldnames = list(records[0].keys()) if records else [
            "video_id", "published_at", "topic", "content_category", "presentation_format",
            "emotional_theme", "hook_type", "narration_language", "duration_sec",
            "experiment_id", "hypothesis", "views", "engaged_views", "stayed_to_watch_pct",
            "avg_pct_viewed", "likes", "comments", "shares", "subscribers_gained", "returning_viewers",
        ]
        with open(csv_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(records)

        parquet_path = None
        try:
            import pandas as pd
            pq_candidate = out_dir / f"sidehustle_learning_{ts}.parquet"
            pd.DataFrame(records).to_parquet(pq_candidate, index=False)
            parquet_path = str(pq_candidate.resolve())
        except Exception:
            pass

        return {
            "row_count": len(records),
            "csv_path": str(csv_path.resolve()),
            "parquet_path": parquet_path,
        }
