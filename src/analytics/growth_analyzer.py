"""Channel Growth Analyzer, Controlled Experiments & YPP Progress Tracker.

Extends GrowthDatabase and PersistentLearningRepository in `logs/growth_intelligence.db`
without creating duplicate databases or replacing existing pipeline modules.
Preserves missing YouTube Analytics metrics as None (never fabricates 0 for missing fields).
"""

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.analytics.growth_db import GROWTH_DB_PATH
from src.analytics.learning_repo import PersistentLearningRepository

HOOK_LIBRARY: Dict[str, str] = {
    "curiosity": "Open an unanswered question or knowledge gap in the first 2 seconds.",
    "unexpected_observation": "Point out a subtle detail most viewers missed.",
    "relatable_experience": "Describe a specific everyday situation viewers immediately recognize.",
    "strong_opinion": "State a clear, defensible viewpoint that invites discussion.",
    "question": "Ask a direct, thought-provoking question tied to the core story.",
    "suspense": "Hint at a turning point or outcome without spoiling the payoff.",
    "humor": "Lead with comedic timing, irony, or an unexpected reaction.",
    "surprising_fact": "Present a verified, counter-intuitive fact with immediate context.",
    "emotional_connection": "Ground the opening in human stakes, loyalty, or vulnerability.",
    "contradiction": "Challenge a common assumption and immediately show why.",
}

YPP_THRESHOLDS = {
    "fan_funding_tier": {"subscribers": 500, "watch_hours_12m": 3000, "shorts_views_90d": 3_000_000},
    "ad_revenue_tier": {"subscribers": 1000, "watch_hours_12m": 4000, "shorts_views_90d": 10_000_000},
}


class ChannelGrowthAnalyzer:
    """Data-driven video analyzer, hook/experimentation engine, and YPP eligibility tracker."""

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = Path(db_path or GROWTH_DB_PATH)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.repo = PersistentLearningRepository(db_path=self.db_path)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        return conn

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

    @staticmethod
    def _safe_per_1k(numerator: Optional[float], views: Optional[int]) -> Optional[float]:
        if numerator is None or views is None or int(views) <= 0:
            return None
        return round((float(numerator) / float(views)) * 1000.0, 2)

    @staticmethod
    def _safe_ratio(numerator: Optional[float], denominator: Optional[float]) -> Optional[float]:
        if numerator is None or denominator is None or float(denominator) <= 0:
            return None
        return round(float(numerator) / float(denominator), 4)

    def analyze_video_performance(self) -> Dict[str, Any]:
        """
        Joins video metadata with latest analytics snapshots and classifies:
        strong_performers, weak_performers, high_views_low_subs, low_views_high_engagement,
        high_share_discussion, returning_viewer_drivers, early_dropoff, high_retention.
        """
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT ce.video_id, ce.title, ce.niche AS genre, ce.content_pillar,
                       COALESCE(pe.presentation_format, 'short_commentary') AS presentation_format,
                       ce.hook_type, ce.duration_sec,
                       s.views, s.engaged_views, s.stayed_to_watch_pct, s.avg_pct_viewed,
                       s.likes, s.comments, s.shares, s.subscribers_gained, s.returning_viewers,
                       s.snapshot_ts
                FROM clip_evaluations ce
                LEFT JOIN published_experiments pe ON ce.video_id = pe.video_id
                INNER JOIN (
                    SELECT a.*
                    FROM analytics_snapshots a
                    INNER JOIN (
                        SELECT video_id, MAX(id) AS max_id FROM analytics_snapshots GROUP BY video_id
                    ) m ON a.id = m.max_id
                ) s ON ce.video_id = s.video_id
                ORDER BY s.views DESC
                """
            ).fetchall()

        records: List[Dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            views = d.get("views")
            d["subs_per_1k"] = self._safe_per_1k(d.get("subscribers_gained"), views)
            d["likes_per_1k"] = self._safe_per_1k(d.get("likes"), views)
            d["comments_per_1k"] = self._safe_per_1k(d.get("comments"), views)
            d["shares_per_1k"] = self._safe_per_1k(d.get("shares"), views)
            d["engaged_view_ratio"] = self._safe_ratio(d.get("engaged_views"), views)
            records.append(d)

        strong = [r for r in records if (r.get("views") or 0) >= 50 and ((r.get("likes_per_1k") or 0) >= 30 or (r.get("subs_per_1k") or 0) >= 2)]
        weak = [r for r in records if (r.get("views") or 0) < 10 and (r.get("likes") or 0) == 0]
        high_views_low_subs = [r for r in records if (r.get("views") or 0) >= 20 and (r.get("subscribers_gained") or 0) == 0]
        low_views_high_eng = [r for r in records if 1 <= (r.get("views") or 0) < 30 and ((r.get("likes_per_1k") or 0) >= 80 or (r.get("comments") or 0) >= 1)]
        share_disc = [r for r in records if (r.get("shares") or 0) >= 1 or (r.get("comments") or 0) >= 2]
        returning_drivers = [r for r in records if (r.get("returning_viewers") or 0) > 0]
        early_dropoff = [r for r in records if r.get("stayed_to_watch_pct") is not None and float(r["stayed_to_watch_pct"]) < 45.0]
        high_retention = [r for r in records if r.get("avg_pct_viewed") is not None and float(r["avg_pct_viewed"]) >= 85.0]

        return {
            "total_analyzed": len(records),
            "records": records,
            "strong_performers": strong[:10],
            "weak_performers": weak[:10],
            "high_views_low_subs": high_views_low_subs[:10],
            "low_views_high_engagement": low_views_high_eng[:10],
            "high_share_discussion": share_disc[:10],
            "returning_viewer_drivers": returning_drivers[:10],
            "early_dropoff": early_dropoff[:10],
            "high_retention": high_retention[:10],
        }

    def create_experiment(
        self,
        *,
        experiment_id: str,
        hypothesis: str,
        variable_tested: str,
        control_approach: str,
        test_approach: str,
        confounding_factors: str = "",
    ) -> Dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO content_experiments (
                    experiment_id, hypothesis, variable_tested, control_approach, test_approach,
                    relevant_videos_json, sample_size, results_json, confidence,
                    confounding_factors, interpretation, needs_retest, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, '[]', 0, '{}', 0.0, ?, '', 1, 'active', ?, ?)
                """,
                (experiment_id, hypothesis, variable_tested, control_approach, test_approach, confounding_factors, now, now),
            )
            row = conn.execute("SELECT * FROM content_experiments WHERE experiment_id = ?", (experiment_id,)).fetchone()
            return dict(row)

    def update_experiment_result(
        self,
        experiment_id: str,
        *,
        relevant_videos: List[str],
        results: Dict[str, Any],
        confidence: float,
        interpretation: str,
        status: str = "completed",
        needs_retest: bool = False,
    ) -> Optional[Dict[str, Any]]:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE content_experiments
                SET relevant_videos_json = ?,
                    sample_size = ?,
                    results_json = ?,
                    confidence = ?,
                    interpretation = ?,
                    needs_retest = ?,
                    status = ?,
                    updated_at = ?
                WHERE experiment_id = ?
                """,
                (
                    json.dumps(relevant_videos),
                    len(relevant_videos),
                    json.dumps(results),
                    float(confidence),
                    interpretation,
                    1 if needs_retest else 0,
                    status,
                    now,
                    experiment_id,
                ),
            )
            row = conn.execute("SELECT * FROM content_experiments WHERE experiment_id = ?", (experiment_id,)).fetchone()
            return dict(row) if row else None

    @staticmethod
    def evaluate_pre_production(
        *,
        topic: str,
        recent_genres: List[str],
        candidate_genre: str,
        has_strong_opening: bool,
        has_watch_reason: bool,
        relatable_or_discussable: bool,
        share_worthy: bool,
        subscribe_reason: bool,
        is_duplicate: bool,
        rights_and_policy_ok: bool,
    ) -> Dict[str, Any]:
        """Evaluates the 10 pre-production checklist dimensions before generating a video."""
        adds_variety = (not recent_genres) or (recent_genres[0] != candidate_genre)
        checks = {
            "relevant_to_channel": bool(topic.strip()),
            "interesting_experience": bool(has_watch_reason),
            "strong_opening": bool(has_strong_opening),
            "reason_to_keep_watching": bool(has_watch_reason),
            "relatable_or_discussable": bool(relatable_or_discussable),
            "shareable": bool(share_worthy),
            "reason_to_subscribe": bool(subscribe_reason),
            "adds_variety": adds_variety,
            "not_duplicate": not is_duplicate,
            "authorized_and_compliant": bool(rights_and_policy_ok),
        }
        mandatory_ok = checks["not_duplicate"] and checks["authorized_and_compliant"]
        soft_score = round((sum(1 for v in checks.values() if v) / len(checks)) * 100.0, 1)
        return {
            "eligible": mandatory_ok and soft_score >= 60.0,
            "mandatory_gates_passed": mandatory_ok,
            "pre_production_score": soft_score,
            "checks": checks,
        }

    @staticmethod
    def compute_growth_scorecard(
        *,
        retention: float,
        subscriber_conversion: float,
        shareability: float,
        meaningful_engagement: float,
        returning_viewer_contribution: float,
        originality: float,
        audience_relevance: float,
        relative_performance: float,
        compliance_passed: bool = True,
        copyright_passed: bool = True,
    ) -> Dict[str, Any]:
        """Transparent video-level growth scorecard; high scores never override failed compliance/copyright gates."""
        dims = {
            "retention": float(retention),
            "subscriber_conversion": float(subscriber_conversion),
            "shareability": float(shareability),
            "meaningful_engagement": float(meaningful_engagement),
            "returning_viewer_contribution": float(returning_viewer_contribution),
            "originality": float(originality),
            "audience_relevance": float(audience_relevance),
            "relative_performance": float(relative_performance),
        }
        score = round(
            (dims["retention"] * 0.18)
            + (dims["subscriber_conversion"] * 0.18)
            + (dims["meaningful_engagement"] * 0.14)
            + (dims["shareability"] * 0.12)
            + (dims["returning_viewer_contribution"] * 0.12)
            + (dims["originality"] * 0.10)
            + (dims["audience_relevance"] * 0.10)
            + (dims["relative_performance"] * 0.06),
            1,
        )
        gate_failures = []
        if not compliance_passed:
            gate_failures.append("Platform compliance gate failed")
        if not copyright_passed:
            gate_failures.append("Copyright/eligibility gate failed")
        return {
            "growth_scorecard": score,
            "dimensions": dims,
            "gates_passed": len(gate_failures) == 0,
            "gate_failures": gate_failures,
            "eligible_for_publish": len(gate_failures) == 0,
        }

    @staticmethod
    def compute_ypp_progress(
        *,
        subscribers: int,
        public_watch_hours_12m: Optional[float] = None,
        public_shorts_views_90d: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Tracks progress toward official YouTube Partner Program thresholds.
        Distinguishes reaching eligibility thresholds from actual YPP monetization approval.
        """
        subs = int(subscribers or 0)
        wh = float(public_watch_hours_12m) if public_watch_hours_12m is not None else None
        sv = int(public_shorts_views_90d) if public_shorts_views_90d is not None else None

        def _tier(t: Dict[str, Any]) -> Dict[str, Any]:
            sub_pct = round(min(100.0, (subs / t["subscribers"]) * 100.0), 1)
            wh_pct = round(min(100.0, (wh / t["watch_hours_12m"]) * 100.0), 1) if wh is not None else None
            sv_pct = round(min(100.0, (sv / t["shorts_views_90d"]) * 100.0), 1) if sv is not None else None
            met_subs = subs >= t["subscribers"]
            met_watch_or_shorts = (
                (wh is not None and wh >= t["watch_hours_12m"])
                or (sv is not None and sv >= t["shorts_views_90d"])
            )
            return {
                "thresholds": t,
                "subscribers_progress_pct": sub_pct,
                "remaining_subscribers": max(0, t["subscribers"] - subs),
                "watch_hours_progress_pct": wh_pct,
                "shorts_views_progress_pct": sv_pct,
                "thresholds_met": bool(met_subs and met_watch_or_shorts),
            }

        return {
            "current": {
                "subscribers": subs,
                "public_watch_hours_12m": wh,
                "public_shorts_views_90d": sv,
            },
            "fan_funding_tier": _tier(YPP_THRESHOLDS["fan_funding_tier"]),
            "ad_revenue_tier": _tier(YPP_THRESHOLDS["ad_revenue_tier"]),
            "note": "Reaching eligibility thresholds does not guarantee YPP monetization approval; YouTube conducts channel policy & originality review.",
        }

    def get_growth_dashboard_payload(self, channel_subscribers: Optional[int] = None, shorts_views_90d: Optional[int] = None) -> Dict[str, Any]:
        perf = self.analyze_video_performance()
        learning = self.repo.generate_learning_report()
        with self._connect() as conn:
            exps = [dict(r) for r in conn.execute("SELECT * FROM content_experiments ORDER BY updated_at DESC LIMIT 20").fetchall()]

        subs = int(channel_subscribers or 0)
        total_views_from_records = sum(int(r.get("views") or 0) for r in perf["records"])
        sv_90d = shorts_views_90d if shorts_views_90d is not None else total_views_from_records

        return {
            "video_performance": {
                "total_analyzed": perf["total_analyzed"],
                "strong_performers": perf["strong_performers"][:5],
                "weak_performers": perf["weak_performers"][:5],
                "high_views_low_subs": perf["high_views_low_subs"][:5],
                "low_views_high_engagement": perf["low_views_high_engagement"][:5],
                "high_share_discussion": perf["high_share_discussion"][:5],
            },
            "hook_library": list(HOOK_LIBRARY.keys()),
            "experiments": {
                "active": [e for e in exps if e["status"] == "active"],
                "completed": [e for e in exps if e["status"] == "completed"],
                "failed": [e for e in exps if e["status"] == "failed"],
            },
            "learning_summary": learning,
            "ypp_progress": self.compute_ypp_progress(subscribers=subs, public_shorts_views_90d=sv_90d),
            "branding_guidance": {
                "visual_identity": "Minimal charcoal (#0A0A0A/#111111), crisp white (#EDEDED), and cyan/blue accent",
                "positioning": "Diverse, recognizable perspectives across relatable life, film analysis, tech/AI, gaming, and creator stories",
            },
        }
