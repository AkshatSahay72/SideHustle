"""SideHustle Core — Persistent Autonomous Task Scheduler (Phase 4)

SQLite-backed task queue supporting priorities, dependencies, scheduled execution,
crash recovery after restarts, retry limits, duplicate prevention, pause/resume,
resource-aware execution, and daily summaries.
"""

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional

from src.core.resource_manager import ResourceManager, ScheduleProfile
from src.core.skill_brain import SkillBrain
from src.utils.config import LOGS_DIR
from src.utils.logger import logger

CORE_TASKS_DB_PATH = LOGS_DIR / "core_tasks.db"

TASK_STATES = (
    "QUEUED",
    "ELIGIBILITY_CHECK",
    "RESOURCE_CHECK",
    "RUNNING",
    "PAUSED",
    "CHECKPOINTED",
    "VERIFYING",
    "RETRY_PENDING",
    "COMPLETED",
    "FAILED",
    "CANCELLED",
)
ELIGIBLE_DUE_STATES = ("pending", "QUEUED", "RETRY_PENDING", "CHECKPOINTED")
DONE_DEP_STATES = ("completed", "COMPLETED")


class TaskScheduler:
    """Persistent SQLite task queue & resource-aware executor."""

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = Path(db_path or CORE_TASKS_DB_PATH)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()
        self.recover_interrupted_tasks()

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
            existing_cols = {
                row["name"] for row in conn.execute("PRAGMA table_info(core_tasks)").fetchall()
            }
            migrations = {
                "task_type": "TEXT DEFAULT 'general'",
                "deadline_at": "TEXT DEFAULT ''",
                "resource_tier": "TEXT DEFAULT 'medium'",
                "checkpoint_json": "TEXT DEFAULT '{}'",
                "verification_json": "TEXT DEFAULT '{}'",
                "output_location": "TEXT DEFAULT ''",
                "completed_at": "TEXT DEFAULT ''",
            }
            for col, col_def in migrations.items():
                if col not in existing_cols:
                    conn.execute(f"ALTER TABLE core_tasks ADD COLUMN {col} {col_def}")

    def recover_interrupted_tasks(self) -> int:
        """Resets tasks left in 'running'/'RUNNING'/'VERIFYING' after an unexpected crash/restart."""
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, retries, max_retries FROM core_tasks WHERE status IN ('running', 'RUNNING', 'VERIFYING', 'RESOURCE_CHECK')"
            ).fetchall()
            recovered = 0
            for r in rows:
                if int(r["retries"]) < int(r["max_retries"]):
                    conn.execute(
                        "UPDATE core_tasks SET status='RETRY_PENDING', retries=retries+1, last_error='Recovered after restart', updated_at=? WHERE id=?",
                        (now, r["id"]),
                    )
                else:
                    conn.execute(
                        "UPDATE core_tasks SET status='FAILED', last_error='Exceeded max retries after restart', updated_at=? WHERE id=?",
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
        task_type: str = "general",
        deadline_at: str = "",
        resource_tier: str = "medium",
    ) -> Dict[str, Any]:
        """Adds a task to the persistent queue, preventing active duplicates via dedup_key."""
        now = datetime.now(timezone.utc).isoformat()
        sched = scheduled_for or now
        p_json = json.dumps(payload or {}, ensure_ascii=False)

        with self._connect() as conn:
            if dedup_key:
                dup = conn.execute(
                    """
                    SELECT id, status FROM core_tasks
                    WHERE workspace_id=? AND dedup_key=?
                      AND status IN ('pending','QUEUED','ELIGIBILITY_CHECK','RESOURCE_CHECK','running','RUNNING','VERIFYING','paused','PAUSED','CHECKPOINTED','RETRY_PENDING')
                    """,
                    (workspace_id, dedup_key),
                ).fetchone()
                if dup:
                    return {"id": int(dup["id"]), "status": dup["status"], "duplicate_prevented": True}

            cur = conn.execute(
                """
                INSERT INTO core_tasks
                (workspace_id, skill_name, payload_json, priority, depends_on_task_id, scheduled_for,
                 status, retries, max_retries, dedup_key, approved, task_type, deadline_at, resource_tier, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 'pending', 0, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    task_type,
                    deadline_at,
                    resource_tier,
                    now,
                    now,
                ),
            )
            return {"id": int(cur.lastrowid), "status": "pending", "duplicate_prevented": False}

    def save_checkpoint(self, task_id: int, checkpoint_data: Dict[str, Any]) -> bool:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE core_tasks SET status='CHECKPOINTED', checkpoint_json=?, updated_at=? WHERE id=?",
                (json.dumps(checkpoint_data, ensure_ascii=False), now, int(task_id)),
            )
            return cur.rowcount > 0

    def cancel_task(self, task_id: int, reason: str = "Cancelled") -> bool:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE core_tasks SET status='CANCELLED', last_error=?, updated_at=? WHERE id=?",
                (reason, now, int(task_id)),
            )
            return cur.rowcount > 0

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

    def _score_candidate(
        self,
        cand: Dict[str, Any],
        last_workspace_id: Optional[str],
        now_dt: datetime,
        rm: ResourceManager,
    ) -> float:
        score = float(cand.get("priority", 5)) * 10.0
        ws = cand.get("workspace_id") or ""
        if last_workspace_id and ws != last_workspace_id:
            score += 15.0  # Workspace anti-starvation fairness bonus

        dl = (cand.get("deadline_at") or "").strip()
        if dl:
            try:
                dl_dt = datetime.fromisoformat(dl.replace("Z", "+00:00"))
                if dl_dt.tzinfo is None:
                    dl_dt = dl_dt.replace(tzinfo=timezone.utc)
                hrs = (dl_dt - now_dt).total_seconds() / 3600.0
                if hrs <= 6:
                    score += 40.0
                elif hrs <= 24:
                    score += 25.0
                elif hrs <= 72:
                    score += 10.0
            except ValueError:
                pass

        created = (cand.get("created_at") or "").strip()
        if created:
            try:
                c_dt = datetime.fromisoformat(created.replace("Z", "+00:00"))
                if c_dt.tzinfo is None:
                    c_dt = c_dt.replace(tzinfo=timezone.utc)
                wait_hrs = max(0.0, (now_dt - c_dt).total_seconds() / 3600.0)
                score += min(20.0, wait_hrs * 5.0)
            except ValueError:
                pass

        tier = (cand.get("resource_tier") or "medium").lower()
        if rm.get_schedule_profile() == ScheduleProfile.COLLEGE_SCHEDULE and not rm.is_overnight_window() and tier == "heavy":
            score -= 12.0  # Prefer light/medium tasks during college daytime unless urgent
        return score

    def run_next_due_task(
        self,
        skill_brain: SkillBrain,
        workspace_id: Optional[str] = None,
        allow_heavy: bool = True,
    ) -> Dict[str, Any]:
        """Picks highest-value eligible due task with workspace fairness & sequential heavy locking."""
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        placeholders = ",".join("?" for _ in ELIGIBLE_DUE_STATES)
        sql = f"SELECT * FROM core_tasks WHERE status IN ({placeholders}) AND scheduled_for <= ?"
        params: List[Any] = list(ELIGIBLE_DUE_STATES) + [now]
        if workspace_id:
            sql += " AND workspace_id = ?"
            params.append(workspace_id)

        with self._connect() as conn:
            candidates = [dict(r) for r in conn.execute(sql, tuple(params)).fetchall()]
            last_row = conn.execute(
                "SELECT workspace_id FROM core_tasks WHERE status IN ('completed', 'COMPLETED') ORDER BY updated_at DESC LIMIT 1"
            ).fetchone()
            last_ws = last_row["workspace_id"] if last_row else None

        if not candidates:
            return {"status": "idle", "message": "No due pending tasks."}

        rm = skill_brain.rm
        eligible: List[tuple[float, Dict[str, Any]]] = []
        for cand in candidates:
            dep_id = cand.get("depends_on_task_id")
            if dep_id:
                with self._connect() as conn:
                    dep = conn.execute("SELECT status FROM core_tasks WHERE id = ?", (dep_id,)).fetchone()
                    if not dep or dep["status"] not in DONE_DEP_STATES:
                        continue
            skill_def = skill_brain.get_skill(cand["skill_name"])
            is_heavy = (cand.get("resource_tier") == "heavy") or (skill_def and skill_def.requires_heavy_resources)
            if is_heavy and not allow_heavy:
                continue
            eligible.append((self._score_candidate(cand, last_ws, now_dt, rm), cand))

        if not eligible:
            return {"status": "waiting_dependencies", "message": "Pending tasks are waiting on dependencies or heavy-tier window."}

        eligible.sort(key=lambda pair: (pair[0], -int(pair[1]["id"])), reverse=True)
        chosen = eligible[0][1]

        task_id = int(chosen["id"])
        skill_def = skill_brain.get_skill(chosen["skill_name"])
        is_heavy = (chosen.get("resource_tier") == "heavy") or (skill_def and skill_def.requires_heavy_resources)

        if is_heavy and not rm.acquire_heavy_lock(owner=f"task_{task_id}"):
            return {
                "status": "deferred_resources",
                "task_id": task_id,
                "reason": f"Heavy workload lock held by {rm.get_heavy_lock_owner()}.",
            }

        try:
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
                    verif = {"verified": True, "verified_at": end_ts}
                    out_loc = str((exec_res.get("result") or {}).get("output_path") or "")
                    conn.execute(
                        "UPDATE core_tasks SET status='completed', result_json=?, verification_json=?, output_location=?, completed_at=?, updated_at=? WHERE id=?",
                        (json.dumps(exec_res.get("result", {}), ensure_ascii=False), json.dumps(verif), out_loc, end_ts, end_ts, task_id),
                    )
                    return {"status": "completed", "task_id": task_id, "workspace_id": chosen["workspace_id"], "result": exec_res.get("result")}
                elif st == "deferred_resources":
                    conn.execute(
                        "UPDATE core_tasks SET status='PAUSED', last_error=?, updated_at=? WHERE id=?",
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
                    err_msg = str(exec_res.get("error", "Execution error"))
                    conn.execute(
                        "UPDATE core_tasks SET status=?, retries=retries+1, last_error=?, updated_at=? WHERE id=?",
                        (next_status, err_msg, end_ts, task_id),
                    )
                    # Auto-record structured mistake lesson in MemoryBrain for self-improvement
                    try:
                        skill_brain.mb.store_memory(
                            workspace_id=chosen["workspace_id"],
                            memory_type="mistake_lesson",
                            title=f"Failure in {chosen['skill_name']} (task #{task_id})",
                            content=f"status={next_status} retry={retries + 1}/{max_r} error={err_msg[:300]}",
                            importance=0.8,
                        )
                    except Exception:
                        pass
                    return {"status": next_status, "task_id": task_id, "error": err_msg}
        finally:
            if is_heavy:
                rm.release_heavy_lock(owner=f"task_{task_id}")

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
