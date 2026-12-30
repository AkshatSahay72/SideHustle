"""Whole-Channel History, Daily Upload Calendar & Analytics Exporter.

Builds a complete, unified view of every video on the channel — which day it was
uploaded, daily/weekly/day-of-week upload counts, performance metrics, content_origin,
and prediction errors — with CSV and JSON export into `logs/exports/`.
"""

import csv
import json
import sqlite3
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.analytics.growth_db import GROWTH_DB_PATH
from src.utils.config import LOGS_DIR

EXPORTS_DIR = LOGS_DIR / "exports"
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


class ChannelHistoryExporter:
    """Aggregates and exports complete per-day, per-weekday, and per-video channel data."""

    def __init__(self, db_path: Optional[Path] = None, exports_dir: Optional[Path] = None):
        self.db_path = Path(db_path or GROWTH_DB_PATH)
        self.exports_dir = Path(exports_dir or EXPORTS_DIR)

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

    def build_channel_history(self) -> Dict[str, Any]:
        with self._connect() as conn:
            # Latest snapshot per video + evaluation + publishing_jobs + prediction_evaluations
            rows = conn.execute(
                """
                SELECT
                    s.video_id,
                    COALESCE(ce.title, pj.title, pe_meta.topic, s.video_id) AS title,
                    COALESCE(pj.verified_at, pj.created_at, ce.created_at, s.snapshot_ts) AS upload_date_raw,
                    COALESCE(pj.content_origin, s.content_origin, 'REGULAR') AS content_origin,
                    COALESCE(ce.niche, ce.content_pillar, 'Unclassified') AS niche,
                    COALESCE(ce.hook_type, 'unspecified') AS hook_type,
                    COALESCE(ce.duration_sec, 0.0) AS duration_sec,
                    s.views,
                    s.engaged_views,
                    s.avg_pct_viewed,
                    s.likes,
                    s.comments,
                    s.shares,
                    s.subscribers_gained,
                    s.returning_viewers,
                    s.snapshot_ts AS last_snapshot_ts,
                    pe.predicted_composite,
                    pe.actual_composite,
                    pe.prediction_error
                FROM (
                    SELECT a.* FROM analytics_snapshots a
                    INNER JOIN (SELECT video_id, MAX(id) AS max_id FROM analytics_snapshots GROUP BY video_id) m
                    ON a.id = m.max_id
                ) s
                LEFT JOIN clip_evaluations ce ON s.video_id = ce.video_id
                LEFT JOIN publishing_jobs pj ON s.video_id = pj.youtube_video_id AND pj.youtube_video_id != ''
                LEFT JOIN published_experiments pe_meta ON s.video_id = pe_meta.video_id
                LEFT JOIN prediction_evaluations pe ON s.video_id = pe.video_id AND pe.measurement_window = 'latest'
                ORDER BY upload_date_raw DESC
                """
            ).fetchall()

        videos: List[Dict[str, Any]] = []
        seen = set()
        by_day: Dict[str, Dict[str, Any]] = {}
        by_weekday: Dict[str, Dict[str, Any]] = {d: {"weekday": d, "uploads": 0, "views": 0, "likes": 0, "comments": 0} for d in WEEKDAYS}

        for r in rows:
            vid = r["video_id"]
            if vid in seen:
                continue
            seen.add(vid)
            raw_ts = str(r["upload_date_raw"] or "")
            day_str = raw_ts[:10] if len(raw_ts) >= 10 else "unknown"
            weekday_name = "Unknown"
            if len(day_str) == 10 and day_str[4] == "-":
                try:
                    dt = datetime.fromisoformat(day_str)
                    weekday_name = WEEKDAYS[dt.weekday()]
                except ValueError:
                    pass

            views = int(r["views"] or 0)
            likes = int(r["likes"] or 0)
            comments = int(r["comments"] or 0)
            origin = str(r["content_origin"] or "REGULAR")

            v_rec = {
                "video_id": vid,
                "title": str(r["title"] or ""),
                "upload_date": day_str,
                "weekday": weekday_name,
                "content_origin": origin,
                "niche": str(r["niche"] or ""),
                "hook_type": str(r["hook_type"] or ""),
                "duration_sec": float(r["duration_sec"] or 0.0),
                "views": views,
                "engaged_views": r["engaged_views"],
                "avg_pct_viewed": r["avg_pct_viewed"],
                "likes": likes,
                "comments": comments,
                "shares": r["shares"],
                "subscribers_gained": r["subscribers_gained"],
                "returning_viewers": r["returning_viewers"],
                "predicted_composite": r["predicted_composite"],
                "actual_composite": r["actual_composite"],
                "prediction_error": r["prediction_error"],
                "last_snapshot_ts": r["last_snapshot_ts"],
            }
            videos.append(v_rec)

            d_entry = by_day.setdefault(
                day_str,
                {"date": day_str, "weekday": weekday_name, "uploads_count": 0, "regular_count": 0, "vyro_count": 0, "total_views": 0, "total_likes": 0, "total_comments": 0, "titles": []},
            )
            d_entry["uploads_count"] += 1
            if origin == "VYRO_CAMPAIGN":
                d_entry["vyro_count"] += 1
            else:
                d_entry["regular_count"] += 1
            d_entry["total_views"] += views
            d_entry["total_likes"] += likes
            d_entry["total_comments"] += comments
            d_entry["titles"].append(v_rec["title"][:60])

            if weekday_name in by_weekday:
                by_weekday[weekday_name]["uploads"] += 1
                by_weekday[weekday_name]["views"] += views
                by_weekday[weekday_name]["likes"] += likes
                by_weekday[weekday_name]["comments"] += comments

        daily_timeline = sorted(by_day.values(), key=lambda x: x["date"], reverse=True)
        weekday_stats = []
        for d in WEEKDAYS:
            w = by_weekday[d]
            u = w["uploads"]
            weekday_stats.append({
                "weekday": d,
                "uploads": u,
                "total_views": w["views"],
                "avg_views": round(w["views"] / u, 1) if u > 0 else 0.0,
                "avg_likes": round(w["likes"] / u, 2) if u > 0 else 0.0,
            })

        total_views = sum(v["views"] for v in videos)
        total_days = len([d for d in daily_timeline if d["date"] != "unknown"])
        return {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "summary": {
                "total_videos": len(videos),
                "active_upload_days": total_days,
                "avg_uploads_per_active_day": round(len(videos) / max(1, total_days), 2),
                "total_views": total_views,
                "total_likes": sum(v["likes"] for v in videos),
                "total_comments": sum(v["comments"] for v in videos),
                "date_range": {
                    "earliest": daily_timeline[-1]["date"] if daily_timeline else None,
                    "latest": daily_timeline[0]["date"] if daily_timeline else None,
                },
            },
            "daily_uploads": daily_timeline,
            "by_weekday": weekday_stats,
            "videos": videos,
        }

    def export_channel_history(self) -> Dict[str, Any]:
        """Exports both JSON (full structure) and CSV (per-video & per-day tables)."""
        data = self.build_channel_history()
        self.exports_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d")

        json_path = self.exports_dir / f"channel_history_{stamp}.json"
        json_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

        videos_csv = self.exports_dir / f"channel_videos_{stamp}.csv"
        if data["videos"]:
            fieldnames = list(data["videos"][0].keys())
            with open(videos_csv, "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=fieldnames)
                w.writeheader()
                w.writerows(data["videos"])

        daily_csv = self.exports_dir / f"channel_daily_uploads_{stamp}.csv"
        daily_fields = ["date", "weekday", "uploads_count", "regular_count", "vyro_count", "total_views", "total_likes", "total_comments"]
        with open(daily_csv, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=daily_fields)
            w.writeheader()
            for row in data["daily_uploads"]:
                w.writerow({k: row.get(k) for k in daily_fields})

        return {
            "status": "exported",
            "summary": data["summary"],
            "json_path": str(json_path),
            "videos_csv_path": str(videos_csv),
            "daily_csv_path": str(daily_csv),
        }
