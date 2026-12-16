"""SideHustle Core — Daily Autonomous Report & Overnight Runner (Phase 7).

Generates the 10-section daily operational report (YouTube, Vyro, Core Dev, Learning,
completed/queued/blocked tasks, thermal/resource observations, discoveries, priorities)
and executes sequential overnight workloads safely.
"""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.core.improvement_engine import CoreImprovementEngine
from src.core.mission_controller import DailyMissionController
from src.core.resource_manager import ResourceManager
from src.core.scheduler import TaskScheduler
from src.core.skill_brain import SkillBrain
from src.utils.config import LOGS_DIR


class DailyAutonomousReport:
    """Builds and persists the daily autonomous summary report."""

    def __init__(
        self,
        resource_manager: Optional[ResourceManager] = None,
        scheduler: Optional[TaskScheduler] = None,
        mission_controller: Optional[DailyMissionController] = None,
        improvement_engine: Optional[CoreImprovementEngine] = None,
        reports_dir: Optional[Path] = None,
    ):
        self.rm = resource_manager or ResourceManager()
        self.scheduler = scheduler or TaskScheduler()
        self.mc = mission_controller or DailyMissionController(resource_manager=self.rm)
        self.imp = improvement_engine or CoreImprovementEngine(scheduler=self.scheduler)
        self.reports_dir = Path(reports_dir or LOGS_DIR)

    def generate(self, daily_target: int = 3, save_to_disk: bool = True) -> Dict[str, Any]:
        now_local = datetime.now().astimezone()
        date_str = now_local.strftime("%Y-%m-%d")
        snap = self.rm.get_snapshot()
        mission = self.mc.generate_operational_insight_report(daily_target=daily_target, snapshot=snap)
        tasks = self.scheduler.list_tasks(limit=100)

        completed = [t for t in tasks if (t.get("status") or "").lower() == "completed"]
        queued = [t for t in tasks if (t.get("status") or "").lower() in ("pending", "queued", "retry_pending", "checkpointed")]
        blocked_or_failed = [t for t in tasks if (t.get("status") or "").lower() in ("failed", "blocked_approval", "paused")]

        vyro_snap: Dict[str, Any] = {}
        try:
            from src.vyro.pipeline import VyroPipelineOrchestrator
            vyro_snap = VyroPipelineOrchestrator(resource_manager=self.rm).get_status_snapshot()
        except Exception:
            vyro_snap = {}

        earn = vyro_snap.get("earnings") or {}
        exps = self.imp.list_experiments(limit=5)
        gpu = snap.get("gpu") or {}
        ram = snap.get("ram") or {}

        report = {
            "generated_at": now_local.isoformat(),
            "date": date_str,
            "schedule_profile": snap.get("schedule_profile"),
            "is_overnight": snap.get("is_overnight"),
            "1_youtube_progress": {
                "published_today": mission.get("published_today", 0),
                "daily_target": mission.get("daily_target", daily_target),
                "remaining_target": mission.get("remaining_target", 0),
                "recommended_action": mission.get("recommended_action"),
            },
            "2_vyro_progress": {
                "active_campaigns": vyro_snap.get("active_campaigns", 0),
                "under_review": vyro_snap.get("under_review", 0),
                "approved": vyro_snap.get("approved", 0),
                "pending_earnings_usd": earn.get("pending_earnings_usd", 0.0),
                "approved_earnings_usd": earn.get("approved_earnings_usd", 0.0),
                "actual_payout_usd": earn.get("actual_payout_usd", 0.0),
                "blockers": vyro_snap.get("blockers", []),
            },
            "3_core_agent_development": {
                "recent_experiments": len(exps),
                "latest_status": exps[0].get("status") if exps else "none",
            },
            "4_learning_and_data_analysis": {
                "vyro_approval_rate_pct": (vyro_snap.get("learning") or {}).get("approval_rate_pct"),
                "vyro_earnings_per_hour_usd": (vyro_snap.get("learning") or {}).get("earnings_per_production_hour_usd"),
            },
            "5_tasks_completed": [{"id": t["id"], "workspace": t["workspace_id"], "skill": t["skill_name"]} for t in completed[:10]],
            "6_tasks_queued": [{"id": t["id"], "workspace": t["workspace_id"], "skill": t["skill_name"], "status": t["status"]} for t in queued[:10]],
            "7_failed_or_blocked": [{"id": t["id"], "workspace": t["workspace_id"], "status": t["status"], "error": t.get("last_error")} for t in blocked_or_failed[:10]],
            "8_resource_and_thermal": {
                "ram_available_gb": ram.get("available_gb"),
                "cpu_pct": snap.get("cpu_pct"),
                "vram_free_mb": gpu.get("vram_free_mb"),
                "gpu_temp_c": gpu.get("temp_c"),
                "disk_free_gb": snap.get("disk_free_gb"),
                "network_ok": snap.get("network_ok"),
            },
            "9_discoveries": mission.get("alerts", []),
            "10_next_priorities": [
                mission.get("reason"),
                f"Queued tasks across workspaces: {len(queued)}",
            ],
        }

        if save_to_disk:
            self.reports_dir.mkdir(parents=True, exist_ok=True)
            out_path = self.reports_dir / f"daily_report_{date_str}.json"
            out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
            report["report_path"] = str(out_path)
        return report


class OvernightRunner:
    """Executes eligible queued tasks sequentially during overnight/extended windows."""

    def __init__(
        self,
        resource_manager: Optional[ResourceManager] = None,
        scheduler: Optional[TaskScheduler] = None,
        skill_brain: Optional[SkillBrain] = None,
    ):
        self.rm = resource_manager or ResourceManager()
        self.scheduler = scheduler or TaskScheduler()
        self.sb = skill_brain or SkillBrain(resource_manager=self.rm)

    def run_overnight_pass(self, max_tasks: int = 3, force_overnight: bool = False) -> Dict[str, Any]:
        if self.rm.is_emergency_stopped():
            return {"status": "paused", "reason": "Emergency stop active."}
        if not force_overnight and not self.rm.is_overnight_window():
            return {"status": "deferred", "reason": "Outside configured overnight window."}

        executed: List[Dict[str, Any]] = []
        for _ in range(max(1, int(max_tasks))):
            snap = self.rm.get_snapshot()
            heavy_ok, _ = self.rm.can_run_task_priority("heavy", snapshot=snap)
            res = self.scheduler.run_next_due_task(self.sb, allow_heavy=heavy_ok)
            if res.get("status") in ("idle", "waiting_dependencies"):
                break
            executed.append(res)

        report = DailyAutonomousReport(resource_manager=self.rm, scheduler=self.scheduler).generate()
        return {
            "status": "completed",
            "executed_count": len(executed),
            "executed": executed,
            "morning_report": report,
        }
