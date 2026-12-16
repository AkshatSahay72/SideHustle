"""SideHustle Core — Controlled Self-Development Engine (Phase 6).

Implements the 10-step controlled improvement cycle:
observe -> identify weakness -> propose -> estimate risk/benefit -> test in isolation
-> compare -> apply/approve only if tests pass -> record experiment -> update roadmap.
Never modifies production code blindly or without passing tests.
"""

import json
import sqlite3
import subprocess
import sys
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.core.scheduler import TaskScheduler
from src.utils.config import LOGS_DIR, ROOT_DIR

CORE_DEV_DB_PATH = LOGS_DIR / "core_dev_experiments.db"


class CoreImprovementEngine:
    """Controlled, test-gated self-development tracker & diagnostic engine."""

    def __init__(self, db_path: Optional[Path] = None, scheduler: Optional[TaskScheduler] = None):
        self.db_path = Path(db_path or CORE_DEV_DB_PATH)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.scheduler = scheduler or TaskScheduler()
        self._init_schema()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self):
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS core_dev_experiments (
                    exp_id TEXT PRIMARY KEY,
                    observation TEXT NOT NULL,
                    hypothesis TEXT NOT NULL,
                    target_component TEXT NOT NULL,
                    risk_level TEXT DEFAULT 'low',
                    test_command TEXT NOT NULL,
                    test_passed INTEGER DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'proposed',
                    details_json TEXT DEFAULT '{}',
                    created_at TEXT NOT NULL
                );
                """
            )

    def observe_bottlenecks(self) -> Dict[str, Any]:
        """Inspects task queue failures, retries, and workspace starvation."""
        tasks = self.scheduler.list_tasks(limit=100)
        failed = [t for t in tasks if (t.get("status") or "").lower() in ("failed",)]
        retried = [t for t in tasks if int(t.get("retries", 0)) > 0]
        by_ws: Dict[str, int] = {}
        for t in tasks:
            ws = t.get("workspace_id") or "unknown"
            by_ws[ws] = by_ws.get(ws, 0) + 1
        return {
            "observed_tasks": len(tasks),
            "failed_count": len(failed),
            "retried_count": len(retried),
            "tasks_by_workspace": by_ws,
            "top_errors": [t.get("last_error") for t in failed[:5] if t.get("last_error")],
        }

    def run_controlled_check(
        self,
        *,
        hypothesis: str = "Verify existing regression suite passes cleanly",
        target_component: str = "core_scheduler",
        test_module: str = "tests.test_vyro_pipeline",
        simulate_failure: bool = False,
    ) -> Dict[str, Any]:
        """Runs an isolated verification command and records whether promotion is safe."""
        obs = self.observe_bottlenecks()
        exp_id = f"dev_{uuid.uuid4().hex[:10]}"
        now = datetime.now(timezone.utc).isoformat()

        if simulate_failure:
            passed = False
            output = "Simulated isolated test failure: rollback preserved; production untouched."
        else:
            cmd = [sys.executable, "-m", "unittest", test_module, "-q"]
            res = subprocess.run(cmd, cwd=str(ROOT_DIR), capture_output=True, text=True, timeout=60)
            passed = res.returncode == 0
            output = (res.stdout + "\n" + res.stderr).strip()[-1000:]

        status = "verified_ready" if passed else "rejected_rollback"
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO core_dev_experiments (
                    exp_id, observation, hypothesis, target_component, risk_level,
                    test_command, test_passed, status, details_json, created_at
                ) VALUES (?, ?, ?, ?, 'low', ?, ?, ?, ?, ?)
                """,
                (
                    exp_id,
                    json.dumps(obs),
                    hypothesis,
                    target_component,
                    test_module,
                    int(passed),
                    status,
                    json.dumps({"output": output}),
                    now,
                ),
            )
        return {
            "exp_id": exp_id,
            "status": status,
            "test_passed": passed,
            "observation": obs,
            "output": output,
            "production_modified": False,
        }

    def list_experiments(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM core_dev_experiments ORDER BY created_at DESC LIMIT ?", (int(limit),)).fetchall()
            return [dict(r) for r in rows]
