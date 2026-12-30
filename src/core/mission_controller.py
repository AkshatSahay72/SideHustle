"""SideHustle Core — Intelligent Daily Mission Controller & Operational Insight Report.

Inspects local time, verified YouTube publications, persistent publishing queue,
recent genre/format diversity, and Light/Medium/Heavy resource availability before
deciding whether to recover/upload an existing clip, wait for resources, or
produce a new diverse Short.
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from src.analytics.learning_repo import PersistentLearningRepository
from src.core.resource_manager import ResourceManager
from src.evaluation.content_intelligence import ContentIntelligenceEngine
from src.upload.publishing_queue import PublishingQueue
from src.utils.config import LOGS_DIR
from src.utils.logger import logger

OPERATIONAL_INSIGHT_FILE = LOGS_DIR / "operational_insight.json"


class DailyMissionController:
    """Autonomous mission planner & operational insight generator."""

    def __init__(
        self,
        queue: Optional[PublishingQueue] = None,
        resource_manager: Optional[ResourceManager] = None,
        learning_repo: Optional[PersistentLearningRepository] = None,
        insight_file: Optional[Path] = None,
    ):
        self.queue = queue or PublishingQueue()
        self.rm = resource_manager or ResourceManager()
        self.repo = learning_repo or PersistentLearningRepository(db_path=self.queue.db_path)
        self.insight_file = Path(insight_file or OPERATIONAL_INSIGHT_FILE)

    def generate_operational_insight_report(
        self,
        daily_target: int = 3,
        snapshot: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Generates and persists the internal operational insight report."""
        now_local = datetime.now().astimezone()
        q_sum = self.queue.get_queue_summary()
        verified_today = int(q_sum.get("verified_today", 0))
        processing_today = int(q_sum.get("processing_today", 0))
        effective_today = int(q_sum.get("today_uploaded_total", verified_today + processing_today))
        remaining = max(0, int(daily_target) - effective_today)
        last_pub = q_sum.get("last_published")
        recent_hist = self.repo.get_recent_publishing_history(limit=10)
        recent_genres = [h.get("content_category") for h in recent_hist if h.get("content_category")]
        recent_formats = [h.get("presentation_format") for h in recent_hist if h.get("presentation_format")]

        snap = snapshot or self.rm.get_snapshot()
        light_ok, light_reason = self.rm.can_run_task_priority("light", snapshot=snap)
        med_ok, med_reason = self.rm.can_run_task_priority("medium", snapshot=snap)
        heavy_ok, heavy_reason = self.rm.can_run_task_priority("heavy", snapshot=snap)

        next_job = self.queue.get_next_actionable_job()
        next_diversity = ContentIntelligenceEngine.select_diverse_topic_and_format(recent_history=recent_hist)

        alerts = []
        if self.rm.is_emergency_stopped():
            action = "pause_emergency_stop"
            reason = "Emergency stop is active."
        elif next_job:
            action = "process_pending_upload"
            reason = f"Finish pending/retry upload job {next_job['job_id']} (state={next_job['state']}) before generating new clips."
        elif remaining <= 0:
            action = "goal_met_standby"
            reason = f"Daily publishing target met ({verified_today}/{daily_target} verified PUBLISHED)."
        elif not snap.get("network_ok", True):
            action = "wait_for_network"
            reason = "Network unavailable; deferring YouTube fetch/upload."
            alerts.append(reason)
        elif not heavy_ok:
            action = "run_light_research_only" if light_ok else "wait_for_resources"
            reason = f"Heavy production deferred ({heavy_reason}); light={light_ok}."
        else:
            action = "produce_and_publish"
            reason = (
                f"Daily goal {verified_today}/{daily_target} incomplete; selected neglected/diverse "
                f"category '{next_diversity['content_category']}' in format '{next_diversity['presentation_format']}'."
            )

        if q_sum.get("failed_jobs"):
            alerts.append(f"{len(q_sum['failed_jobs'])} failed upload job(s) exceeded retries and need review.")

        # Inspect isolated Vyro pipeline state (own channel daily goals remain protected)
        vyro_summary: Dict[str, Any] = {}
        try:
            from src.vyro.pipeline import VyroPipelineOrchestrator

            vyro_snap = VyroPipelineOrchestrator(resource_manager=self.rm).get_status_snapshot()
            vyro_summary = {
                "availability_state": vyro_snap.get("availability_state", "no_campaigns_available"),
                "active_campaigns": vyro_snap.get("active_campaigns", 0),
                "pending_authorization": vyro_snap.get("pending_authorization", 0),
                "ready_to_publish": vyro_snap.get("ready_to_publish", 0),
                "published_awaiting_submission": vyro_snap.get("published_awaiting_submission", 0),
                "approved_earnings_usd": (vyro_snap.get("earnings") or {}).get("approved_earnings_usd", 0.0),
                "pending_earnings_usd": (vyro_snap.get("earnings") or {}).get("pending_earnings_usd", 0.0),
                "blockers": vyro_snap.get("blockers", []),
            }
            is_vyro_dormant = vyro_snap.get("availability_state") == "DORMANT_REGION_UNAVAILABLE"
            if (not is_vyro_dormant) and action == "goal_met_standby" and vyro_snap.get("active_campaigns", 0) > 0 and heavy_ok:
                action = "run_vyro_cycle"
                reason = "Personal channel daily goal met; spare capacity allocated to active Vyro campaigns."
        except Exception as err:
            logger.debug(f"[MissionController] Vyro status check skipped: {err}")

        report = {
            "generated_at": now_local.isoformat(),
            "local_date": now_local.strftime("%Y-%m-%d"),
            "daily_target": int(daily_target),
            "published_today": verified_today,
            "remaining_target": remaining,
            "last_successful_upload": {
                "video_id": last_pub.get("youtube_video_id") if last_pub else None,
                "url": last_pub.get("youtube_url") if last_pub else None,
                "verified_at": last_pub.get("verified_at") if last_pub else None,
                "title": last_pub.get("title") if last_pub else None,
            },
            "recent_genres": recent_genres[:5],
            "recent_formats": recent_formats[:5],
            "queue_counts": q_sum.get("counts", {}),
            "pending_uploads": len(q_sum.get("pending_jobs", [])),
            "failed_jobs_count": len(q_sum.get("failed_jobs", [])),
            "needs_approval_count": len(q_sum.get("needs_approval_jobs", [])),
            "resources": {
                "mode": snap.get("mode"),
                "ram_avail_gb": (snap.get("ram") or {}).get("available_gb"),
                "cpu_pct": snap.get("cpu_pct"),
                "vram_free_mb": (snap.get("gpu") or {}).get("vram_free_mb"),
                "disk_free_gb": snap.get("disk_free_gb"),
                "network_ok": snap.get("network_ok"),
                "tiers": {
                    "light": {"ok": light_ok, "reason": light_reason},
                    "medium": {"ok": med_ok, "reason": med_reason},
                    "heavy": {"ok": heavy_ok, "reason": heavy_reason},
                },
            },
            "recommended_action": action,
            "reason": reason,
            "next_diverse_plan": next_diversity,
            "pending_job_id": next_job["job_id"] if next_job else None,
            "attention_required": len(alerts) > 0,
            "alerts": alerts,
            "vyro": vyro_summary,
        }

        try:
            self.insight_file.parent.mkdir(parents=True, exist_ok=True)
            self.insight_file.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception as err:
            logger.debug(f"[MissionController] Could not write insight file: {err}")

        return report

    def run_cycle(
        self,
        daily_target: int = 3,
        uploader: Any = None,
        snapshot: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Recovers interrupted uploads, evaluates operational report, and executes pending upload if due."""
        recovered = self.queue.recover_interrupted_jobs()
        if recovered:
            logger.info(f"[MissionController] Recovered {recovered} interrupted UPLOADING job(s).")
        reconciled = self.queue.reconcile_processing_jobs(uploader=uploader)
        if reconciled:
            logger.info(f"[MissionController] Reconciled {reconciled} YOUTUBE_PROCESSING job(s) to PUBLISHED.")

        report = self.generate_operational_insight_report(daily_target=daily_target, snapshot=snapshot)
        action = report["recommended_action"]

        if action == "process_pending_upload" and report.get("pending_job_id"):
            pq_res = self.queue.process_job(report["pending_job_id"], uploader=uploader)
            # Refresh report after processing pending upload
            report = self.generate_operational_insight_report(daily_target=daily_target, snapshot=snapshot)
            return {"action": "processed_pending_upload", "upload_result": pq_res, "report": report}

        return {"action": action, "report": report}
