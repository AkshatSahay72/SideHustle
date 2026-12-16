"""SideHustle Core — Workspace Manager (Phase 7: Multi-Workspace Isolation)

Manages independent workspaces sharing SideHustle Core's ResourceManager, ModelRouter,
MemoryBrain, SkillBrain, and TaskScheduler without mixing project configs,
permissions, or memories.
"""

import json
import sqlite3
from pathlib import Path
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional

from src.utils.config import LOGS_DIR

CORE_WORKSPACES_DB_PATH = LOGS_DIR / "core_workspaces.db"


class WorkspaceManager:
    """SQLite-backed registry and permission boundary for SideHustle Core workspaces."""

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = Path(db_path or CORE_WORKSPACES_DB_PATH)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self):
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS workspaces (
                    workspace_id TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL,
                    description TEXT,
                    status TEXT NOT NULL DEFAULT 'active',
                    allowed_skills_json TEXT NOT NULL,
                    config_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            now = datetime.now(timezone.utc).isoformat()
            # Pre-register active Workspace 1 (YouTube)
            defaults = [
                (
                    "youtube_sidehustle",
                    "SideHustle (YouTube Shorts)",
                    "Autonomous hybrid clipping, voiceover, growth intelligence, and scheduled YouTube Shorts publishing.",
                    "active",
                    json.dumps([
                        "check_resources",
                        "memory_search",
                        "youtube_insights_snapshot",
                        "backup_databases",
                        "run_learning_experiment",
                        "inspect_media",
                        "run_youtube_clip_batch",
                    ]),
                    json.dumps({"data_dir": "output", "db": "logs/growth_intelligence.db"}),
                ),
                (
                    "vyro_campaigns",
                    "Vyro Creator Campaigns",
                    "Isolated autonomous Vyro campaign discovery, opportunity ranking, compliance, clip production, and payout tracking.",
                    "active",
                    json.dumps([
                        "check_resources",
                        "memory_search",
                        "backup_databases",
                        "inspect_media",
                        "vyro_discover_campaigns",
                        "vyro_rank_opportunities",
                        "vyro_run_cycle",
                    ]),
                    json.dumps({"data_dir": "output/vyro", "db": "logs/vyro_pipeline.db"}),
                ),
                (
                    "core_development",
                    "Core Agent Development",
                    "Controlled self-improvement, bottleneck observation, isolated test verification, and skill development.",
                    "active",
                    json.dumps([
                        "check_resources",
                        "memory_search",
                        "backup_databases",
                        "run_core_improvement_cycle",
                        "generate_daily_report",
                    ]),
                    json.dumps({"db": "logs/core_dev_experiments.db"}),
                ),
                (
                    "learning_datascience",
                    "Learning & Data Science",
                    "Isolated cross-project experiment tracking, Ridge modeling, and dataset analysis without mixing audiences or revenue.",
                    "active",
                    json.dumps([
                        "check_resources",
                        "memory_search",
                        "run_learning_experiment",
                        "generate_daily_report",
                    ]),
                    json.dumps({"db": "logs/core_learning.db"}),
                ),
            ]
            conn.execute("DELETE FROM workspaces WHERE workspace_id = 'sidequest'")
            for ws_id, name, desc, status, skills_j, cfg_j in defaults:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO workspaces
                    (workspace_id, display_name, description, status, allowed_skills_json, config_json, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (ws_id, name, desc, status, skills_j, cfg_j, now, now),
                )

    def list_workspaces(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM workspaces ORDER BY status ASC, workspace_id ASC").fetchall()
            out = []
            for r in rows:
                out.append({
                    "workspace_id": r["workspace_id"],
                    "display_name": r["display_name"],
                    "description": r["description"],
                    "status": r["status"],
                    "allowed_skills": json.loads(r["allowed_skills_json"] or "[]"),
                    "config": json.loads(r["config_json"] or "{}"),
                    "created_at": r["created_at"],
                })
            return out

    def get_workspace(self, workspace_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            r = conn.execute("SELECT * FROM workspaces WHERE workspace_id = ?", (workspace_id,)).fetchone()
            if not r:
                return None
            return {
                "workspace_id": r["workspace_id"],
                "display_name": r["display_name"],
                "description": r["description"],
                "status": r["status"],
                "allowed_skills": json.loads(r["allowed_skills_json"] or "[]"),
                "config": json.loads(r["config_json"] or "{}"),
                "created_at": r["created_at"],
            }

    def register_workspace(
        self,
        workspace_id: str,
        display_name: str,
        description: str = "",
        status: str = "active",
        allowed_skills: Optional[List[str]] = None,
        config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        skills = allowed_skills or ["check_resources", "memory_search"]
        cfg = config or {}
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO workspaces
                (workspace_id, display_name, description, status, allowed_skills_json, config_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (workspace_id, display_name, description, status, json.dumps(skills), json.dumps(cfg), now, now),
            )
        return self.get_workspace(workspace_id) or {}

    def is_skill_permitted(self, workspace_id: str, skill_name: str) -> bool:
        ws = self.get_workspace(workspace_id)
        if not ws or ws.get("status") != "active":
            return False
        allowed = ws.get("allowed_skills", [])
        return "*" in allowed or skill_name in allowed
