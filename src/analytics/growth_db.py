"""SQLite Growth Intelligence & Analytics Feedback Store

Stores clip evaluations, append-only historical YouTube analytics snapshots,
series follow-up ideas, configurable scoring weights, and cached LLM evaluations.
"""

import json
import sqlite3
import hashlib
from pathlib import Path
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional

from src.utils.config import LOGS_DIR
from src.utils.logger import logger

GROWTH_DB_PATH = LOGS_DIR / "growth_intelligence.db"

DEFAULT_WEIGHTS: Dict[str, float] = {
    "viral": 0.20,
    "retention": 0.20,
    "audience_fit": 0.15,
    "subscriber": 0.15,
    "originality": 0.15,
    "engagement": 0.10,
    "series": 0.05,
}

DEFAULT_PILLAR_ALLOCATIONS: Dict[str, float] = {
    "Relatable real-life situations and emotions": 0.35,
    "Movie storytelling, character analysis and meaningful scenes": 0.25,
    "Creator and podcast moments": 0.20,
    "Gaming, internet culture, technology and experimental content": 0.20,
}

NICHE_TO_PILLAR: Dict[str, str] = {
    "Relatable Life & Emotions": "Relatable real-life situations and emotions",
    "Human Psychology & Growth": "Relatable real-life situations and emotions",
    "Relationships & Real Talk": "Relatable real-life situations and emotions",
    "Cinema & Emotional Stories": "Movie storytelling, character analysis and meaningful scenes",
    "Movie Analysis & Storytelling": "Movie storytelling, character analysis and meaningful scenes",
    "Podcasts & Debates": "Creator and podcast moments",
    "Comedy & IRL": "Creator and podcast moments",
    "Gaming & Chaos": "Gaming, internet culture, technology and experimental content",
    "Tech & AI": "Gaming, internet culture, technology and experimental content",
    "Business & Mindset": "Creator and podcast moments",
    "General & Viral": "Gaming, internet culture, technology and experimental content",
}


def map_niche_to_pillar(niche: str) -> str:
    return NICHE_TO_PILLAR.get(niche, "Experimental content")


class GrowthDatabase:
    """Thread-safe lightweight SQLite wrapper for Growth Intelligence persistence."""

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
                CREATE TABLE IF NOT EXISTS clip_evaluations (
                    clip_key TEXT PRIMARY KEY,
                    video_id TEXT,
                    source_video_id TEXT,
                    title TEXT,
                    niche TEXT,
                    hook_type TEXT,
                    duration_sec REAL,
                    predicted_viral REAL,
                    predicted_retention REAL,
                    predicted_audience_identity REAL,
                    predicted_subscriber REAL,
                    predicted_engagement REAL,
                    predicted_series REAL,
                    composite_score REAL,
                    rights_verified INTEGER DEFAULT 1,
                    originality_score REAL DEFAULT 100.0,
                    is_duplicate INTEGER DEFAULT 0,
                    eligible_for_publish INTEGER DEFAULT 1,
                    is_estimate INTEGER DEFAULT 1,
                    reason_to_subscribe TEXT,
                    discussion_question TEXT,
                    evaluation_json TEXT,
                    created_at TEXT
                );

                CREATE TABLE IF NOT EXISTS analytics_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    video_id TEXT NOT NULL,
                    snapshot_ts TEXT NOT NULL,
                    views INTEGER DEFAULT 0,
                    engaged_views INTEGER,
                    stayed_to_watch_pct REAL,
                    avg_pct_viewed REAL,
                    likes INTEGER DEFAULT 0,
                    comments INTEGER DEFAULT 0,
                    shares INTEGER,
                    subscribers_gained INTEGER,
                    subscribers_lost INTEGER,
                    returning_viewers INTEGER,
                    source TEXT DEFAULT 'youtube_data_api'
                );

                CREATE INDEX IF NOT EXISTS idx_snapshots_video_ts
                ON analytics_snapshots(video_id, snapshot_ts);

                CREATE TABLE IF NOT EXISTS series_ideas (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    parent_video_id TEXT UNIQUE,
                    niche TEXT,
                    topic TEXT,
                    series_consistency REAL,
                    ideas_json TEXT,
                    follow_up_clips_json TEXT,
                    created_at TEXT
                );

                CREATE TABLE IF NOT EXISTS scoring_weights (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    viral REAL NOT NULL,
                    retention REAL NOT NULL,
                    audience_identity REAL NOT NULL,
                    subscriber REAL NOT NULL,
                    engagement REAL NOT NULL,
                    series REAL NOT NULL,
                    calibrated_samples INTEGER DEFAULT 0,
                    calibration_note TEXT,
                    updated_at TEXT
                );

                CREATE TABLE IF NOT EXISTS pillar_allocations (
                    pillar TEXT PRIMARY KEY,
                    allocation REAL NOT NULL,
                    updated_at TEXT
                );

                CREATE TABLE IF NOT EXISTS llm_eval_cache (
                    cache_key TEXT PRIMARY KEY,
                    eval_type TEXT,
                    result_json TEXT,
                    created_at TEXT
                );

                CREATE TABLE IF NOT EXISTS uploaded_clips (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_video_id TEXT DEFAULT '',
                    normalized_title TEXT DEFAULT '',
                    file_hash TEXT DEFAULT '',
                    youtube_video_id TEXT DEFAULT '',
                    uploaded_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_uploaded_source_id ON uploaded_clips(source_video_id);
                CREATE INDEX IF NOT EXISTS idx_uploaded_norm_title ON uploaded_clips(normalized_title);
                CREATE INDEX IF NOT EXISTS idx_uploaded_file_hash ON uploaded_clips(file_hash);
                """
            )
            # Safe incremental column migrations for existing SQLite DBs
            for stmt in (
                "ALTER TABLE scoring_weights ADD COLUMN originality REAL DEFAULT 0.15",
                "ALTER TABLE clip_evaluations ADD COLUMN content_pillar TEXT DEFAULT 'Creator and podcast moments'",
                "ALTER TABLE clip_evaluations ADD COLUMN permissions_ok INTEGER DEFAULT 1",
                "ALTER TABLE clip_evaluations ADD COLUMN policy_compliant INTEGER DEFAULT 1",
                "ALTER TABLE series_ideas ADD COLUMN why_performed_well TEXT DEFAULT ''",
                "ALTER TABLE series_ideas ADD COLUMN recurring_opportunity TEXT DEFAULT ''",
                "ALTER TABLE uploaded_clips ADD COLUMN content_origin TEXT NOT NULL DEFAULT 'REGULAR'",
                "ALTER TABLE uploaded_clips ADD COLUMN campaign_id TEXT DEFAULT ''",
                "ALTER TABLE analytics_snapshots ADD COLUMN content_origin TEXT NOT NULL DEFAULT 'REGULAR'",
                "ALTER TABLE analytics_snapshots ADD COLUMN campaign_id TEXT DEFAULT ''",
                "ALTER TABLE clip_evaluations ADD COLUMN content_origin TEXT NOT NULL DEFAULT 'REGULAR'",
                "ALTER TABLE clip_evaluations ADD COLUMN campaign_id TEXT DEFAULT ''",
            ):
                try:
                    conn.execute(stmt)
                except sqlite3.OperationalError:
                    pass

            now = datetime.now(timezone.utc).isoformat()
            cur = conn.execute("SELECT COUNT(*) FROM scoring_weights WHERE id = 1")
            if cur.fetchone()[0] == 0:
                conn.execute(
                    """
                    INSERT INTO scoring_weights
                    (id, viral, retention, audience_identity, subscriber, originality, engagement, series, calibrated_samples, calibration_note, updated_at)
                    VALUES (1, ?, ?, ?, ?, ?, ?, ?, 0, 'Growth Score v2 defaults (20/20/15/15/15/10/5)', ?)
                    """,
                    (
                        DEFAULT_WEIGHTS["viral"],
                        DEFAULT_WEIGHTS["retention"],
                        DEFAULT_WEIGHTS["audience_fit"],
                        DEFAULT_WEIGHTS["subscriber"],
                        DEFAULT_WEIGHTS["originality"],
                        DEFAULT_WEIGHTS["engagement"],
                        DEFAULT_WEIGHTS["series"],
                        now,
                    ),
                )
            else:
                # Upgrade uncalibrated v1 default row cleanly to v2 defaults
                row = conn.execute("SELECT calibrated_samples, calibration_note FROM scoring_weights WHERE id = 1").fetchone()
                if row and int(row["calibrated_samples"] or 0) == 0 and "25/20/20" in (row["calibration_note"] or ""):
                    conn.execute(
                        """
                        UPDATE scoring_weights
                        SET viral=?, retention=?, audience_identity=?, subscriber=?, originality=?, engagement=?, series=?,
                            calibration_note='Growth Score v2 defaults (20/20/15/15/15/10/5)', updated_at=?
                        WHERE id = 1
                        """,
                        (
                            DEFAULT_WEIGHTS["viral"],
                            DEFAULT_WEIGHTS["retention"],
                            DEFAULT_WEIGHTS["audience_fit"],
                            DEFAULT_WEIGHTS["subscriber"],
                            DEFAULT_WEIGHTS["originality"],
                            DEFAULT_WEIGHTS["engagement"],
                            DEFAULT_WEIGHTS["series"],
                            now,
                        ),
                    )

            for pillar, alloc in DEFAULT_PILLAR_ALLOCATIONS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO pillar_allocations (pillar, allocation, updated_at) VALUES (?, ?, ?)",
                    (pillar, alloc, now),
                )

    @staticmethod
    def make_cache_key(eval_type: str, payload: str) -> str:
        digest = hashlib.sha256(f"{eval_type}:{payload}".encode("utf-8")).hexdigest()
        return digest

    def get_cached_eval(self, cache_key: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT result_json FROM llm_eval_cache WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
            if row and row["result_json"]:
                try:
                    return json.loads(row["result_json"])
                except Exception:
                    return None
        return None

    def set_cached_eval(self, cache_key: str, eval_type: str, result: Dict[str, Any]):
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO llm_eval_cache (cache_key, eval_type, result_json, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (cache_key, eval_type, json.dumps(result, ensure_ascii=False), now),
            )

    def get_weights(self) -> Dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM scoring_weights WHERE id = 1").fetchone()
            if not row:
                return dict(DEFAULT_WEIGHTS)
            aud_fit = float(row["audience_identity"])
            orig_w = float(row["originality"]) if "originality" in row.keys() and row["originality"] is not None else DEFAULT_WEIGHTS["originality"]
            return {
                "viral": float(row["viral"]),
                "retention": float(row["retention"]),
                "audience_fit": aud_fit,
                "audience_identity": aud_fit,
                "subscriber": float(row["subscriber"]),
                "originality": orig_w,
                "engagement": float(row["engagement"]),
                "series": float(row["series"]),
                "calibrated_samples": int(row["calibrated_samples"] or 0),
                "calibration_note": row["calibration_note"] or "",
                "updated_at": row["updated_at"] or "",
            }

    def update_weights(self, new_weights: Dict[str, float], note: str = "Manual update", calibrated_samples: Optional[int] = None) -> Dict[str, Any]:
        keys = ("viral", "retention", "audience_fit", "subscriber", "originality", "engagement", "series")
        cur_w = self.get_weights()
        if "audience_identity" in new_weights and "audience_fit" not in new_weights:
            new_weights = {**new_weights, "audience_fit": new_weights["audience_identity"]}
        merged = {k: float(new_weights.get(k, cur_w.get(k, DEFAULT_WEIGHTS[k]))) for k in keys}
        total = sum(max(0.0, v) for v in merged.values())
        if total <= 0:
            merged = dict(DEFAULT_WEIGHTS)
        else:
            merged = {k: round(max(0.0, v) / total, 4) for k, v in merged.items()}

        samples = calibrated_samples if calibrated_samples is not None else cur_w.get("calibrated_samples", 0)
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE scoring_weights
                SET viral=?, retention=?, audience_identity=?, subscriber=?, originality=?, engagement=?, series=?,
                    calibrated_samples=?, calibration_note=?, updated_at=?
                WHERE id = 1
                """,
                (
                    merged["viral"],
                    merged["retention"],
                    merged["audience_fit"],
                    merged["subscriber"],
                    merged["originality"],
                    merged["engagement"],
                    merged["series"],
                    samples,
                    note,
                    now,
                ),
            )
        return self.get_weights()

    def get_pillar_allocations(self) -> Dict[str, float]:
        with self._connect() as conn:
            rows = conn.execute("SELECT pillar, allocation FROM pillar_allocations").fetchall()
            if not rows:
                return dict(DEFAULT_PILLAR_ALLOCATIONS)
            return {str(r["pillar"]): float(r["allocation"]) for r in rows}

    def update_pillar_allocations(self, new_allocs: Dict[str, float]) -> Dict[str, float]:
        cur = self.get_pillar_allocations()
        merged = {p: max(0.0, float(new_allocs.get(p, cur.get(p, 0.0)))) for p in DEFAULT_PILLAR_ALLOCATIONS}
        total = sum(merged.values())
        if total <= 0:
            merged = dict(DEFAULT_PILLAR_ALLOCATIONS)
        else:
            merged = {p: round(v / total, 4) for p, v in merged.items()}
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            for p, v in merged.items():
                conn.execute(
                    "INSERT OR REPLACE INTO pillar_allocations (pillar, allocation, updated_at) VALUES (?, ?, ?)",
                    (p, v, now),
                )
        return self.get_pillar_allocations()

    def save_clip_evaluation(self, record: Dict[str, Any]) -> str:
        clip_key = record.get("clip_key") or self.make_cache_key(
            "clip",
            f"{record.get('source_video_id', '')}:{record.get('title', '')}:{record.get('duration_sec', 0)}",
        )
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO clip_evaluations (
                    clip_key, video_id, source_video_id, title, niche, content_pillar, hook_type, duration_sec,
                    predicted_viral, predicted_retention, predicted_audience_identity,
                    predicted_subscriber, predicted_engagement, predicted_series, composite_score,
                    rights_verified, originality_score, is_duplicate, permissions_ok, policy_compliant,
                    eligible_for_publish, is_estimate, reason_to_subscribe, discussion_question, evaluation_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    clip_key,
                    record.get("video_id"),
                    record.get("source_video_id"),
                    record.get("title", ""),
                    record.get("niche", "General & Viral"),
                    record.get("content_pillar") or map_niche_to_pillar(record.get("niche", "General & Viral")),
                    record.get("hook_type", "curiosity"),
                    float(record.get("duration_sec", 0.0)),
                    float(record.get("predicted_viral", 0.0)),
                    float(record.get("predicted_retention", 0.0)),
                    float(record.get("predicted_audience_identity", 0.0)),
                    float(record.get("predicted_subscriber", 0.0)),
                    float(record.get("predicted_engagement", 0.0)),
                    float(record.get("predicted_series", 0.0)),
                    float(record.get("composite_score", 0.0)),
                    1 if record.get("rights_verified", True) else 0,
                    float(record.get("originality_score", 100.0)),
                    1 if record.get("is_duplicate", False) else 0,
                    1 if record.get("permissions_ok", True) else 0,
                    1 if record.get("policy_compliant", True) else 0,
                    1 if record.get("eligible_for_publish", True) else 0,
                    1 if record.get("is_estimate", True) else 0,
                    record.get("reason_to_subscribe", ""),
                    record.get("discussion_question", ""),
                    json.dumps(record.get("evaluation", {}), ensure_ascii=False),
                    now,
                ),
            )
        return clip_key

    def link_uploaded_video(self, clip_key: str, youtube_video_id: str):
        if not clip_key or not youtube_video_id:
            return
        with self._connect() as conn:
            conn.execute(
                "UPDATE clip_evaluations SET video_id = ? WHERE clip_key = ?",
                (youtube_video_id, clip_key),
            )

    @staticmethod
    def _normalize_title(title: str) -> str:
        import re as _re
        t = _re.sub(r"#shorts\b", "", (title or ""), flags=_re.IGNORECASE)
        t = _re.sub(r"[^a-z0-9]+", " ", t.lower()).strip()
        return t

    def record_uploaded_clip(
        self,
        source_video_id: str = "",
        title: str = "",
        file_hash: str = "",
        youtube_video_id: str = "",
    ):
        """Persists an uploaded clip fingerprint to prevent duplicate posting."""
        norm_title = self._normalize_title(title)
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO uploaded_clips (
                    source_video_id, normalized_title, file_hash, youtube_video_id, uploaded_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (source_video_id or "", norm_title, file_hash or "", youtube_video_id or "", now),
            )

    def is_duplicate_source_clip(self, source_video_id: str, title: str, file_hash: str = "") -> bool:
        norm_title = self._normalize_title(title)
        src_id = (source_video_id or "").strip()
        fhash = (file_hash or "").strip()
        if not src_id and not norm_title and not fhash:
            return False
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) FROM clip_evaluations
                WHERE video_id IS NOT NULL AND (
                    (source_video_id = ? AND source_video_id != '')
                    OR (LOWER(title) = LOWER(?) AND ? != '')
                )
                """,
                (src_id, title or "", title or ""),
            ).fetchone()
            if row and row[0] > 0:
                return True

            row2 = conn.execute(
                """
                SELECT COUNT(*) FROM uploaded_clips
                WHERE (source_video_id = ? AND source_video_id != '')
                   OR (normalized_title = ? AND normalized_title != '')
                   OR (file_hash = ? AND file_hash != '')
                """,
                (src_id, norm_title, fhash),
            ).fetchone()
            if row2 and row2[0] > 0:
                return True
        return False

    def record_analytics_snapshot(self, snap: Dict[str, Any]):
        """Appends a new historical analytics snapshot, skipping identical duplicates within 6 hours."""
        video_id = snap.get("video_id")
        if not video_id:
            return
        ts = snap.get("snapshot_ts") or datetime.now(timezone.utc).isoformat()
        views = int(snap.get("views", 0) or 0)
        likes = int(snap.get("likes", 0) or 0)
        comments = int(snap.get("comments", 0) or 0)
        shares = snap.get("shares")
        subs_gained = snap.get("subscribers_gained")
        avg_pct = snap.get("avg_pct_viewed")

        with self._connect() as conn:
            prev = conn.execute(
                """
                SELECT snapshot_ts, views, likes, comments, shares, subscribers_gained, avg_pct_viewed
                FROM analytics_snapshots
                WHERE video_id = ?
                ORDER BY id DESC LIMIT 1
                """,
                (video_id,),
            ).fetchone()
            if prev:
                same_metrics = (
                    int(prev["views"] or 0) == views
                    and int(prev["likes"] or 0) == likes
                    and int(prev["comments"] or 0) == comments
                    and prev["shares"] == shares
                    and prev["subscribers_gained"] == subs_gained
                    and prev["avg_pct_viewed"] == avg_pct
                )
                if same_metrics:
                    try:
                        p_dt = datetime.fromisoformat(str(prev["snapshot_ts"]).replace("Z", "+00:00"))
                        c_dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
                        if p_dt.tzinfo is None:
                            p_dt = p_dt.replace(tzinfo=timezone.utc)
                        if c_dt.tzinfo is None:
                            c_dt = c_dt.replace(tzinfo=timezone.utc)
                        if abs((c_dt - p_dt).total_seconds()) < 21600:
                            return
                    except Exception:
                        pass

            conn.execute(
                """
                INSERT INTO analytics_snapshots (
                    video_id, snapshot_ts, views, engaged_views, stayed_to_watch_pct,
                    avg_pct_viewed, likes, comments, shares, subscribers_gained,
                    subscribers_lost, returning_viewers, source
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    video_id,
                    ts,
                    views,
                    snap.get("engaged_views"),
                    snap.get("stayed_to_watch_pct"),
                    avg_pct,
                    likes,
                    comments,
                    shares,
                    subs_gained,
                    snap.get("subscribers_lost"),
                    snap.get("returning_viewers"),
                    snap.get("source", "youtube_data_api"),
                ),
            )

    def save_series_ideas(
        self,
        parent_video_id: str,
        niche: str,
        topic: str,
        series_consistency: float,
        ideas: List[str],
        follow_up_clips: List[str],
        why_performed_well: str = "",
        recurring_opportunity: str = "",
    ):
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO series_ideas
                (parent_video_id, niche, topic, series_consistency, ideas_json, follow_up_clips_json, why_performed_well, recurring_opportunity, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    parent_video_id,
                    niche,
                    topic,
                    float(series_consistency),
                    json.dumps(ideas, ensure_ascii=False),
                    json.dumps(follow_up_clips, ensure_ascii=False),
                    why_performed_well,
                    recurring_opportunity,
                    now,
                ),
            )

    def has_series_ideas(self, parent_video_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM series_ideas WHERE parent_video_id = ?",
                (parent_video_id,),
            ).fetchone()
            return row is not None

    def get_latest_snapshots_map(self) -> Dict[str, Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT s.*
                FROM analytics_snapshots s
                INNER JOIN (
                    SELECT video_id, MAX(id) AS max_id
                    FROM analytics_snapshots
                    GROUP BY video_id
                ) latest ON s.id = latest.max_id
                """
            ).fetchall()
            return {r["video_id"]: dict(r) for r in rows}

    def calibrate_weights_from_snapshots(self, min_samples: int = 8) -> Dict[str, Any]:
        """
        Lightweight empirical calibration once sufficient linked evaluation + snapshot data exists.
        Avoids overfitting on tiny sample sizes.
        """
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT ce.*, s.views, s.likes, s.comments, s.subscribers_gained, s.avg_pct_viewed
                FROM clip_evaluations ce
                INNER JOIN (
                    SELECT a.*
                    FROM analytics_snapshots a
                    INNER JOIN (SELECT video_id, MAX(id) AS max_id FROM analytics_snapshots GROUP BY video_id) m
                    ON a.id = m.max_id
                ) s ON ce.video_id = s.video_id
                """
            ).fetchall()

        if len(rows) < min_samples:
            return self.get_weights()

        # Simple directional adjustment: boost weights whose predicted dimensions correlate with subscribers/views
        subs_total = sum(int(r["subscribers_gained"] or 0) for r in rows)
        avg_ret = sum(float(r["avg_pct_viewed"] or 0) for r in rows) / len(rows)
        weights = dict(DEFAULT_WEIGHTS)
        if subs_total > 0:
            weights["subscriber"] = 0.25
            weights["audience_identity"] = 0.22
            weights["viral"] = 0.23
        if avg_ret > 0 and avg_ret < 70:
            weights["retention"] = 0.25
            weights["viral"] = 0.20

        return self.update_weights(
            weights,
            note=f"Calibrated against {len(rows)} linked video snapshots",
            calibrated_samples=len(rows),
        )

    def get_dashboard_growth_metrics(self, channel_videos: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        """Aggregates all Growth Intelligence KPIs and tables for the dashboard."""
        weights = self.get_weights()
        latest_snaps = self.get_latest_snapshots_map()

        with self._connect() as conn:
            eval_rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM clip_evaluations ORDER BY created_at DESC LIMIT 50"
                ).fetchall()
            ]
            series_rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM series_ideas ORDER BY created_at DESC LIMIT 12"
                ).fetchall()
            ]
            snap_count = conn.execute("SELECT COUNT(*) FROM analytics_snapshots").fetchone()[0]

        # Average predicted scores across evaluated clips
        def _avg(key: str) -> float:
            vals = [float(r[key]) for r in eval_rows if r.get(key) is not None]
            return round(sum(vals) / len(vals), 1) if vals else 0.0

        # Predicted vs actual comparisons
        pred_vs_actual = []
        for r in eval_rows:
            vid = r.get("video_id")
            snap = latest_snaps.get(vid) if vid else None
            if snap:
                pred_vs_actual.append({
                    "video_id": vid,
                    "title": r.get("title", ""),
                    "niche": r.get("niche", ""),
                    "hook_type": r.get("hook_type", ""),
                    "predicted_score": round(float(r.get("composite_score", 0)), 1),
                    "predicted_subscriber": round(float(r.get("predicted_subscriber", 0)), 1),
                    "actual_views": int(snap.get("views", 0) or 0),
                    "actual_likes": int(snap.get("likes", 0) or 0),
                    "actual_comments": int(snap.get("comments", 0) or 0),
                    "actual_subs_gained": snap.get("subscribers_gained"),
                    "actual_avg_pct_viewed": snap.get("avg_pct_viewed"),
                    "stayed_to_watch_pct": snap.get("stayed_to_watch_pct"),
                    "returning_viewers": snap.get("returning_viewers"),
                })

        # Hook type performance breakdown
        hook_stats: Dict[str, Dict[str, Any]] = {}
        for r in eval_rows:
            ht = r.get("hook_type") or "curiosity"
            bucket = hook_stats.setdefault(ht, {"hook_type": ht, "clips": 0, "avg_pred": 0.0, "total_views": 0, "_sum_pred": 0.0})
            bucket["clips"] += 1
            bucket["_sum_pred"] += float(r.get("composite_score", 0))
            vid = r.get("video_id")
            if vid and vid in latest_snaps:
                bucket["total_views"] += int(latest_snaps[vid].get("views", 0) or 0)
        best_hook_type = None
        if hook_stats:
            for b in hook_stats.values():
                b["avg_pred"] = round(b.pop("_sum_pred") / b["clips"], 1)
            best_hook_type = max(hook_stats.values(), key=lambda x: (x["total_views"], x["avg_pred"]))

        # Channel video derived insights (best sub niche, best pillar, subs/1k, 24h/7d/28d, high-view low-sub, returning viewers)
        vids = channel_videos or []
        niche_subs: Dict[str, Dict[str, Any]] = {}
        pillar_perf: Dict[str, Dict[str, Any]] = {}
        high_views_low_sub = []
        returning_viewer_videos = []

        total_channel_views = 0
        total_subs_gained = 0
        now_utc = datetime.now(timezone.utc)
        windows = {
            "24h": {"videos": 0, "views": 0, "likes": 0, "subs_gained": 0},
            "7d": {"videos": 0, "views": 0, "likes": 0, "subs_gained": 0},
            "28d": {"videos": 0, "views": 0, "likes": 0, "subs_gained": 0},
        }

        for v in vids:
            vid = v.get("id")
            snap = latest_snaps.get(vid, {})
            views = int(v.get("views", snap.get("views", 0)) or 0)
            likes = int(v.get("likes", snap.get("likes", 0)) or 0)
            subs_gained = snap.get("subscribers_gained")
            ret_viewers = snap.get("returning_viewers")
            niche = v.get("niche") or "General & Viral"
            pillar = map_niche_to_pillar(niche)

            total_channel_views += views
            total_subs_gained += int(subs_gained or 0)

            nb = niche_subs.setdefault(niche, {"niche": niche, "videos": 0, "views": 0, "subs_gained": 0})
            nb["videos"] += 1
            nb["views"] += views
            nb["subs_gained"] += int(subs_gained or 0)

            pb = pillar_perf.setdefault(pillar, {"pillar": pillar, "videos": 0, "views": 0, "likes": 0, "subs_gained": 0})
            pb["videos"] += 1
            pb["views"] += views
            pb["likes"] += likes
            pb["subs_gained"] += int(subs_gained or 0)

            # 24h / 7d / 28d age bucket comparison
            pub_str = v.get("published_at") or v.get("publish_at") or ""
            if pub_str:
                try:
                    pub_dt = datetime.fromisoformat(pub_str.replace("Z", "+00:00"))
                    age_days = max(0.0, (now_utc - pub_dt).total_seconds() / 86400.0)
                    if age_days <= 1.0:
                        for wk in ("24h", "7d", "28d"):
                            windows[wk]["videos"] += 1
                            windows[wk]["views"] += views
                            windows[wk]["likes"] += likes
                            windows[wk]["subs_gained"] += int(subs_gained or 0)
                    elif age_days <= 7.0:
                        for wk in ("7d", "28d"):
                            windows[wk]["videos"] += 1
                            windows[wk]["views"] += views
                            windows[wk]["likes"] += likes
                            windows[wk]["subs_gained"] += int(subs_gained or 0)
                    elif age_days <= 28.0:
                        windows["28d"]["videos"] += 1
                        windows["28d"]["views"] += views
                        windows["28d"]["likes"] += likes
                        windows["28d"]["subs_gained"] += int(subs_gained or 0)
                except Exception:
                    pass

            if views >= 10 and (subs_gained is None or int(subs_gained) == 0):
                high_views_low_sub.append({
                    "id": vid,
                    "title": v.get("title", ""),
                    "niche": niche,
                    "pillar": pillar,
                    "views": views,
                    "subs_gained": int(subs_gained or 0),
                })

            if ret_viewers is not None and int(ret_viewers) > 0:
                returning_viewer_videos.append({
                    "id": vid,
                    "title": v.get("title", ""),
                    "niche": niche,
                    "pillar": pillar,
                    "returning_viewers": int(ret_viewers),
                    "views": views,
                })

        best_sub_niche = max(niche_subs.values(), key=lambda x: (x["subs_gained"], x["views"])) if niche_subs else None
        best_performing_pillar = max(pillar_perf.values(), key=lambda x: (x["subs_gained"], x["views"])) if pillar_perf else None

        # Small-sample-aware Subscribers per 1,000 views
        small_sample = total_channel_views < 100
        subs_per_1k = round((total_subs_gained / total_channel_views) * 1000.0, 2) if total_channel_views > 0 else 0.0

        parsed_series = []
        for sr in series_rows:
            try:
                ideas = json.loads(sr.get("ideas_json") or "[]")
            except Exception:
                ideas = []
            try:
                fups = json.loads(sr.get("follow_up_clips_json") or "[]")
            except Exception:
                fups = []
            parsed_series.append({
                "parent_video_id": sr.get("parent_video_id"),
                "niche": sr.get("niche"),
                "topic": sr.get("topic"),
                "series_consistency": sr.get("series_consistency"),
                "why_performed_well": sr.get("why_performed_well") or "",
                "recurring_opportunity": sr.get("recurring_opportunity") or "",
                "ideas": ideas,
                "follow_up_clips": fups,
                "created_at": sr.get("created_at"),
            })

        return {
            "has_sufficient_analytics": len(pred_vs_actual) >= 8,
            "snapshot_count": snap_count,
            "evaluated_clips_count": len(eval_rows),
            "avg_scores": {
                "growth_score_v2": _avg("composite_score"),
                "audience_fit": _avg("predicted_audience_identity"),
                "audience_identity": _avg("predicted_audience_identity"),
                "subscriber_potential": _avg("predicted_subscriber"),
                "originality": _avg("originality_score"),
                "engagement": _avg("predicted_engagement"),
                "series_potential": _avg("predicted_series"),
                "composite": _avg("composite_score"),
            },
            "weights": weights,
            "pillar_allocations": self.get_pillar_allocations(),
            "best_performing_pillar": best_performing_pillar,
            "best_subscriber_niche": best_sub_niche,
            "best_hook_type": best_hook_type,
            "subs_per_1k_views": {
                "rate": subs_per_1k,
                "total_views": total_channel_views,
                "total_subs_gained": total_subs_gained,
                "small_sample": small_sample,
            },
            "window_comparison": windows,
            "trend_lifecycle": self.compute_trend_lifecycle(),
            "predicted_vs_actual": pred_vs_actual[:15],
            "high_views_low_sub": high_views_low_sub[:10],
            "returning_viewer_videos": returning_viewer_videos[:10],
            "series_ideas": parsed_series,
            "recent_evaluations": eval_rows[:10],
        }

    def compute_trend_lifecycle(self, limit: int = 12) -> List[Dict[str, Any]]:
        """
        Phase 3 Trend Lifecycle Analysis:
        Compares earliest vs latest analytics_snapshots per video to classify momentum
        into 'emerging', 'peaking', 'plateau', or 'decaying'.
        """
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT video_id, snapshot_ts, views, likes, comments
                FROM analytics_snapshots
                ORDER BY id ASC
                """
            ).fetchall()

        by_vid: Dict[str, List[Dict[str, Any]]] = {}
        for r in rows:
            by_vid.setdefault(str(r["video_id"]), []).append(dict(r))

        out: List[Dict[str, Any]] = []
        for vid, snaps in by_vid.items():
            first = snaps[0]
            last = snaps[-1]
            v_start = int(first.get("views") or 0)
            v_end = int(last.get("views") or 0)
            delta_views = v_end - v_start
            if len(snaps) == 1:
                stage = "emerging" if v_end < 20 else "peaking"
            elif delta_views >= 10:
                stage = "peaking"
            elif delta_views > 0:
                stage = "emerging"
            elif v_end > 0:
                stage = "plateau"
            else:
                stage = "decaying"

            out.append({
                "video_id": vid,
                "snapshots": len(snaps),
                "views": v_end,
                "delta_views": delta_views,
                "stage": stage,
            })

        out.sort(key=lambda x: (x["delta_views"], x["views"]), reverse=True)
        return out[:limit]

    def get_engagement_rates_summary(self, min_samples_for_adaptation: int = 5) -> Dict[str, Any]:
        """
        Computes likes/comments/shares/subs per 1,000 views grouped by content_pillar,
        hook_type, and duration_bucket, enforcing min_samples_for_adaptation before
        recommending weight/allocation shifts.
        """
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT ce.content_pillar, ce.hook_type, ce.duration_sec,
                       s.views, s.engaged_views, s.stayed_to_watch_pct,
                       s.avg_pct_viewed, s.likes, s.comments, s.shares,
                       s.subscribers_gained, s.returning_viewers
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

        buckets: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            pillar = str(r["content_pillar"] or "Unclassified")
            b = buckets.setdefault(
                pillar,
                {"samples": 0, "views": 0, "likes": 0, "comments": 0, "shares": 0, "subs": 0},
            )
            b["samples"] += 1
            b["views"] += int(r["views"] or 0)
            b["likes"] += int(r["likes"] or 0)
            b["comments"] += int(r["comments"] or 0)
            b["shares"] += int(r["shares"] or 0)
            b["subs"] += int(r["subscribers_gained"] or 0)

        pillar_rates: Dict[str, Dict[str, Any]] = {}
        for pillar, b in buckets.items():
            v = max(1, b["views"])
            pillar_rates[pillar] = {
                "samples": b["samples"],
                "views": b["views"],
                "likes_per_1k": round((b["likes"] / v) * 1000.0, 2),
                "comments_per_1k": round((b["comments"] / v) * 1000.0, 2),
                "shares_per_1k": round((b["shares"] / v) * 1000.0, 2),
                "subs_per_1k": round((b["subs"] / v) * 1000.0, 2),
                "sufficient_for_adaptation": b["samples"] >= min_samples_for_adaptation,
            }

        return {
            "total_linked_videos": len(rows),
            "min_samples_for_adaptation": min_samples_for_adaptation,
            "by_pillar": pillar_rates,
        }

    def get_origin_performance_comparison(self) -> Dict[str, Any]:
        """Compares shared-channel analytics across REGULAR, VYRO_CAMPAIGN, and OTHER origins."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    COALESCE(a.content_origin, 'REGULAR') AS origin,
                    COUNT(DISTINCT a.video_id) AS videos,
                    COALESCE(SUM(a.views), 0) AS views,
                    AVG(a.avg_pct_viewed) AS avg_retention_pct,
                    COALESCE(SUM(a.likes), 0) AS likes,
                    COALESCE(SUM(a.comments), 0) AS comments,
                    COALESCE(SUM(a.shares), 0) AS shares,
                    COALESCE(SUM(a.subscribers_gained), 0) AS subs_gained
                FROM analytics_snapshots a
                INNER JOIN (
                    SELECT video_id, MAX(id) AS max_id FROM analytics_snapshots GROUP BY video_id
                ) m ON a.id = m.max_id
                GROUP BY COALESCE(a.content_origin, 'REGULAR')
                """
            ).fetchall()
        out: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            views = max(1, int(r["views"] or 0))
            out[str(r["origin"])] = {
                "videos": int(r["videos"] or 0),
                "views": int(r["views"] or 0),
                "avg_retention_pct": round(float(r["avg_retention_pct"]), 2) if r["avg_retention_pct"] is not None else None,
                "likes_per_1k": round((int(r["likes"] or 0) / views) * 1000.0, 2),
                "comments_per_1k": round((int(r["comments"] or 0) / views) * 1000.0, 2),
                "subs_per_1k": round((int(r["subs_gained"] or 0) / views) * 1000.0, 2),
            }
        return out
