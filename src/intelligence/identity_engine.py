"""Dynamic Content Identity Discovery Engine (Phase 3).

Discovers recurring content patterns (identities) organically from real
`clip_evaluations` + `analytics_snapshots` data instead of hardcoding permanent
categories. Supports full lifecycle: emerging, established, declining, experimental,
merged, split, retired. Never creates an identity from a single video.
"""

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.analytics.growth_db import GROWTH_DB_PATH

VALID_LIFECYCLE = ("emerging", "established", "declining", "experimental", "merged", "split", "retired")


class DynamicIdentityEngine:
    """Discovers and evolves data-backed content identities in growth_intelligence.db."""

    def __init__(self, db_path: Optional[Path] = None, min_samples_to_create: int = 3):
        self.db_path = Path(db_path or GROWTH_DB_PATH)
        self.min_samples = int(min_samples_to_create)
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
                CREATE TABLE IF NOT EXISTS content_identities (
                    identity_id TEXT PRIMARY KEY,
                    label TEXT NOT NULL,
                    description TEXT NOT NULL,
                    lifecycle_state TEXT NOT NULL DEFAULT 'emerging',
                    representative_videos_json TEXT NOT NULL,
                    metrics_json TEXT NOT NULL,
                    sample_count INTEGER DEFAULT 0,
                    confidence REAL DEFAULT 0.0,
                    evolution_history_json TEXT DEFAULT '[]',
                    discovered_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )

    def discover_identities(self) -> Dict[str, Any]:
        """Clusters recurring (niche x hook_type x duration_bucket) patterns from linked videos."""
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT ce.video_id, ce.title, ce.niche, ce.hook_type, ce.duration_sec,
                       s.views, s.avg_pct_viewed, s.likes, s.comments, s.subscribers_gained
                FROM clip_evaluations ce
                INNER JOIN (
                    SELECT a.* FROM analytics_snapshots a
                    INNER JOIN (SELECT video_id, MAX(id) AS max_id FROM analytics_snapshots GROUP BY video_id) m
                    ON a.id = m.max_id
                ) s ON ce.video_id = s.video_id
                WHERE ce.video_id IS NOT NULL AND ce.video_id != ''
                """
            ).fetchall()

            clusters: Dict[str, List[sqlite3.Row]] = {}
            for r in rows:
                niche = (r["niche"] or "unclassified").strip()
                hook = (r["hook_type"] or "general").strip()
                dur = float(r["duration_sec"] or 0.0)
                dur_b = "short_fast" if dur and dur < 30 else ("short_std" if dur <= 60 else "long_form")
                key = f"{niche} | {hook} | {dur_b}"
                clusters.setdefault(key, []).append(r)

            discovered: List[Dict[str, Any]] = []
            unclustered = 0
            for label, items in clusters.items():
                if len(items) < self.min_samples:
                    unclustered += len(items)
                    continue
                iid = "id_" + hashlib.sha256(label.encode("utf-8")).hexdigest()[:10]
                n = len(items)
                avg_views = sum(int(x["views"] or 0) for x in items) / n
                ret_vals = [float(x["avg_pct_viewed"]) for x in items if x["avg_pct_viewed"] is not None]
                avg_ret = (sum(ret_vals) / len(ret_vals)) if ret_vals else None
                tot_views = sum(int(x["views"] or 0) for x in items)
                tot_subs = sum(int(x["subscribers_gained"] or 0) for x in items)
                sub_per_1k = round((tot_subs / max(1, tot_views)) * 1000.0, 2) if tot_views > 0 else 0.0

                if n >= 10 and avg_views >= 50:
                    lifecycle = "established"
                elif n >= 5 and avg_views < 15:
                    lifecycle = "declining"
                else:
                    lifecycle = "emerging"

                conf = round(min(0.95, 0.25 + (n / 20.0) * 0.65), 2)
                metrics = {
                    "avg_views": round(avg_views, 1),
                    "avg_retention_pct": round(avg_ret, 2) if avg_ret is not None else None,
                    "subs_per_1k": sub_per_1k,
                    "total_views": tot_views,
                }
                reps = [x["video_id"] for x in items[:6]]

                existing = conn.execute("SELECT lifecycle_state, evolution_history_json FROM content_identities WHERE identity_id = ?", (iid,)).fetchone()
                if existing:
                    hist = json.loads(existing["evolution_history_json"] or "[]")
                    if existing["lifecycle_state"] != lifecycle:
                        hist.append({"from": existing["lifecycle_state"], "to": lifecycle, "at": now, "samples": n})
                    conn.execute(
                        """
                        UPDATE content_identities
                        SET lifecycle_state=?, representative_videos_json=?, metrics_json=?,
                            sample_count=?, confidence=?, evolution_history_json=?, updated_at=?
                        WHERE identity_id=?
                        """,
                        (lifecycle, json.dumps(reps), json.dumps(metrics), n, conf, json.dumps(hist), now, iid),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO content_identities (
                            identity_id, label, description, lifecycle_state, representative_videos_json,
                            metrics_json, sample_count, confidence, evolution_history_json, discovered_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            iid,
                            label,
                            f"Learned recurring pattern ({n} observed videos).",
                            lifecycle,
                            json.dumps(reps),
                            json.dumps(metrics),
                            n,
                            conf,
                            json.dumps([{"event": "discovered", "state": lifecycle, "at": now, "samples": n}]),
                            now,
                            now,
                        ),
                    )
                discovered.append({"identity_id": iid, "label": label, "lifecycle_state": lifecycle, "sample_count": n, "confidence": conf, "metrics": metrics})

        return {"identities_count": len(discovered), "unclustered_videos": unclustered, "identities": discovered}

    def list_identities(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM content_identities ORDER BY sample_count DESC, confidence DESC").fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["representative_videos"] = json.loads(d.pop("representative_videos_json", "[]") or "[]")
                d["metrics"] = json.loads(d.pop("metrics_json", "{}") or "{}")
                d["evolution_history"] = json.loads(d.pop("evolution_history_json", "[]") or "[]")
                out.append(d)
            return out
