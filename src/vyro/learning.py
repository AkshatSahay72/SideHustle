"""Vyro Shared Learning Engine (Phase 9).

Analyzes Vyro campaign outcomes strictly from logs/vyro_pipeline.db (never mixed with
personal channel growth_intelligence.db) to learn profitable campaign types, platforms,
hooks, durations, approval rates, and earnings per production hour.
"""

from collections import defaultdict
from typing import Any, Dict, List, Optional

from src.vyro.db import VyroDatabase


class VyroLearningEngine:
    """Computes empirical ROI & quality insights across Vyro campaigns."""

    def __init__(self, db: Optional[VyroDatabase] = None):
        self.db = db or VyroDatabase()

    def generate_insights(self) -> Dict[str, Any]:
        jobs = self.db.list_jobs(limit=500)
        earnings = self.db.get_earnings_summary().get("records", [])
        earn_by_job = {e["job_id"]: e for e in earnings}

        by_platform: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"clips": 0, "approved": 0, "rejected": 0, "views": 0, "earnings_usd": 0.0, "prod_hours": 0.0})
        by_hook: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"clips": 0, "views": 0, "earnings_usd": 0.0})
        by_length_bucket: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"clips": 0, "views": 0, "earnings_usd": 0.0})

        total_prod_sec = 0.0
        approved_cnt = 0
        rejected_cnt = 0
        total_reviewed = 0

        for j in jobs:
            plat = j.get("platform") or "unknown"
            hook = j.get("hook_type") or "unspecified"
            dur = float(j.get("clip_duration_sec") or 0.0)
            bucket = "<25s" if dur < 25 else ("25-45s" if dur <= 45 else ">45s")
            prod_sec = float(j.get("production_seconds") or 0.0)
            total_prod_sec += prod_sec

            e = earn_by_job.get(j["job_id"], {})
            views = int(e.get("verified_views", 0))
            rev = float(e.get("approved_earnings_usd", 0.0)) or float(e.get("pending_earnings_usd", 0.0))

            by_platform[plat]["clips"] += 1
            by_platform[plat]["views"] += views
            by_platform[plat]["earnings_usd"] += rev
            by_platform[plat]["prod_hours"] += prod_sec / 3600.0

            by_hook[hook]["clips"] += 1
            by_hook[hook]["views"] += views
            by_hook[hook]["earnings_usd"] += rev

            by_length_bucket[bucket]["clips"] += 1
            by_length_bucket[bucket]["views"] += views
            by_length_bucket[bucket]["earnings_usd"] += rev

            state = j.get("state", "")
            if state in ("APPROVED", "PERFORMANCE_TRACKING", "EARNINGS_VERIFIED", "PAYOUT_RECORDED"):
                approved_cnt += 1
                total_reviewed += 1
                by_platform[plat]["approved"] += 1
            elif state == "REJECTED":
                rejected_cnt += 1
                total_reviewed += 1
                by_platform[plat]["rejected"] += 1

        total_rev = sum(float(e.get("approved_earnings_usd", 0.0)) for e in earnings)
        total_hrs = total_prod_sec / 3600.0

        return {
            "total_jobs": len(jobs),
            "approval_rate_pct": round((approved_cnt / total_reviewed) * 100.0, 1) if total_reviewed else None,
            "rejection_rate_pct": round((rejected_cnt / total_reviewed) * 100.0, 1) if total_reviewed else None,
            "avg_production_minutes_per_clip": round((total_prod_sec / len(jobs)) / 60.0, 2) if jobs else 0.0,
            "earnings_per_production_hour_usd": round(total_rev / total_hrs, 2) if total_hrs > 0 else 0.0,
            "by_platform": dict(by_platform),
            "by_hook_type": dict(by_hook),
            "by_duration_bucket": dict(by_length_bucket),
        }
