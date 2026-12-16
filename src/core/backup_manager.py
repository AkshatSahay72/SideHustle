"""SideHustle Core — SQLite Backup & Rollback Manager (Section 9 & 11 Safeguards)

Uses sqlite3's online backup API to safely snapshot all SideHustle Core and Workspace
SQLite databases into logs/backups/ without locking active connections,
retaining the most recent backups to conserve disk space.
"""

import shutil
import sqlite3
from pathlib import Path
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional

from src.utils.config import LOGS_DIR
from src.utils.logger import logger

BACKUP_ROOT_DIR = LOGS_DIR / "backups"

MANAGED_DBS = (
    "growth_intelligence.db",
    "core_memory.db",
    "core_tasks.db",
    "core_workspaces.db",
    "core_learning.db",
)


class BackupManager:
    """Safe online SQLite backup & retention manager."""

    def __init__(self, logs_dir: Optional[Path] = None, backup_dir: Optional[Path] = None, max_backups: int = 5):
        self.logs_dir = Path(logs_dir or LOGS_DIR)
        self.backup_dir = Path(backup_dir or BACKUP_ROOT_DIR)
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        self.max_backups = max(1, int(max_backups))

    def create_backup(self) -> Dict[str, Any]:
        ts_label = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        snap_dir = self.backup_dir / f"backup_{ts_label}"
        snap_dir.mkdir(parents=True, exist_ok=True)

        backed_up: List[str] = []
        for db_name in MANAGED_DBS:
            src = self.logs_dir / db_name
            if not src.exists():
                continue
            dst = snap_dir / db_name
            try:
                with sqlite3.connect(str(src), timeout=10.0) as s_conn:
                    with sqlite3.connect(str(dst), timeout=10.0) as d_conn:
                        s_conn.backup(d_conn)
                backed_up.append(db_name)
            except Exception as e:
                logger.warning(f"[BackupManager] Failed to back up {db_name}: {e}")

        self._prune_old_backups()
        return {
            "status": "success",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "backup_dir": str(snap_dir),
            "databases": backed_up,
        }

    def _prune_old_backups(self):
        dirs = sorted(
            [d for d in self.backup_dir.iterdir() if d.is_dir() and d.name.startswith("backup_")],
            key=lambda p: p.name,
        )
        while len(dirs) > self.max_backups:
            oldest = dirs.pop(0)
            shutil.rmtree(oldest, ignore_errors=True)

    def get_last_backup(self) -> Optional[Dict[str, Any]]:
        if not self.backup_dir.exists():
            return None
        dirs = sorted(
            [d for d in self.backup_dir.iterdir() if d.is_dir() and d.name.startswith("backup_")],
            key=lambda p: p.name,
        )
        if not dirs:
            return None
        latest = dirs[-1]
        files = [f.name for f in latest.glob("*.db")]
        return {
            "name": latest.name,
            "databases": files,
            "count": len(files),
        }
