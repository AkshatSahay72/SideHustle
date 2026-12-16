"""SideHustle Core — Persistent Autonomous Task Scheduler (Phase 4)

SQLite-backed task queue supporting priorities, dependencies, scheduled execution,
crash recovery after restarts, retry limits, duplicate prevention, pause/resume,
resource-aware execution, and daily summaries.
"""

import json
import sqlite3
from pathlib import Path
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional

from src.core.skill_brain import SkillBrain
from src.utils.config import LOGS_DIR
from src.utils.logger import logger

CORE_TASKS_DB_PATH = LOGS_DIR / "core_tasks.db"


class TaskScheduler:
    """Persistent SQLite task queue & resource-aware executor."""

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = Path(db_path or CORE_TASKS_DB_PATH)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()
        self.recover_interrupted_tasks()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self):
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS core_tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    workspace_id TEXT NOT NULL,
                    skill_name TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    priority INTEGER DEFAULT 5,
                    depends_on_task_id INTEGER,
                    scheduled_for TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    retries INTEGER DEFAULT 0,
                    max_retries INTEGER DEFAULT 2,
                    dedup_key TEXT,
                    approved INTEGER DEFAULT 0,
                    result_json TEXT,
                    last_error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_tasks_status_sched
                ON core_tasks(status, scheduled_for, priority DESC);
                """
            )

    def recover_interrupted_tasks(self) -> int:
        """Resets tasks left in 'running' after an unexpected crash/restart."""
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            rows = conn.execute("SELECT id, retries, max_retries FROM core_tasks WHERE status = 'running'").fetchall()
            recovered = 0
            for r in rows:
                if int(r["retries"]) < int(r["max_retries"]):
                    conn.execute(
                        "UPDATE core_tasks SET status='pending', retries=retries+1, last_error='Recovered after restart', updated_at=? WHERE id=?",
                        (now, r["id"]),
                    )
                else:
                    conn.execute(
                        "UPDATE core_tasks SET status='failed', last_error='Exceeded max retries after restart', updated_at=? WHERE id=?",
                        (now, r["id"]),
                    )
                recovered += 1
            return recovered

    def enqueue(
        self,
        workspace_id: str,
        skill_name: str,
        payload: Optional[Dict[str, Any]] = None,
        priority: int = 5,
        depends_on_task_id: Optional[int] = None,
        scheduled_for: Optional[str] = None,
        max_retries: int = 2,
        dedup_key: Optional[str] = None,
        approved: bool = False,
    ) -> Dict[str, Any]:
        """Adds a task to the persistent queue, preventing active duplicates via dedup_key."""
        now = datetime.now(timezone.utc).isoformat()
        sched = scheduled_for or now
        p_json = json.dumps(payload or {}, ensure_ascii=False)

        with self._connect() as conn:
            if dedup_key:
                dup = conn.execute(
                    "SELECT id, status FROM core_tasks WHERE workspace_id=? AND dedup_key=? AND status IN ('pending','running','paused')",
                    (workspace_id, dedup_key),
                ).fetchone()
                if dup:
                    return {"id": int(dup["id"]), "status": dup["status"], "duplicate_prevented": True}

            cur = conn.execute(
                """
                INSERT INTO core_tasks
                (workspace_id, skill_name, payload_json, priority, depends_on_task_id, scheduled_for,
                 status, retries, max_retries, dedup_key, approved, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 'pending', 0, ?, ?, ?, ?, ?)
                """,
                (
                    workspace_id,
                    skill_name,
                    p_json,
                    int(priority),
                    depends_on_task_id,
                    sched,
                    int(max_retries),
                    dedup_key,
                    1 if approved else 0,
                    now,
                    now,
                ),
            )
            return {"id": int(cur.lastrowid), "status": "pending", "duplicate_prevented": False}

    def set_task_status(self, task_id: int, status: str) -> bool:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE core_tasks SET status=?, updated_at=? WHERE id=?",
                (status, now, int(task_id)),
            )
            return cur.rowcount > 0

    def list_tasks(self, workspace_id: Optional[str] = None, limit: int = 25) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM core_tasks"
        params: List[Any] = []
        if workspace_id:
            sql += " WHERE workspace_id = ?"
            params.append(workspace_id)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(sql, tuple(params)).fetchall()]

    def run_next_due_task(self, skill_brain: SkillBrain, workspace_id: Optional[str] = None) -> Dict[str, Any]:
        """Picks highest-priority due pending task whose dependency completed and executes it safely."""
        now = datetime.now(timezone.utc).isoformat()
        sql = "SELECT * FROM core_tasks WHERE status = 'pending' AND scheduled_for <= ?"
        params: List[Any] = [now]
        if workspace_id:
            sql += " AND workspace_id = ?"
            params.append(workspace_id)
        sql += " ORDER BY priority DESC, id ASC"

        with self._connect() as conn:
            candidates = [dict(r) for r in conn.execute(sql, tuple(params)).fetchall()]

        if not candidates:
            return {"status": "idle", "message": "No due pending tasks."}

        chosen = None
        for cand in candidates:
            dep_id = cand.get("depends_on_task_id")
            if dep_id:
                with self._connect() as conn:
                    dep = conn.execute("SELECT status FROM core_tasks WHERE id = ?", (dep_id,)).fetchone()
                    if not dep or dep["status"] != "completed":
                        continue
            chosen = cand
            break

        if not chosen:
            return {"status": "waiting_dependencies", "message": "Pending tasks are waiting on dependencies."}

        task_id = int(chosen["id"])
        with self._connect() as conn:
            conn.execute("UPDATE core_tasks SET status='running', updated_at=? WHERE id=?", (now, task_id))

        payload = json.loads(chosen.get("payload_json") or "{}")
        exec_res = skill_brain.execute(
            name=chosen["skill_name"],
            params=payload,
            workspace_id=chosen["workspace_id"],
            approved=bool(chosen.get("approved", 0)),
        )

        end_ts = datetime.now(timezone.utc).isoformat()
        st = exec_res.get("status")
        with self._connect() as conn:
            if st == "success":
                conn.execute(
                    "UPDATE core_tasks SET status='completed', result_json=?, updated_at=? WHERE id=?",
                    (json.dumps(exec_res.get("result", {}), ensure_ascii=False), end_ts, task_id),
                )
                return {"status": "completed", "task_id": task_id, "result": exec_res.get("result")}
            elif st == "deferred_resources":
                conn.execute(
                    "UPDATE core_tasks SET status='pending', last_error=?, updated_at=? WHERE id=?",
                    (exec_res.get("error", "Deferred due to resources"), end_ts, task_id),
                )
                return {"status": "deferred_resources", "task_id": task_id, "reason": exec_res.get("error")}
            elif st == "blocked_approval":
                conn.execute(
                    "UPDATE core_tasks SET status='blocked_approval', last_error=?, updated_at=? WHERE id=?",
                    (exec_res.get("error", "Approval required"), end_ts, task_id),
                )
                return {"status": "blocked_approval", "task_id": task_id, "reason": exec_res.get("error")}
            else:
                retries = int(chosen.get("retries", 0))
                max_r = int(chosen.get("max_retries", 2))
                next_status = "pending" if retries < max_r else "failed"
                conn.execute(
                    "UPDATE core_tasks SET status=?, retries=retries+1, last_error=?, updated_at=? WHERE id=?",
                    (next_status, exec_res.get("error", "Execution error"), end_ts, task_id),
                )
                return {"status": next_status, "task_id": task_id, "error": exec_res.get("error")}

    def get_daily_summary(self, workspace_id: Optional[str] = None) -> Dict[str, Any]:
        today_prefix = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        sql = "SELECT status, COUNT(*) as cnt FROM core_tasks WHERE created_at LIKE ?"
        params: List[Any] = [f"{today_prefix}%"]
        if workspace_id:
            sql += " AND workspace_id = ?"
            params.append(workspace_id)
        sql += " GROUP BY status"

        counts: Dict[str, int] = {}
        with self._connect() as conn:
            for r in conn.execute(sql, tuple(params)).fetchall():
                counts[str(r["status"])] = int(r["cnt"])
        return {
            "date": today_prefix,
            "workspace_id": workspace_id or "all",
            "counts": counts,
            "pending_total": counts.get("pending", 0),
            "completed_today": counts.get("completed", 0),
            "failed_today": counts.get("failed", 0),
        }
