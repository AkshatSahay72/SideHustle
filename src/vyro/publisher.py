"""Vyro Publishing & Submission Manager (Phases 6 & 7).

Manages isolated account publishing, Collab pre-posting review gates, live URL
verification, Vyro submission tracking, and independent per-campaign earnings.
Never marks a clip SUBMITTED without confirmation or APPROVED without verification.
"""

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from src.core.publishing_coordinator import UnifiedPublishingCoordinator
from src.upload.publishing_queue import PublishingQueue
from src.utils.logger import logger
from src.vyro.db import VyroDatabase


class VyroPublishingManager:
    """Publishes compliant Vyro clips via the shared channel coordinator and tracks submissions."""

    def __init__(
        self,
        db: Optional[VyroDatabase] = None,
        coordinator: Optional[UnifiedPublishingCoordinator] = None,
        queue: Optional[PublishingQueue] = None,
    ):
        self.db = db or VyroDatabase()
        self.queue = queue or PublishingQueue()
        self.coordinator = coordinator or UnifiedPublishingCoordinator(queue=self.queue)

    def publish_and_prepare_submission(self, campaign: Dict[str, Any], job: Dict[str, Any]) -> Dict[str, Any]:
        job_id = job["job_id"]
        platform = (job.get("platform") or "youtube_shorts").lower()

        if job.get("state") not in ("COMPLIANCE_CHECKED", "READY_TO_PUBLISH"):
            return {"status": "skipped", "reason": f"Job {job_id} not compliance-checked (state={job.get('state')})."}

        # Collab campaigns require pre-posting review before going live
        if campaign.get("campaign_type") == "collab" and job.get("state") != "READY_TO_PUBLISH":
            return self.db.transition_job(
                job_id,
                "PAUSED_APPROVAL",
                last_error="Collab campaign requires pre-posting review approval before live upload.",
            ) or {}

        # Find isolated authorized account
        accounts = [a for a in self.db.list_accounts(platform=platform) if a.get("authorized")]
        if not accounts:
            return self.db.transition_job(
                job_id,
                "PAUSED_APPROVAL",
                last_error=f"No authorized Vyro {platform} account connected.",
            ) or {}

        account = accounts[0]
        clip_path = Path(job.get("clip_path") or "")
        if not clip_path.exists():
            return self.db.transition_job(job_id, "FAILED", last_error="Rendered clip file missing on disk.") or {}

        # Coordinate with the shared YouTube channel calendar before publishing
        if platform == "youtube_shorts":
            coord = self.coordinator.evaluate_upload_candidate(
                content_origin="VYRO_CAMPAIGN",
                campaign_id=campaign["campaign_id"],
                deadline_at=str(campaign.get("deadline_at") or ""),
            )
            if not coord.get("allowed"):
                target_state = "PAUSED_APPROVAL" if coord.get("conflicts") else "COMPLIANCE_CHECKED"
                return self.db.transition_job(
                    job_id,
                    target_state,
                    last_error=coord.get("reason") or "Deferred by unified publishing coordinator.",
                ) or {}

            # Route through the shared PublishingQueue & YouTubeAPIScheduler (preserving source file for Vyro)
            try:
                from src.upload.youtube_api import TOKEN_FILE

                if TOKEN_FILE.exists():
                    pub_job = self.queue.create_job(
                        video_path=str(clip_path),
                        title=job.get("title") or campaign.get("title") or "Short",
                        description=job.get("caption_text") or "",
                        source_video_id=job.get("source_url") or "",
                        content_origin="VYRO_CAMPAIGN",
                        campaign_id=campaign["campaign_id"],
                        initial_state="READY_TO_UPLOAD",
                    )
                    pq_res = self.queue.process_job(pub_job["job_id"], delete_after_verify=False)
                    if pq_res.get("status") == "published":
                        pq_job = pq_res.get("job") or {}
                        now = datetime.now(timezone.utc).isoformat()
                        return self.db.transition_job(
                            job_id,
                            "PUBLISHED",
                            account_identity=account["account_id"],
                            published_url=pq_job.get("youtube_url") or "",
                            platform_post_id=pq_job.get("youtube_video_id") or "",
                            published_at=now,
                            submission_status="awaiting_vyro_submission",
                        ) or {}
            except Exception as e:
                logger.warning(f"[VyroPublisher] Shared YouTube upload failed for {job_id}: {e}")
                return self.db.schedule_job_retry(job_id, str(e))

        # Assisted publishing handoff (when IG/X API or dedicated OAuth token is not configured)
        return self.db.transition_job(
            job_id,
            "READY_TO_PUBLISH",
            account_identity=account["account_id"],
            last_error=(
                f"Assisted publish ready for {platform} ({account['handle']}). "
                f"Upload {clip_path} and record live URL via /api/vyro/jobs/{job_id}/confirm-publish."
            ),
        ) or {}

    def confirm_live_post(self, job_id: str, published_url: str, platform_post_id: str = "") -> Dict[str, Any]:
        """Records a verified live post URL (after assisted or API upload)."""
        if not published_url.strip().startswith("http"):
            raise ValueError("Valid live post URL (https://...) is required.")
        now = datetime.now(timezone.utc).isoformat()
        return self.db.transition_job(
            job_id,
            "PUBLISHED",
            published_url=published_url.strip(),
            platform_post_id=platform_post_id.strip(),
            published_at=now,
            submission_status="awaiting_vyro_submission",
            last_error="",
        ) or {}

    def confirm_vyro_submission(self, job_id: str, submission_id: str, status: str = "UNDER_REVIEW") -> Dict[str, Any]:
        """Records official Vyro submission confirmation (never assumes SUBMITTED without reference)."""
        if not submission_id.strip():
            raise ValueError("Vyro submission reference ID is required.")
        job = self.db.get_job(job_id)
        if not job:
            raise ValueError(f"Job {job_id} not found.")
        campaign = self.db.get_campaign(job["campaign_id"]) or {}

        target_state = status if status in ("SUBMITTED", "UNDER_REVIEW", "APPROVED", "REJECTED") else "UNDER_REVIEW"
        updated = self.db.transition_job(
            job_id,
            target_state,
            submission_id=submission_id.strip(),
            submission_status=target_state.lower(),
            last_error="",
        )
        # Initialize independent earnings tracking row
        self.db.record_earnings(
            {
                "campaign_id": job["campaign_id"],
                "job_id": job_id,
                "submission_id": submission_id.strip(),
                "video_id": job.get("platform_post_id", ""),
                "social_platform": job.get("platform", ""),
                "published_url": job.get("published_url", ""),
                "publication_time": job.get("published_at", ""),
                "verified_views": 0,
                "min_view_threshold": int(campaign.get("min_views", 5000)),
                "campaign_rate_cpm": float(campaign.get("cpm_usd", 0.0)),
                "remaining_budget_usd": float(campaign.get("remaining_budget_usd", 0.0)),
                "approval_status": target_state.lower(),
                "pending_earnings_usd": 0.0,
                "approved_earnings_usd": 0.0,
            }
        )
        return updated or {}

    def update_performance_and_earnings(
        self,
        job_id: str,
        *,
        verified_views: int,
        approval_status: str = "approved",
        approved_earnings_usd: Optional[float] = None,
        actual_payout_usd: float = 0.0,
        payment_date: str = "",
        rejection_reason: str = "",
    ) -> Dict[str, Any]:
        """Updates verified views and distinguishes pending vs approved vs paid revenue."""
        job = self.db.get_job(job_id)
        if not job:
            raise ValueError(f"Job {job_id} not found.")
        campaign = self.db.get_campaign(job["campaign_id"]) or {}

        min_views = int(campaign.get("min_views", 5000))
        cpm = float(campaign.get("cpm_usd", 0.0))
        max_cap = float(campaign.get("max_payout_per_clip_usd", 1000.0))
        rem_budget = float(campaign.get("remaining_budget_usd", 0.0))

        # Vyro rule: post must individually hit min_views before earning
        eligible_views = verified_views if verified_views >= min_views else 0
        raw_est = min(max_cap, (eligible_views / 1000.0) * cpm)

        status_l = approval_status.strip().lower()
        if status_l == "rejected":
            self.db.transition_job(job_id, "REJECTED", rejection_reason=rejection_reason or "Rejected by Vyro review")
            pending_usd = 0.0
            approved_usd = 0.0
        elif actual_payout_usd > 0:
            self.db.transition_job(job_id, "PAYOUT_RECORDED")
            pending_usd = 0.0
            approved_usd = float(approved_earnings_usd if approved_earnings_usd is not None else raw_est)
        elif status_l == "approved" and approved_earnings_usd is not None:
            self.db.transition_job(job_id, "EARNINGS_VERIFIED")
            pending_usd = 0.0
            approved_usd = float(approved_earnings_usd)
        elif status_l == "approved":
            self.db.transition_job(job_id, "PERFORMANCE_TRACKING")
            pending_usd = round(raw_est, 2)
            approved_usd = 0.0
        else:
            self.db.transition_job(job_id, "UNDER_REVIEW")
            pending_usd = round(raw_est, 2)
            approved_usd = 0.0

        return self.db.record_earnings(
            {
                "campaign_id": job["campaign_id"],
                "job_id": job_id,
                "submission_id": job.get("submission_id", ""),
                "video_id": job.get("platform_post_id", ""),
                "social_platform": job.get("platform", ""),
                "published_url": job.get("published_url", ""),
                "publication_time": job.get("published_at", ""),
                "verified_views": int(verified_views),
                "min_view_threshold": min_views,
                "campaign_rate_cpm": cpm,
                "remaining_budget_usd": rem_budget,
                "approval_status": status_l,
                "pending_earnings_usd": pending_usd,
                "approved_earnings_usd": approved_usd,
                "available_balance_usd": max(0.0, approved_usd - actual_payout_usd),
                "actual_payout_usd": float(actual_payout_usd),
                "payment_date": payment_date,
            }
        )
