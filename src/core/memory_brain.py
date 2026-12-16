"""SideHustle Core — Memory Brain (Phase 2: Persistent & Semantic Memory)

Provides workspace-isolated structured memory (preferences, decisions, procedures,
task outcomes, lessons learned) in SQLite, plus on-demand semantic retrieval via
local Ollama `nomic-embed-text` (keep_alive=0 so it never stays co-resident with qwen3:4b).
Falls back cleanly to local lexical scoring in Eco mode or when Ollama is unavailable.
"""

import json
import math
import sqlite3
import hashlib
import requests
from pathlib import Path
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional

from src.core.resource_manager import ResourceManager
from src.core.model_router import OLLAMA_BASE_URL, EMBEDDING_LOCAL_MODEL
from src.utils.config import LOGS_DIR
from src.utils.logger import logger

CORE_MEMORY_DB_PATH = LOGS_DIR / "core_memory.db"


def _cosine_similarity(a: List[float], b: List[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na <= 1e-9 or nb <= 1e-9:
        return 0.0
    return dot / (na * nb)


def _lexical_similarity(query: str, text: str) -> float:
    q_tokens = {t for t in query.lower().split() if len(t) > 2}
    if not q_tokens:
        return 0.0
    t_tokens = {t for t in text.lower().split() if len(t) > 2}
    if not t_tokens:
        return 0.0
    overlap = len(q_tokens & t_tokens)
    return overlap / math.sqrt(len(q_tokens) * len(t_tokens))


class MemoryBrain:
    """Workspace-isolated structured + semantic memory engine."""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        resource_manager: Optional[ResourceManager] = None,
        ollama_url: str = OLLAMA_BASE_URL,
    ):
        self.db_path = Path(db_path or CORE_MEMORY_DB_PATH)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.rm = resource_manager or ResourceManager()
        self.ollama_url = ollama_url.rstrip("/")
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self):
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS core_memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    workspace_id TEXT NOT NULL,
                    memory_type TEXT NOT NULL,
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    importance REAL DEFAULT 0.5,
                    content_hash TEXT NOT NULL,
                    embedding_json TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_accessed_at TEXT,
                    UNIQUE(workspace_id, content_hash)
                );

                CREATE INDEX IF NOT EXISTS idx_mem_ws_type
                ON core_memories(workspace_id, memory_type);

                CREATE TABLE IF NOT EXISTS core_decisions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    workspace_id TEXT NOT NULL,
                    decision_title TEXT NOT NULL,
                    context TEXT,
                    chosen_option TEXT NOT NULL,
                    rationale TEXT,
                    outcome TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS core_task_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    workspace_id TEXT NOT NULL,
                    task_name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    summary TEXT,
                    error_detail TEXT,
                    recovery_step TEXT,
                    duration_sec REAL DEFAULT 0.0,
                    created_at TEXT NOT NULL
                );
                """
            )

    def _embed_text(self, text: str) -> Optional[List[float]]:
        """Generates a vector using local nomic-embed-text only when ResourceManager permits."""
        ok, _ = self.rm.can_run_local_llm()
        if not ok:
            return None
        try:
            resp = requests.post(
                f"{self.ollama_url}/api/embeddings",
                json={
                    "model": EMBEDDING_LOCAL_MODEL,
                    "prompt": text[:2000],
                    "keep_alive": 0,  # Unload immediately so it never stays co-resident with qwen3:4b
                },
                timeout=25,
                proxies={"http": None, "https": None},
            )
            if resp.status_code == 200:
                vec = resp.json().get("embedding")
                if isinstance(vec, list) and vec:
                    return [float(x) for x in vec]
        except Exception as e:
            logger.debug(f"[MemoryBrain] Embedding skipped: {e}")
        return None

    def store_memory(
        self,
        workspace_id: str,
        memory_type: str,
        title: str,
        content: str,
        importance: float = 0.6,
        embed_now: bool = True,
    ) -> int:
        """Stores a deduplicated memory item scoped strictly to workspace_id."""
        now = datetime.now(timezone.utc).isoformat()
        c_hash = hashlib.sha256(f"{memory_type}:{title.strip()}:{content.strip()}".encode("utf-8")).hexdigest()
        emb = self._embed_text(f"{title}\n{content}") if embed_now else None
        emb_json = json.dumps(emb) if emb else None

        with self._connect() as conn:
            existing = conn.execute(
                "SELECT id, embedding_json FROM core_memories WHERE workspace_id=? AND content_hash=?",
                (workspace_id, c_hash),
            ).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE core_memories
                    SET importance = MAX(importance, ?),
                        embedding_json = COALESCE(embedding_json, ?),
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (float(importance), emb_json, now, existing["id"]),
                )
                return int(existing["id"])

            cur = conn.execute(
                """
                INSERT INTO core_memories
                (workspace_id, memory_type, title, content, importance, content_hash, embedding_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (workspace_id, memory_type, title.strip(), content.strip(), float(importance), c_hash, emb_json, now, now),
            )
            return int(cur.lastrowid)

    def retrieve_memories(
        self,
        workspace_id: str,
        query: str,
        limit: int = 5,
        memory_type: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Retrieves relevant memories for a workspace using semantic similarity when available, else lexical."""
        sql = "SELECT * FROM core_memories WHERE workspace_id = ?"
        params: List[Any] = [workspace_id]
        if memory_type:
            sql += " AND memory_type = ?"
            params.append(memory_type)

        with self._connect() as conn:
            rows = [dict(r) for r in conn.execute(sql, tuple(params)).fetchall()]

        if not rows:
            return {"mode": "empty", "items": []}

        q_vec = self._embed_text(query)
        mode = "semantic" if q_vec else "lexical"

        scored = []
        for r in rows:
            text_blob = f"{r['title']} {r['content']}"
            sim = 0.0
            if q_vec and r.get("embedding_json"):
                try:
                    d_vec = json.loads(r["embedding_json"])
                    sim = _cosine_similarity(q_vec, d_vec)
                except Exception:
                    sim = _lexical_similarity(query, text_blob)
            else:
                sim = _lexical_similarity(query, text_blob)

            final_score = round((sim * 0.75) + (float(r.get("importance", 0.5)) * 0.25), 4)
            scored.append({
                "id": r["id"],
                "workspace_id": r["workspace_id"],
                "memory_type": r["memory_type"],
                "title": r["title"],
                "content": r["content"],
                "importance": r["importance"],
                "score": final_score,
                "created_at": r["created_at"],
            })

        scored.sort(key=lambda x: x["score"], reverse=True)
        top = scored[:limit]

        if top:
            now = datetime.now(timezone.utc).isoformat()
            with self._connect() as conn:
                conn.executemany(
                    "UPDATE core_memories SET last_accessed_at = ? WHERE id = ?",
                    [(now, item["id"]) for item in top],
                )

        return {"mode": mode, "items": top}

    def record_decision(
        self,
        workspace_id: str,
        decision_title: str,
        chosen_option: str,
        context: str = "",
        rationale: str = "",
        outcome: str = "",
    ) -> int:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO core_decisions
                (workspace_id, decision_title, context, chosen_option, rationale, outcome, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (workspace_id, decision_title, context, chosen_option, rationale, outcome, now),
            )
            return int(cur.lastrowid)

    def record_task(
        self,
        workspace_id: str,
        task_name: str,
        status: str,
        summary: str = "",
        error_detail: str = "",
        recovery_step: str = "",
        duration_sec: float = 0.0,
    ) -> int:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO core_task_history
                (workspace_id, task_name, status, summary, error_detail, recovery_step, duration_sec, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (workspace_id, task_name, status, summary, error_detail, recovery_step, float(duration_sec), now),
            )
            return int(cur.lastrowid)

    def maintain(self, workspace_id: str, max_entries: int = 500) -> int:
        """Prunes lowest-importance oldest memories above max_entries for a workspace."""
        with self._connect() as conn:
            total = conn.execute(
                "SELECT COUNT(*) FROM core_memories WHERE workspace_id = ?",
                (workspace_id,),
            ).fetchone()[0]
            if total <= max_entries:
                return 0
            to_delete = total - max_entries
            conn.execute(
                """
                DELETE FROM core_memories WHERE id IN (
                    SELECT id FROM core_memories
                    WHERE workspace_id = ?
                    ORDER BY importance ASC, COALESCE(last_accessed_at, created_at) ASC
                    LIMIT ?
                )
                """,
                (workspace_id, to_delete),
            )
            return to_delete

    def get_workspace_summary(self, workspace_id: str = "youtube_sidehustle") -> Dict[str, Any]:
        with self._connect() as conn:
            mem_cnt = conn.execute("SELECT COUNT(*) FROM core_memories WHERE workspace_id = ?", (workspace_id,)).fetchone()[0]
            dec_cnt = conn.execute("SELECT COUNT(*) FROM core_decisions WHERE workspace_id = ?", (workspace_id,)).fetchone()[0]
            task_cnt = conn.execute("SELECT COUNT(*) FROM core_task_history WHERE workspace_id = ?", (workspace_id,)).fetchone()[0]
            recent_tasks = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM core_task_history WHERE workspace_id = ? ORDER BY id DESC LIMIT 5",
                    (workspace_id,),
                ).fetchall()
            ]
            recent_decisions = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM core_decisions WHERE workspace_id = ? ORDER BY id DESC LIMIT 5",
                    (workspace_id,),
                ).fetchall()
            ]
        return {
            "workspace_id": workspace_id,
            "memories_count": mem_cnt,
            "decisions_count": dec_cnt,
            "tasks_count": task_cnt,
            "recent_tasks": recent_tasks,
            "recent_decisions": recent_decisions,
        }
