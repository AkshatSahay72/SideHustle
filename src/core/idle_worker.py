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
        if mode == OperatingMode.ECO:
            return {"status": "standby", "reason": "Eco mode active"}

        snap = self.rm.get_snapshot()
        heavy_ok, _ = self.rm.can_run_task_priority("heavy", snapshot=snap)
        profile = self.rm.get_schedule_profile()
        is_overnight = self.rm.is_overnight_window()
        idle_sec = float(snap.get("idle_seconds") or 0.0)

        # Enqueue recurring daily Core Development & Daily Report milestones (deduplicated per day)
        try:
            from datetime import datetime, timezone
            today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            self.ts.enqueue(
                workspace_id="core_development",
                skill_name="run_core_improvement_cycle",
                payload={"target_component": "core_scheduler"},
                priority=4,
                dedup_key=f"core_dev_daily_{today}",
                task_type="self_development",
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

        # In College Schedule daytime, only run heavy jobs if user is idle (>= 120s) or overnight
        allow_heavy = heavy_ok and (
            profile == ScheduleProfile.EXTENDED_24_7 or is_overnight or idle_sec >= 120.0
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
