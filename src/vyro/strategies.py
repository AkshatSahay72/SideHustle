"""Vyro Campaign Production Strategies A, B, C, D (Phase 8).

Selects the compliant production workflow for each campaign brief:
- Strategy A: Long-form source video -> SharedClipDiscoveryEngine -> clip production
- Strategy B: Preselected clips -> transcribe & edit ONLY when brief permits
- Strategy C: Original UGC / scripted creative -> brief concept & disclosure check
- Strategy D: Flat-fee Collab -> pre-publication review gate before live upload
"""

from typing import Any, Dict, List, Optional

from src.discovery.candidate_engine import SharedClipDiscoveryEngine
from src.vyro.db import VyroDatabase


class VyroCampaignStrategyRouter:
    """Routes a Vyro campaign to Strategy A, B, C, or D based on brief & rights."""

    def __init__(self, db: Optional[VyroDatabase] = None, discovery_engine: Optional[SharedClipDiscoveryEngine] = None):
        self.db = db or VyroDatabase()
        self.engine = discovery_engine or SharedClipDiscoveryEngine()

    @staticmethod
    def select_strategy(campaign: Dict[str, Any]) -> Dict[str, Any]:
        ctype = (campaign.get("campaign_type") or "standard").lower()
        reqs = campaign.get("content_requirements") or {}
        brief = (campaign.get("brief_text") or "").lower()
        sources = campaign.get("source_urls") or []
        preselected = reqs.get("preselected_clips") or []

        if ctype == "collab" or reqs.get("requires_pre_post_approval"):
            return {
                "strategy": "strategy_d_collab",
                "requires_pre_post_approval": True,
                "uses_shared_discovery": bool(sources),
                "description": "Flat-fee / Collab campaign: prepare creative and pause for pre-publication review.",
            }
        if reqs.get("requires_original_content") or ("ugc" in brief and not sources and not preselected):
            return {
                "strategy": "strategy_c_original_ugc",
                "requires_pre_post_approval": False,
                "uses_shared_discovery": False,
                "description": "Original UGC / scripted creative workflow (no source clipping).",
            }
        if preselected:
            editing_allowed = bool(reqs.get("editing_allowed", True))
            return {
                "strategy": "strategy_b_preselected_clips",
                "requires_pre_post_approval": False,
                "uses_shared_discovery": False,
                "editing_allowed": editing_allowed,
                "description": "Preselected clips workflow: edit/caption only where brief editing_restrictions permit.",
            }
        return {
            "strategy": "strategy_a_long_form",
            "requires_pre_post_approval": False,
            "uses_shared_discovery": True,
            "description": "Long-form source workflow powered by SharedClipDiscoveryEngine.",
        }

    def prepare_strategy_plan(
        self,
        campaign: Dict[str, Any],
        *,
        media_path: Optional[str] = None,
        transcriber: Any = None,
    ) -> Dict[str, Any]:
        plan = self.select_strategy(campaign)
        strat = plan["strategy"]
        cid = campaign["campaign_id"]
        reqs = campaign.get("content_requirements") or {}

        if strat == "strategy_a_long_form":
            src_urls = campaign.get("source_urls") or []
            if media_path and src_urls:
                res = self.engine.process_authorized_source(
                    media_path=media_path,
                    source_url_or_path=src_urls[0],
                    source_owner=campaign.get("brand_name") or "vyro_brand",
                    permission_basis=f"vyro_campaign:{cid}",
                    workspace_scope="vyro_campaigns",
                    campaign_id=cid,
                    brief_text=campaign.get("brief_text") or "",
                    target_platform=(campaign.get("platforms") or ["youtube_shorts"])[0],
                    transcriber=transcriber,
                )
                for cand in res.get("candidates", []):
                    self.engine.store.record_workspace_decision(
                        candidate_id=cand["candidate_id"],
                        workspace_id="vyro_campaigns",
                        campaign_id=cid,
                        decision="ranked_for_campaign",
                        reason=f"score={cand.get('score_total')}",
                    )
                plan["candidates"] = res.get("candidates", [])
            else:
                plan["candidates"] = []
        elif strat == "strategy_b_preselected_clips":
            plan["preselected_clips"] = reqs.get("preselected_clips") or []
            plan["can_crop_or_caption"] = bool(reqs.get("editing_allowed", True))
        elif strat == "strategy_c_original_ugc":
            plan["script_brief"] = {
                "title": campaign.get("title"),
                "brand_name": campaign.get("brand_name"),
                "disclosures": campaign.get("disclosures_required") or ["#ad"],
                "forbidden_terms": reqs.get("forbidden_terms") or [],
            }
        elif strat == "strategy_d_collab":
            plan["approval_gate"] = "PAUSED_APPROVAL_BEFORE_PUBLISH"

        return plan
