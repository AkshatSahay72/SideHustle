"""Long-Form Content Workflow & Shorts-to-Long-Form Bridge (Phase 6).

Extends `logs/growth_intelligence.db` with long-form opportunity discovery,
outline/script briefs, and separate long-form analytics while sharing the same
channel calendar, TTS, rendering, and PublishingQueue infrastructure.
"""

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.analytics.growth_db import GROWTH_DB_PATH
from src.intelligence.scoring_engine import MultiDimensionalScorer


class LongFormWorkflowEngine:
    """First-class long-form discovery, planning, and analytics workflow."""

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = Path(db_path or GROWTH_DB_PATH)
        self.scorer = MultiDimensionalScorer()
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
                CREATE TABLE IF NOT EXISTS longform_opportunities (
                    opportunity_id TEXT PRIMARY KEY,
                    source_short_video_id TEXT DEFAULT '',
                    topic TEXT NOT NULL,
                    depth_score REAL DEFAULT 0.0,
                    original_value_score REAL DEFAULT 0.0,
                    estimated_effort_hours REAL DEFAULT 2.0,
                    longform_score REAL DEFAULT 0.0,
                    outline_json TEXT DEFAULT '{}',
                    status TEXT NOT NULL DEFAULT 'candidate',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS longform_videos (
                    video_id TEXT PRIMARY KEY,
                    opportunity_id TEXT DEFAULT '',
                    title TEXT NOT NULL,
                    duration_sec REAL DEFAULT 0.0,
                    impressions INTEGER,
                    ctr_pct REAL,
                    watch_time_hours REAL,
                    avg_view_duration_sec REAL,
                    avg_pct_viewed REAL,
                    views INTEGER DEFAULT 0,
                    likes INTEGER DEFAULT 0,
                    comments INTEGER DEFAULT 0,
                    subscribers_gained INTEGER,
                    returning_viewers INTEGER,
                    traffic_sources_json TEXT DEFAULT '{}',
                    retention_curve_json TEXT DEFAULT '[]',
                    updated_at TEXT NOT NULL
                );
                """
            )

    def evaluate_shorts_for_longform(self, min_views: int = 30, limit: int = 5) -> List[Dict[str, Any]]:
        """Identifies high-performing Shorts with enough depth to expand into long-form."""
        now = datetime.now(timezone.utc).isoformat()
        created: List[Dict[str, Any]] = []
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT ce.video_id, ce.title, ce.niche, s.views, s.avg_pct_viewed, s.likes, s.comments, s.subscribers_gained
                FROM clip_evaluations ce
                INNER JOIN (
                    SELECT a.* FROM analytics_snapshots a
                    INNER JOIN (SELECT video_id, MAX(id) AS max_id FROM analytics_snapshots GROUP BY video_id) m
                    ON a.id = m.max_id
                ) s ON ce.video_id = s.video_id
                WHERE s.views >= ?
                ORDER BY s.views DESC, s.likes DESC
                LIMIT ?
                """,
                (int(min_views), int(limit) * 2),
            ).fetchall()

            for r in rows:
                if len(created) >= limit:
                    break
                vid = r["video_id"]
                existing = conn.execute("SELECT opportunity_id FROM longform_opportunities WHERE source_short_video_id = ?", (vid,)).fetchone()
                if existing:
                    continue
                topic = (r["title"] or r["niche"] or "Topic").replace("#Shorts", "").replace("#shorts", "").strip()
                views = int(r["views"] or 0)
                likes = int(r["likes"] or 0)
                comments = int(r["comments"] or 0)

                depth_score = round(min(100.0, 55.0 + len(topic.split()) * 3.0 + (15.0 if comments > 0 else 0.0)), 1)
                orig_score = round(min(100.0, 65.0 + (10.0 if likes > 0 else 0.0)), 1)
                scored = self.scorer.score_candidate(
                    {
                        "view_discovery": min(100.0, 45.0 + (views / 100.0) * 20.0),
                        "retention": float(r["avg_pct_viewed"] or 60.0),
                        "engagement": min(100.0, 50.0 + ((likes + comments) / max(1, views)) * 500.0),
                        "subscriber_conversion": min(100.0, 55.0 + (int(r["subscribers_gained"] or 0) * 10.0)),
                        "storytelling": depth_score,
                        "originality_compliance": orig_score,
                        "context_completeness": 75.0,
                        "confidence": 65.0,
                    },
                    content_format="long_form",
                )
                oid = f"lf_{uuid.uuid4().hex[:10]}"
                outline = {
                    "hook_plan": f"Open with the core question/stake behind: {topic}",
                    "sections": ["Setup & Context", "Core Story / Breakdown", "Evidence & Analysis", "Takeaway & Continuity"],
                    "narration_note": "Supports English or Roman Hinglish via existing approved TTS engine.",
                }
                conn.execute(
                    """
                    INSERT INTO longform_opportunities (
                        opportunity_id, source_short_video_id, topic, depth_score, original_value_score,
                        estimated_effort_hours, longform_score, outline_json, status, created_at
                    ) VALUES (?, ?, ?, ?, ?, 2.5, ?, ?, 'candidate', ?)
                    """,
                    (oid, vid, topic, depth_score, orig_score, scored["composite_score"], json.dumps(outline), now),
                )
                created.append({"opportunity_id": oid, "source_short_video_id": vid, "topic": topic, "longform_score": scored["composite_score"], "outline": outline})
        return created

    def list_opportunities(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM longform_opportunities ORDER BY longform_score DESC, created_at DESC LIMIT ?", (int(limit),)).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["outline"] = json.loads(d.pop("outline_json", "{}") or "{}")
                out.append(d)
            return out

    def record_longform_metrics(self, data: Dict[str, Any]) -> Dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO longform_videos (
                    video_id, opportunity_id, title, duration_sec, impressions, ctr_pct,
                    watch_time_hours, avg_view_duration_sec, avg_pct_viewed, views, likes,
                    comments, subscribers_gained, returning_viewers, traffic_sources_json,
                    retention_curve_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(data["video_id"]),
                    str(data.get("opportunity_id") or ""),
                    str(data.get("title") or ""),
                    float(data.get("duration_sec") or 0.0),
                    data.get("impressions"),
                    data.get("ctr_pct"),
                    data.get("watch_time_hours"),
                    data.get("avg_view_duration_sec"),
                    data.get("avg_pct_viewed"),
                    int(data.get("views") or 0),
                    int(data.get("likes") or 0),
                    int(data.get("comments") or 0),
                    data.get("subscribers_gained"),
                    data.get("returning_viewers"),
                    json.dumps(data.get("traffic_sources") or {}),
                    json.dumps(data.get("retention_curve") or []),
                    now,
                ),
            )
        return {"status": "recorded", "video_id": data["video_id"], "updated_at": now}
