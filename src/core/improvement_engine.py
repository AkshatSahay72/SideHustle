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

                CREATE TABLE IF NOT EXISTS self_learn_notes (
                    note_id TEXT PRIMARY KEY,
                    category TEXT NOT NULL,
                    mistake_summary TEXT NOT NULL,
                    improvement_action TEXT NOT NULL,
                    occurrences INTEGER DEFAULT 1,
                    source TEXT DEFAULT 'runtime',
                    status TEXT NOT NULL DEFAULT 'open',
                    first_seen_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL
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

    @staticmethod
    def _categorize_mistake(text: str) -> tuple[str, str]:
        low = (text or "").lower()
        if any(k in low for k in ("429", "rate limit", "confirm you", "bot", "reload")):
            return "youtube_rate_limit", "Increase backoff cooldown between yt-dlp requests and diversify source queries."
        if any(k in low for k in ("oauth", "token", "invalid_grant", "unauthorized", "401")):
            return "oauth_auth", "Refresh YouTube OAuth token and verify credential scopes before scheduling."
        if any(k in low for k in ("timeout", "timed out")):
            return "timeout", "Reduce heavy payload size or check resource headroom before retrying."
        if any(k in low for k in ("below", "threshold", "lacks viral")):
            return "low_virality_score", "Refine search queries toward higher-retention discussions and stronger opening hooks."
        if any(k in low for k in ("publishing gate", "blocked", "approval")):
            return "publishing_gate", "Filter out risky/unoriginal sources earlier during discovery."
        if any(k in low for k in ("upload failed", "processing")):
            return "upload_failure", "Run queue reconciliation and verify network stability before new renders."
        return "general_error", "Inspect recent logs and add targeted guard/retry logic for this failure."

    def run_recursive_self_learn(self) -> Dict[str, Any]:
        """Reviews recent task failures & pipeline decisions, logs mistakes, and saves actionable improvement lessons."""
        now = datetime.now(timezone.utc).isoformat()
        raw_mistakes: List[tuple[str, str]] = []

        # 1. Scheduler failures
        obs = self.observe_bottlenecks()
        for err in obs.get("top_errors") or []:
            if err:
                raw_mistakes.append(("scheduler", str(err)))

        # 2. Pipeline decision trace mistakes/rejections
        dec_file = LOGS_DIR / "pipeline_decisions.json"
        if dec_file.exists():
            try:
                decs = json.loads(dec_file.read_text(encoding="utf-8"))
                if isinstance(decs, list):
                    for d in decs[-60:]:
                        st = str(d.get("status") or "").lower()
                        if st in ("upload_failed", "error", "blocked_gate", "rejected"):
                            raw_mistakes.append((f"pipeline:{st}", str(d.get("reason") or d.get("title") or st)))
            except Exception:
                pass

        grouped: Dict[str, Dict[str, Any]] = {}
        for src, msg in raw_mistakes:
            cat, action = self._categorize_mistake(msg)
            if cat not in grouped:
                grouped[cat] = {"category": cat, "count": 0, "sample": msg[:260], "action": action, "source": src}
            grouped[cat]["count"] += 1

        lessons_saved = 0
        with self._connect() as conn:
            for cat, info in grouped.items():
                nid = f"sl_{cat}"
                existing = conn.execute("SELECT occurrences FROM self_learn_notes WHERE note_id = ?", (nid,)).fetchone()
                if existing:
                    conn.execute(
                        """
                        UPDATE self_learn_notes
                        SET mistake_summary = ?, improvement_action = ?, occurrences = ?, last_seen_at = ?
                        WHERE note_id = ?
                        """,
                        (info["sample"], info["action"], int(info["count"]), now, nid),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO self_learn_notes
                        (note_id, category, mistake_summary, improvement_action, occurrences, source, status, first_seen_at, last_seen_at)
                        VALUES (?, ?, ?, ?, ?, ?, 'open', ?, ?)
                        """,
                        (nid, cat, info["sample"], info["action"], int(info["count"]), info["source"], now, now),
                    )
                lessons_saved += 1

        # Also persist concise lessons into MemoryBrain so other agents can retrieve them
        if grouped:
            try:
                from src.core.memory_brain import MemoryBrain
                mb = MemoryBrain()
                for cat, info in grouped.items():
                    mb.store_memory(
                        workspace_id="core_development",
                        memory_type="mistake_lesson",
                        title=f"Recurring {cat} (x{info['count']})",
                        content=f"[{cat} x{info['count']}] Mistake: {info['sample']} | Improve: {info['action']}",
                        importance=min(0.95, 0.55 + 0.08 * int(info["count"])),
                        embed_now=False,
                    )
            except Exception as mb_err:
                logger.debug(f"[SelfLearn] MemoryBrain store skipped: {mb_err}")

        return {
            "status": "learned",
            "mistakes_scanned": len(raw_mistakes),
            "categories_found": len(grouped),
            "lessons_saved": lessons_saved,
            "improvements": list(grouped.values()),
        }

    def list_self_learn_notes(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM self_learn_notes ORDER BY occurrences DESC, last_seen_at DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
            return [dict(r) for r in rows]
