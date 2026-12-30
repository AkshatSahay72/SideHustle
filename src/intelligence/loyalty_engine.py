"""Returning-Viewer & Audience-Loyalty Intelligence Engine (Phase 5).

Analyzes new vs returning viewers, subscriber conversion, and content continuity
opportunities while strictly preserving missing YouTube Analytics fields as None
(never fabricating 0 for unavailable returning-viewer metrics).
"""

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.analytics.growth_db import GROWTH_DB_PATH


class AudienceLoyaltyEngine:
    """Measures audience loyalty, returning viewers, and continuity opportunities."""

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = Path(db_path or GROWTH_DB_PATH)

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

    def analyze_loyalty(self) -> Dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT s.video_id, s.views, s.likes, s.comments, s.shares,
                       s.subscribers_gained, s.returning_viewers, s.avg_pct_viewed,
                       ce.niche, ce.title, ce.content_pillar
                FROM (
                    SELECT a.* FROM analytics_snapshots a
                    INNER JOIN (SELECT video_id, MAX(id) AS max_id FROM analytics_snapshots GROUP BY video_id) m
                    ON a.id = m.max_id
                ) s
                LEFT JOIN clip_evaluations ce ON s.video_id = ce.video_id
                """
            ).fetchall()

        total_videos = len(rows)
        total_views = sum(int(r["views"] or 0) for r in rows)
        subs_vals = [int(r["subscribers_gained"]) for r in rows if r["subscribers_gained"] is not None]
        ret_viewer_vals = [int(r["returning_viewers"]) for r in rows if r["returning_viewers"] is not None]

        returning_available = len(ret_viewer_vals) > 0
        total_returning = sum(ret_viewer_vals) if returning_available else None
        total_subs = sum(subs_vals) if subs_vals else None

        # Identify continuity opportunities: niches with >= 2 videos and strongest engagement/subs
        by_niche: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            n = r["niche"] or r["content_pillar"] or "Unclassified"
            b = by_niche.setdefault(n, {"videos": 0, "views": 0, "engagement": 0, "subs": 0})
            b["videos"] += 1
            b["views"] += int(r["views"] or 0)
            b["engagement"] += int(r["likes"] or 0) + int(r["comments"] or 0) + int(r["shares"] or 0)
            b["subs"] += int(r["subscribers_gained"] or 0)

        continuity_opps: List[Dict[str, Any]] = []
        for niche, b in by_niche.items():
            if b["videos"] >= 2 and b["views"] > 0:
                eng_rate = round((b["engagement"] / b["views"]) * 100.0, 2)
                continuity_opps.append({
                    "topic_cluster": niche,
                    "videos": b["videos"],
                    "views": b["views"],
                    "engagement_rate_pct": eng_rate,
                    "subs_gained": b["subs"],
                    "recommendation": "Candidate for recurring format or connected follow-up Short/long-form video.",
                })
        continuity_opps.sort(key=lambda x: (x["subs_gained"], x["engagement_rate_pct"]), reverse=True)

        return {
            "total_videos": total_videos,
            "total_views": total_views,
            "total_subscribers_gained": total_subs,
            "subs_per_1k_views": round((total_subs / max(1, total_views)) * 1000.0, 2) if (total_subs is not None and total_views > 0) else None,
            "returning_viewers_metric_available": returning_available,
            "total_returning_viewers": total_returning,
            "returning_viewer_share_pct": round((total_returning / max(1, total_views)) * 100.0, 2) if (total_returning is not None and total_views > 0) else None,
            "new_viewer_note": "Returning-viewer breakdown unavailable from Data API snapshots; connect YouTube Analytics API scope for full new/casual/regular split." if not returning_available else "Returning-viewer data active.",
            "continuity_opportunities": continuity_opps[:8],
        }
