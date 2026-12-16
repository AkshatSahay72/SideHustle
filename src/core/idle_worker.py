"""SideHustle Core — Hybrid Idle Background Worker

Runs lightweight periodic checks (every 60s) and executes at most one due
TaskScheduler item per tick when ResourceManager permits (Balanced/Performance
modes, not emergency-stopped, RAM/VRAM healthy). Zero model loading in Eco mode.
"""

import threading
from typing import Optional, Dict, Any

from src.core.resource_manager import ResourceManager, OperatingMode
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
        """Executes at most one due task if operating mode and resources permit."""
        if self.rm.is_emergency_stopped():
            return {"status": "paused", "reason": "Emergency stop active"}
        if self.rm.get_mode() == OperatingMode.ECO:
            return {"status": "standby", "reason": "Eco mode active"}
        return self.ts.run_next_due_task(self.sb)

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
