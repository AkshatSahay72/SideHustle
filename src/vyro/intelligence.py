"""Vyro Opportunity Intelligence & Ranking Engine (Phase 3).

Evaluates campaigns on realistic return per production hour rather than raw CPM alone.
Flags unusual content licenses (e.g., perpetual/irrevocable) and checks India
platform compatibility before recommending participation.
"""

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from src.vyro.db import VyroDatabase
from src.vyro.feasibility import get_platform_compatibility


class VyroOpportunityIntelligence:
    """Ranks Vyro campaigns by realistic ROI, eligibility, and production feasibility."""

    def __init__(self, db: Optional[VyroDatabase] = None, creator_region: str = "IN"):
        self.db = db or VyroDatabase()
        self.creator_region = creator_region

    def evaluate_campaign(self, campaign: Dict[str, Any]) -> Dict[str, Any]:
        cid = campaign["campaign_id"]
        platforms = campaign.get("platforms") or []
        compat = get_platform_compatibility(platforms, region=self.creator_region)
        usable_platforms = compat["usable_platforms"]

        # Check connected authorized Vyro accounts
        accounts = self.db.list_accounts()
        connected_platforms = {a["platform"] for a in accounts if a.get("authorized")}
        eligible_platforms = [p for p in usable_platforms if p in connected_platforms]

        # Realistic inputs
        cpm = max(0.0, float(campaign.get("cpm_usd", 0.0)))
        rem_budget = max(0.0, float(campaign.get("remaining_budget_usd", 0.0)))
        min_views = max(1, int(campaign.get("min_views", 5000)))
        max_clip_cap = max(1.0, float(campaign.get("max_payout_per_clip_usd", 1000.0)))
        source_urls = campaign.get("source_urls") or []
        viable_clips = max(1, len(source_urls) * 2) if source_urls else 0

        # Estimate production effort & local compute/API cost
        est_hours_per_clip = 0.45 if source_urls else 1.0
        est_cost_usd_per_clip = 0.05  # Local Whisper/FFmpeg/Ollama; minimal Gemini fallback

        # Realistic expected views per clip (conservative: 1.5x min_views, capped by budget)
        expected_views_per_clip = min_views * 1.5
        raw_expected_payout = min(max_clip_cap, (expected_views_per_clip / 1000.0) * cpm)
        # Budget safety factor: penalize nearly-exhausted campaigns
        budget_ratio = min(1.0, rem_budget / max(50.0, raw_expected_payout * 3.0))
        realistic_payout = raw_expected_payout * budget_ratio
        expected_earnings_per_hr = max(0.0, (realistic_payout - est_cost_usd_per_clip) / max(0.25, est_hours_per_clip))

        # Deadline urgency factor
        deadline_score = 10.0
        dl = (campaign.get("deadline_at") or "").strip()
        if dl:
            try:
                dl_dt = datetime.fromisoformat(dl.replace("Z", "+00:00"))
                if dl_dt.tzinfo is None:
                    dl_dt = dl_dt.replace(tzinfo=timezone.utc)
                hrs_left = (dl_dt - datetime.now(timezone.utc)).total_seconds() / 3600.0
                if hrs_left <= 0:
                    deadline_score = 0.0
                elif hrs_left < 12:
                    deadline_score = 4.0  # Tight window
                elif hrs_left < 72:
                    deadline_score = 12.0
                else:
                    deadline_score = 15.0
            except ValueError:
                pass

        # Historical campaign performance bonus (from isolated Vyro DB)
        hist_bonus = self._historical_bonus(cid)

        # Eligibility determination
        if not compat["compatible"]:
            eligibility = "ineligible_region"
        elif not source_urls:
            eligibility = "missing_source_footage"
        elif rem_budget <= 0:
            eligibility = "budget_exhausted"
        elif deadline_score == 0.0:
            eligibility = "expired"
        elif not eligible_platforms:
            eligibility = "needs_account_auth"
        else:
            eligibility = "eligible"

        # Composite Opportunity Score (0 - 100)
        score = 0.0
        if compat["compatible"] and rem_budget > 0 and deadline_score > 0:
            roi_pts = min(40.0, expected_earnings_per_hr * 2.5)
            budget_pts = min(20.0, (rem_budget / 500.0) * 10.0)
            source_pts = min(15.0, viable_clips * 3.0)
            min_view_penalty = max(0.0, (min_views - 5000) / 5000.0 * 5.0)
            collab_penalty = 5.0 if campaign.get("campaign_type") == "collab" else 0.0
            license_penalty = 10.0 if campaign.get("unusual_license_flag") else 0.0
            score = max(
                0.0,
                min(100.0, roi_pts + budget_pts + source_pts + deadline_score + hist_bonus - min_view_penalty - collab_penalty - license_penalty),
            )

        self.db.update_campaign_evaluation(
            cid,
            eligibility_status=eligibility,
            opportunity_score=round(score, 2),
            expected_earnings_per_hour=round(expected_earnings_per_hr, 2),
        )

        return {
            "campaign_id": cid,
            "title": campaign.get("title"),
            "eligibility_status": eligibility,
            "usable_platforms": usable_platforms,
            "eligible_connected_platforms": eligible_platforms,
            "excluded_platforms": compat["excluded_platforms"],
            "viable_clip_count": viable_clips,
            "estimated_production_cost_usd": est_cost_usd_per_clip,
            "expected_earnings_per_hour": round(expected_earnings_per_hr, 2),
            "opportunity_score": round(score, 2),
            "unusual_license_flag": bool(campaign.get("unusual_license_flag")),
            "requires_user_authorization": campaign.get("authorization_status") != "authorized",
        }

    def rank_campaigns(self, status: str = "active") -> List[Dict[str, Any]]:
        campaigns = self.db.list_campaigns(status=status, limit=100)
        evaluated = [self.evaluate_campaign(c) for c in campaigns]
        evaluated.sort(key=lambda x: (x["eligibility_status"] == "eligible", x["opportunity_score"]), reverse=True)
        return evaluated

    def _historical_bonus(self, campaign_id: str) -> float:
        summary = self.db.get_earnings_summary()
        recs = [r for r in summary.get("records", []) if r.get("campaign_id") == campaign_id]
        if not recs:
            return 5.0  # Neutral exploration prior
        approved = sum(1 for r in recs if r.get("approval_status") == "approved")
        return min(15.0, (approved / len(recs)) * 15.0)
