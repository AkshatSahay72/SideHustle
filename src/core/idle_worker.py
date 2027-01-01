"""SideHustle Core — Hybrid Idle Background Worker

Runs lightweight periodic checks (every 60s) and executes at most one due
TaskScheduler item per tick when ResourceManager permits (Balanced/Performance
modes, not emergency-stopped, RAM/VRAM healthy). Zero model loading in Eco mode.
"""

import threading
from typing import Optional, Dict, Any

from src.core.resource_manager import ResourceManager, OperatingMode, ScheduleProfile
from src.core.skill_brain import SkillBrain
from src.core.scheduler import TaskScheduler
from src.utils.logger import logger


class CoreIdleWorker:
    """Resource-aware background tick runner for SideHustle Core."""

    def __init__(
        self,
        resource_manager: Optional[ResourceManager] = None,
        skill_brain: Optional[SkillBrain] = None,
        scheduler: Optional[TaskScheduler] = None,
        interval_sec: float = 60.0,
    ):
        self.rm = resource_manager or ResourceManager()
        self.sb = skill_brain or SkillBrain(resource_manager=self.rm)
        self.ts = scheduler or TaskScheduler()
        self.interval_sec = float(interval_sec)
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def tick(self) -> Dict[str, Any]:
        """Executes at most one due task sequentially if operating profile & resources permit."""
        if self.rm.is_emergency_stopped():
            return {"status": "paused", "reason": "Emergency stop active"}

        mode = self.rm.get_mode()
        snap = self.rm.get_snapshot()
        light_ok, _ = self.rm.can_run_task_priority("light", snapshot=snap)
        heavy_ok, _ = self.rm.can_run_task_priority("heavy", snapshot=snap)
        profile = self.rm.get_schedule_profile()
        is_overnight = self.rm.is_overnight_window()
        idle_sec = float(snap.get("idle_seconds") or 0.0)

        if not light_ok:
            return {"status": "standby", "reason": "Light resource floor not met"}

        # Enqueue recurring hands-free autonomous tasks (deduplicated per day / 6h / week)
        try:
            from datetime import datetime, timezone
            now_utc = datetime.now(timezone.utc)
            today = now_utc.strftime("%Y-%m-%d")
            trend_slot = f"{today}_h{now_utc.hour // 6}"
            news_slot = f"{today}_h{now_utc.hour // 3}"
            iso = now_utc.isocalendar()
            week_key = f"{iso.year}-W{iso.week:02d}"

            self.ts.enqueue(
                workspace_id="youtube_sidehustle",
                skill_name="world_news_research",
                payload={},
                priority=6,
                dedup_key=f"world_news_{news_slot}",
                task_type="news_research",
                resource_tier="light",
            )
            self.ts.enqueue(
                workspace_id="core_development",
                skill_name="recursive_self_learn",
                payload={},
                priority=5,
                dedup_key=f"self_learn_{today}",
                task_type="self_learning",
                resource_tier="light",
            )
            self.ts.enqueue(
                workspace_id="youtube_sidehustle",
                skill_name="refresh_trends",
                payload={},
                priority=5,
                dedup_key=f"trends_{trend_slot}",
                task_type="trend_research",
                resource_tier="light",
            )
            self.ts.enqueue(
                workspace_id="youtube_sidehustle",
                skill_name="youtube_insights_snapshot",
                payload={},
                priority=5,
                dedup_key=f"yt_insights_{trend_slot}",
                task_type="analytics_sync",
                resource_tier="light",
            )
            self.ts.enqueue(
                workspace_id="youtube_sidehustle",
                skill_name="reconcile_publishing_queue",
                payload={},
                priority=5,
                dedup_key=f"pub_reconcile_{trend_slot}",
                task_type="self_healing",
                resource_tier="light",
            )
            self.ts.enqueue(
                workspace_id="learning_datascience",
                skill_name="sync_intelligence",
                payload={},
                priority=5,
                dedup_key=f"intel_sync_{today}",
                task_type="continuous_learning",
                resource_tier="light",
            )
            self.ts.enqueue(
                workspace_id="learning_datascience",
                skill_name="run_learning_experiment",
                payload={},
                priority=4,
                dedup_key=f"learn_exp_{today}",
                task_type="model_calibration",
                resource_tier="light",
            )
            self.ts.enqueue(
                workspace_id="core_development",
                skill_name="backup_databases",
                payload={},
                priority=3,
                dedup_key=f"db_backup_{today}",
                task_type="safety_backup",
                resource_tier="light",
            )
            self.ts.enqueue(
                workspace_id="youtube_sidehustle",
                skill_name="plan_weekly_longform",
                payload={},
                priority=4,
                dedup_key=f"longform_plan_{week_key}",
                task_type="longform_planning",
                resource_tier="light",
            )
            self.ts.enqueue(
                workspace_id="youtube_sidehustle",
                skill_name="research_longform_topic",
                payload={},
                priority=4,
                dedup_key=f"longform_research_{week_key}",
                task_type="longform_research",
                resource_tier="light",
            )
            self.ts.enqueue(
                workspace_id="youtube_sidehustle",
                skill_name="run_story_monologue_batch",
                payload={"target_minutes": 5.0},
                priority=3,
                dedup_key=f"story_monologue_{week_key}",
                task_type="longform_story_production",
                resource_tier="heavy",
            )
            self.ts.enqueue(
                workspace_id="core_development",
                skill_name="run_core_improvement_cycle",
                payload={"target_component": "core_scheduler"},
                priority=4,
                dedup_key=f"core_dev_daily_{today}",
                task_type="self_development",
                resource_tier="light",
            )
            self.ts.enqueue(
                workspace_id="core_development",
                skill_name="sync_cloud_telemetry",
                payload={},
                priority=4,
                dedup_key=f"telemetry_sync_{today}",
                task_type="telemetry_sync",
                resource_tier="light",
            )
            if is_overnight:
                self.ts.enqueue(
                    workspace_id="learning_datascience",
                    skill_name="generate_daily_report",
                    payload={},
                    priority=3,
                    dedup_key=f"daily_report_{today}",
                    task_type="reporting",
                    resource_tier="light",
                )
        except Exception as e:
            logger.debug(f"[SideHustleCore] Recurring milestone enqueue skipped: {e}")

        # Heavy GPU jobs require non-ECO mode + healthy headroom + (Extended 24/7 or overnight or idle >= 120s)
        allow_heavy = (
            mode != OperatingMode.ECO
            and heavy_ok
            and (profile == ScheduleProfile.EXTENDED_24_7 or is_overnight or idle_sec >= 120.0)
        )
        return self.ts.run_next_due_task(self.sb, allow_heavy=allow_heavy)

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, name="SideHustleCoreIdleWorker", daemon=True)
        self._thread.start()
        logger.info(f"[SideHustleCore] Idle worker started (interval={self.interval_sec}s).")

    def stop(self):
        self._stop_event.set()

    def _loop(self):
        while not self._stop_event.wait(self.interval_sec):
            try:
                res = self.tick()
                if res.get("status") not in ("idle", "standby", "paused"):
                    logger.info(f"[SideHustleCore] Idle tick result: {res.get('status')} (task={res.get('task_id')})")
            except Exception as e:
                logger.debug(f"[SideHustleCore] Idle tick skipped: {e}")
