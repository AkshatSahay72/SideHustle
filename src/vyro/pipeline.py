"""Autonomous Vyro Pipeline Orchestrator (Phase 8).

Coordinates discovery, opportunity ranking, authorized campaign selection, clip
production, compliance verification, publishing/assisted handoff, retry recovery,
and state reporting while respecting ResourceManager and personal channel priorities.
"""

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from src.core.resource_manager import ResourceManager
from src.vyro.compliance import VyroComplianceEngine
from src.vyro.db import VyroDatabase
from src.vyro.discovery import VyroCampaignDiscovery
from src.vyro.intelligence import VyroOpportunityIntelligence
from src.vyro.learning import VyroLearningEngine
from src.vyro.producer import VyroClipProducer
from src.vyro.publisher import VyroPublishingManager
from src.vyro.strategies import VyroCampaignStrategyRouter


class VyroPipelineOrchestrator:
    """End-to-end autonomous orchestrator for Vyro campaigns."""

    def __init__(
        self,
        db: Optional[VyroDatabase] = None,
        resource_manager: Optional[ResourceManager] = None,
        creator_region: str = "IN",
    ):
        self.db = db or VyroDatabase()
        self.rm = resource_manager or ResourceManager()
        self.discovery = VyroCampaignDiscovery(db=self.db)
        self.intelligence = VyroOpportunityIntelligence(db=self.db, creator_region=creator_region)
        self.compliance = VyroComplianceEngine(db=self.db)
        self.producer = VyroClipProducer(db=self.db)
        self.publisher = VyroPublishingManager(db=self.db)
        self.learning = VyroLearningEngine(db=self.db)
        self.strategies = VyroCampaignStrategyRouter(db=self.db)
        self.db.recover_interrupted_jobs()

    def get_status_snapshot(self) -> Dict[str, Any]:
        campaigns = self.db.list_campaigns(limit=50)
        active = [c for c in campaigns if c.get("status") == "active"]
        jobs = self.db.list_jobs(limit=100)
        earnings = self.db.get_earnings_summary()
        accounts = self.db.list_accounts()

        blockers: List[str] = []
        paused = [j for j in jobs if j.get("state") == "PAUSED_APPROVAL"]
        ready_pub = [j for j in jobs if j.get("state") == "READY_TO_PUBLISH"]
        awaiting_sub = [j for j in jobs if j.get("state") == "PUBLISHED"]
        failed = [j for j in jobs if j.get("state") == "FAILED"]
        pending_auth = [c for c in active if c.get("authorization_status") == "pending"]

        if pending_auth:
            blockers.append(f"{len(pending_auth)} active campaign(s) awaiting user participation authorization.")
        if paused:
            blockers.append(f"{len(paused)} clip(s) paused in PAUSED_APPROVAL for compliance/collab review.")
        if ready_pub:
            blockers.append(f"{len(ready_pub)} clip(s) ready for assisted publish/URL confirmation.")
        if awaiting_sub:
            blockers.append(f"{len(awaiting_sub)} live post(s) awaiting Vyro submission reference.")
        if not any(a.get("authorized") for a in accounts):
            blockers.append("No authorized Vyro social account connected.")

        mon = self.discovery.get_monitor_state()
        return {
            "campaigns_total": len(campaigns),
            "active_campaigns": len(active),
            "availability_state": mon.get("availability_state", "no_campaigns_available"),
            "last_successful_check": mon.get("last_successful_check"),
            "reason_no_work": mon.get("reason_no_work", ""),
            "india_eligible_count": mon.get("india_eligible_count", 0),
            "pending_authorization": len(pending_auth),
            "jobs_total": len(jobs),
            "paused_approval": len(paused),
            "ready_to_publish": len(ready_pub),
            "published_awaiting_submission": len(awaiting_sub),
            "under_review": sum(1 for j in jobs if j.get("state") in ("SUBMITTED", "UNDER_REVIEW")),
            "approved": sum(1 for j in jobs if j.get("state") in ("APPROVED", "PERFORMANCE_TRACKING", "EARNINGS_VERIFIED", "PAYOUT_RECORDED")),
            "rejected": sum(1 for j in jobs if j.get("state") == "REJECTED"),
            "failed": len(failed),
            "earnings": earnings,
            "accounts": accounts,
            "blockers": blockers,
            "learning": self.learning.generate_insights(),
        }

    def run_autonomous_cycle(self, allow_heavy_production: bool = True, max_jobs_per_cycle: int = 1) -> Dict[str, Any]:
        """Runs discovery, ranking, retry recovery, and (if resources permit) clip production."""
        mon = self.discovery.get_monitor_state()
        if mon.get("availability_state") == "DORMANT_REGION_UNAVAILABLE":
            return {
                "status": "dormant",
                "reason": mon.get("reason_no_work", "Vyro archived operationally (DORMANT_REGION_UNAVAILABLE)."),
                "snapshot": self.get_status_snapshot(),
            }
        if self.rm.is_emergency_stopped():
            return {"status": "paused", "reason": "Emergency stop is active."}

        snap = self.rm.get_snapshot()
        light_ok, light_reason = self.rm.can_run_task_priority("light", snapshot=snap)
        heavy_ok, heavy_reason = self.rm.can_run_task_priority("heavy", snapshot=snap)

        if not light_ok:
            return {"status": "deferred", "reason": f"Light tasks deferred: {light_reason}"}

        disc_res = self.discovery.run_discovery_cycle()
        ranked = self.intelligence.rank_campaigns(status="active")

        processed_jobs: List[Dict[str, Any]] = []
        now_iso = datetime.now(timezone.utc).isoformat()

        # 1. Process ready retries or compliance-checked jobs first
        for j in self.db.list_jobs(limit=50):
            if len(processed_jobs) >= max_jobs_per_cycle:
                break
            state = j.get("state")
            camp = self.db.get_campaign(j["campaign_id"])
            if not camp or camp.get("status") != "active":
                continue

            if state == "RETRY_WAIT" and (j.get("next_retry_at") or "") <= now_iso:
                if allow_heavy_production and heavy_ok:
                    res = self.producer.produce_clip_for_job(camp, j)
                    processed_jobs.append(res)
            elif state == "QUALITY_CHECKED":
                rep = self.compliance.verify_clip(camp, j)
                res = self.db.transition_job(j["job_id"], rep["recommended_state"], compliance_report=rep)
                if rep["passed"] and res:
                    res = self.publisher.publish_and_prepare_submission(camp, res)
                processed_jobs.append(res or j)
            elif state == "COMPLIANCE_CHECKED":
                res = self.publisher.publish_and_prepare_submission(camp, j)
                processed_jobs.append(res)

        # 2. If capacity remains and heavy production allowed, pick top authorized eligible campaign
        if allow_heavy_production and heavy_ok and len(processed_jobs) < max_jobs_per_cycle:
            for cand in ranked:
                if cand["eligibility_status"] != "eligible":
                    continue
                camp = self.db.get_campaign(cand["campaign_id"])
                if not camp or camp.get("authorization_status") != "authorized":
                    continue
                plat = (cand.get("eligible_connected_platforms") or ["youtube_shorts"])[0]
                accts = [a for a in self.db.list_accounts(platform=plat) if a.get("authorized")]
                if not accts:
                    continue
                acct_id = accts[0]["account_id"]
                if self.db.count_posts_last_24h(acct_id, camp["campaign_id"]) >= 5:
                    continue

                src_url = (camp.get("source_urls") or [""])[0]
                job = self.db.create_job(
                    campaign_id=camp["campaign_id"],
                    platform=plat,
                    account_identity=acct_id,
                    source_url=src_url,
                    title=camp.get("title", "Vyro Clip"),
                    initial_state="SELECTED",
                )
                prod_res = self.producer.produce_clip_for_job(camp, job)
                if prod_res.get("state") == "QUALITY_CHECKED":
                    rep = self.compliance.verify_clip(camp, prod_res)
                    comp_res = self.db.transition_job(prod_res["job_id"], rep["recommended_state"], compliance_report=rep)
                    if rep["passed"] and comp_res:
                        comp_res = self.publisher.publish_and_prepare_submission(camp, comp_res)
                    processed_jobs.append(comp_res or prod_res)
                else:
                    processed_jobs.append(prod_res)
                break

        return {
            "status": "ok",
            "discovery": disc_res,
            "ranked_count": len(ranked),
            "heavy_allowed": allow_heavy_production and heavy_ok,
            "heavy_reason": heavy_reason,
            "processed_jobs": processed_jobs,
            "snapshot": self.get_status_snapshot(),
        }
