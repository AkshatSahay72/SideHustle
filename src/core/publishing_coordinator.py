"""Unified Publishing Decision Engine & Channel Protection (Shared YouTube + Vyro).

Coordinates REGULAR and VYRO_CAMPAIGN uploads on the same YouTube channel calendar,
deriving limits from existing config/history, enforcing spacing, preventing stronger
regular videos from being displaced, and throttling Vyro if channel health drops.
"""

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from src.analytics.growth_db import GrowthDatabase
from src.upload.publishing_queue import PublishingQueue
from src.utils.config import MAX_UPLOADS_PER_DAY


class UnifiedPublishingCoordinator:
    """Coordinates all uploads (REGULAR, VYRO_CAMPAIGN, OTHER) on one shared channel."""

    def __init__(
        self,
        queue: Optional[PublishingQueue] = None,
        growth_db: Optional[GrowthDatabase] = None,
        max_uploads_per_day: Optional[int] = None,
        max_uploads_per_week: Optional[int] = None,
        max_vyro_uploads_per_day: Optional[int] = None,
        min_spacing_minutes: int = 90,
    ):
        self.queue = queue or PublishingQueue()
        self.gdb = growth_db or GrowthDatabase(db_path=self.queue.db_path)
        daily_default = max(1, int(MAX_UPLOADS_PER_DAY))
        self.max_uploads_per_day = int(max_uploads_per_day or daily_default)
        self.max_uploads_per_week = int(max_uploads_per_week or (self.max_uploads_per_day * 7))
        self.max_vyro_uploads_per_day = int(max_vyro_uploads_per_day or max(1, self.max_uploads_per_day // 3))
        self.min_spacing_minutes = int(min_spacing_minutes)

    def assess_vyro_channel_impact(self) -> Dict[str, Any]:
        """Checks whether Vyro uploads are helping, neutral, or hurting channel metrics."""
        comp = self.gdb.get_origin_performance_comparison()
        reg = comp.get("REGULAR")
        vyro = comp.get("VYRO_CAMPAIGN")
        if not reg or not vyro or vyro.get("videos", 0) < 5 or reg.get("videos", 0) < 5:
            return {"status": "insufficient_data", "throttle_vyro": False, "comparison": comp}

        reg_ret = reg.get("avg_retention_pct") or 0.0
        vyro_ret = vyro.get("avg_retention_pct") or 0.0
        reg_sub = reg.get("subs_per_1k") or 0.0
        vyro_sub = vyro.get("subs_per_1k") or 0.0

        hurt_retention = reg_ret > 0 and vyro_ret < (reg_ret * 0.65)
        hurt_subs = reg_sub > 0 and vyro_sub < (reg_sub * 0.5)
        if hurt_retention or hurt_subs:
            return {
                "status": "negative_impact_detected",
                "throttle_vyro": True,
                "reason": "Vyro uploads show materially lower retention or subscriber conversion than regular uploads.",
                "comparison": comp,
            }
        return {"status": "healthy_or_neutral", "throttle_vyro": False, "comparison": comp}

    def evaluate_upload_candidate(
        self,
        *,
        content_origin: str = "REGULAR",
        campaign_id: str = "",
        deadline_at: str = "",
        has_stronger_regular_queued: bool = False,
        respect_spacing: bool = True,
    ) -> Dict[str, Any]:
        origin = content_origin if content_origin in ("REGULAR", "VYRO_CAMPAIGN", "OTHER") else "REGULAR"
        cal = self.queue.get_calendar_stats()
        conflicts: List[str] = []

        if cal["today_total"] >= self.max_uploads_per_day:
            return {
                "allowed": False,
                "decision": "defer",
                "reason": f"Shared daily channel cap reached ({cal['today_total']}/{self.max_uploads_per_day}).",
                "calendar": cal,
                "conflicts": conflicts,
            }

        if cal["week_total"] >= self.max_uploads_per_week:
            return {
                "allowed": False,
                "decision": "defer",
                "reason": f"Shared weekly channel cap reached ({cal['week_total']}/{self.max_uploads_per_week}).",
                "calendar": cal,
                "conflicts": conflicts,
            }

        mins_since = cal.get("minutes_since_last_publish")
        if respect_spacing and mins_since is not None and mins_since < self.min_spacing_minutes:
            return {
                "allowed": False,
                "decision": "defer",
                "reason": f"Minimum upload spacing active ({mins_since:.1f}m < {self.min_spacing_minutes}m).",
                "calendar": cal,
                "conflicts": conflicts,
            }

        if origin == "VYRO_CAMPAIGN":
            urgent_deadline = False
            if deadline_at:
                try:
                    dl_dt = datetime.fromisoformat(deadline_at.replace("Z", "+00:00"))
                    if dl_dt.tzinfo is None:
                        dl_dt = dl_dt.replace(tzinfo=timezone.utc)
                    hrs = (dl_dt - datetime.now(timezone.utc)).total_seconds() / 3600.0
                    urgent_deadline = 0 < hrs <= 24
                except ValueError:
                    pass

            if cal["today_vyro"] >= self.max_vyro_uploads_per_day:
                if urgent_deadline:
                    conflicts.append(f"Vyro daily share cap reached ({cal['today_vyro']}/{self.max_vyro_uploads_per_day}) while campaign {campaign_id} deadline < 24h.")
                return {
                    "allowed": False,
                    "decision": "defer",
                    "reason": f"Vyro daily share cap reached ({cal['today_vyro']}/{self.max_vyro_uploads_per_day}).",
                    "calendar": cal,
                    "conflicts": conflicts,
                }

            remaining_slots = self.max_uploads_per_day - cal["today_total"]
            if has_stronger_regular_queued and remaining_slots <= 1:
                if urgent_deadline:
                    conflicts.append(f"Stronger REGULAR video queued for last slot vs urgent Vyro campaign {campaign_id}.")
                return {
                    "allowed": False,
                    "decision": "defer",
                    "reason": "Deferred Vyro upload so it does not displace a stronger regular channel video.",
                    "calendar": cal,
                    "conflicts": conflicts,
                }

            impact = self.assess_vyro_channel_impact()
            if impact.get("throttle_vyro"):
                if urgent_deadline:
                    conflicts.append(f"Channel protection throttled Vyro while campaign {campaign_id} deadline < 24h; user review requested.")
                return {
                    "allowed": False,
                    "decision": "throttle",
                    "reason": impact["reason"],
                    "calendar": cal,
                    "conflicts": conflicts,
                }

        return {
            "allowed": True,
            "decision": "approve",
            "reason": f"Approved {origin} upload within shared channel calendar.",
            "calendar": cal,
            "conflicts": conflicts,
        }

    def get_dashboard_summary(self) -> Dict[str, Any]:
        return {
            "limits": {
                "max_uploads_per_day": self.max_uploads_per_day,
                "max_uploads_per_week": self.max_uploads_per_week,
                "max_vyro_uploads_per_day": self.max_vyro_uploads_per_day,
                "min_spacing_minutes": self.min_spacing_minutes,
            },
            "calendar": self.queue.get_calendar_stats(),
            "channel_impact": self.assess_vyro_channel_impact(),
        }
