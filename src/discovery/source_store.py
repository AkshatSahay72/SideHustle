"""Persistent SQLite Store for Shared Clip Discovery & Content Rights (Phases 2, 9, 10).

Stores authorized sources (with permission basis, allowed platforms, editing
restrictions, and expiration), full-source transcripts & segments, overlapping RAG
chunks + embeddings, audio feature timelines, selective visual analyses, ranked
candidate moments, and per-workspace selection decisions.
"""

import hashlib
import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.utils.config import LOGS_DIR

SHARED_DISCOVERY_DB_PATH = LOGS_DIR / "shared_clip_engine.db"
CURRENT_PROCESSING_VERSION = "v1.0"


class SharedDiscoveryDB:
    """SQLite persistence layer for the shared intelligent clip discovery engine."""

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = Path(db_path or SHARED_DISCOVERY_DB_PATH)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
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
                CREATE TABLE IF NOT EXISTS sources (
                    source_id TEXT PRIMARY KEY,
                    source_owner TEXT NOT NULL,
                    source_url_or_path TEXT NOT NULL,
                    workspace_scope TEXT NOT NULL DEFAULT 'shared',
                    campaign_id TEXT DEFAULT '',
                    permission_basis TEXT NOT NULL,
                    license_terms TEXT DEFAULT '',
                    allowed_platforms_json TEXT DEFAULT '["youtube_shorts"]',
                    editing_restrictions_json TEXT DEFAULT '{}',
                    expiration_at TEXT DEFAULT '',
                    attribution_required TEXT DEFAULT '',
                    disclosures_required_json TEXT DEFAULT '[]',
                    duration_sec REAL DEFAULT 0.0,
                    processing_version TEXT DEFAULT 'v1.0',
                    stage_status TEXT NOT NULL DEFAULT 'REGISTERED',
                    last_chunk_index INTEGER DEFAULT -1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS transcripts (
                    source_id TEXT PRIMARY KEY,
                    full_text TEXT DEFAULT '',
                    primary_language TEXT DEFAULT 'en',
                    language_changes_json TEXT DEFAULT '[]',
                    processing_version TEXT DEFAULT 'v1.0',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS transcript_segments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_id TEXT NOT NULL,
                    chunk_index INTEGER DEFAULT 0,
                    start_sec REAL NOT NULL,
                    end_sec REAL NOT NULL,
                    speaker TEXT DEFAULT '',
                    language TEXT DEFAULT 'en',
                    text TEXT NOT NULL,
                    words_json TEXT DEFAULT '[]',
                    processing_version TEXT DEFAULT 'v1.0'
                );
                CREATE INDEX IF NOT EXISTS idx_tseg_source ON transcript_segments(source_id, start_sec);

                CREATE TABLE IF NOT EXISTS transcript_chunks (
                    chunk_id TEXT PRIMARY KEY,
                    source_id TEXT NOT NULL,
                    start_sec REAL NOT NULL,
                    end_sec REAL NOT NULL,
                    speaker TEXT DEFAULT '',
                    text TEXT NOT NULL,
                    topic TEXT DEFAULT '',
                    context_before TEXT DEFAULT '',
                    context_after TEXT DEFAULT '',
                    embedding_json TEXT DEFAULT '[]',
                    processing_version TEXT DEFAULT 'v1.0'
                );
                CREATE INDEX IF NOT EXISTS idx_tchunk_source ON transcript_chunks(source_id, start_sec);

                CREATE TABLE IF NOT EXISTS audio_features (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_id TEXT NOT NULL,
                    start_sec REAL NOT NULL,
                    end_sec REAL NOT NULL,
                    rms REAL DEFAULT 0.0,
                    short_term_energy REAL DEFAULT 0.0,
                    dynamic_range_db REAL DEFAULT 0.0,
                    pitch_var_hz REAL DEFAULT 0.0,
                    speech_rate_wps REAL DEFAULT 0.0,
                    pause_duration_sec REAL DEFAULT 0.0,
                    voice_activity INTEGER DEFAULT 0,
                    event_tag TEXT DEFAULT 'conversational'
                );
                CREATE INDEX IF NOT EXISTS idx_afeat_source ON audio_features(source_id, start_sec);

                CREATE TABLE IF NOT EXISTS visual_analyses (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_id TEXT NOT NULL,
                    candidate_id TEXT NOT NULL,
                    scene_changes INTEGER DEFAULT 0,
                    on_screen_text TEXT DEFAULT '',
                    visual_summary TEXT DEFAULT '',
                    visual_score REAL DEFAULT 0.0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS candidate_moments (
                    candidate_id TEXT PRIMARY KEY,
                    source_id TEXT NOT NULL,
                    start_sec REAL NOT NULL,
                    end_sec REAL NOT NULL,
                    transcript_context TEXT NOT NULL,
                    speakers_json TEXT DEFAULT '[]',
                    audio_summary_json TEXT DEFAULT '{}',
                    visual_summary_json TEXT DEFAULT '{}',
                    suggested_opening TEXT DEFAULT '',
                    suggested_ending TEXT DEFAULT '',
                    suggested_duration REAL DEFAULT 0.0,
                    category TEXT DEFAULT 'highlight',
                    confidence REAL DEFAULT 0.5,
                    score_total REAL DEFAULT 0.0,
                    scoring_breakdown_json TEXT DEFAULT '{}',
                    processing_version TEXT DEFAULT 'v1.0',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_cand_source ON candidate_moments(source_id, score_total DESC);

                CREATE TABLE IF NOT EXISTS workspace_candidate_decisions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    candidate_id TEXT NOT NULL,
                    workspace_id TEXT NOT NULL,
                    campaign_id TEXT DEFAULT '',
                    decision TEXT NOT NULL,
                    reason TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );
                """
            )

    @staticmethod
    def make_source_id(source_url_or_path: str, campaign_id: str = "") -> str:
        raw = f"{source_url_or_path.strip()}|{campaign_id.strip()}"
        return "src_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:14]

    def register_source(
        self,
        *,
        source_url_or_path: str,
        source_owner: str,
        permission_basis: str,
        workspace_scope: str = "shared",
        campaign_id: str = "",
        license_terms: str = "",
        allowed_platforms: Optional[List[str]] = None,
        editing_restrictions: Optional[Dict[str, Any]] = None,
        expiration_at: str = "",
        attribution_required: str = "",
        disclosures_required: Optional[List[str]] = None,
        duration_sec: float = 0.0,
    ) -> Dict[str, Any]:
        if not permission_basis.strip():
            raise PermissionError("Every source must have a recorded permission_basis before processing.")
        sid = self.make_source_id(source_url_or_path, campaign_id)
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            existing = conn.execute("SELECT * FROM sources WHERE source_id = ?", (sid,)).fetchone()
            if existing:
                return self._row_to_source(existing)
            conn.execute(
                """
                INSERT INTO sources (
                    source_id, source_owner, source_url_or_path, workspace_scope, campaign_id,
                    permission_basis, license_terms, allowed_platforms_json, editing_restrictions_json,
                    expiration_at, attribution_required, disclosures_required_json, duration_sec,
                    processing_version, stage_status, last_chunk_index, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'REGISTERED', -1, ?, ?)
                """,
                (
                    sid,
                    source_owner,
                    source_url_or_path,
                    workspace_scope,
                    campaign_id,
                    permission_basis,
                    license_terms,
                    json.dumps(allowed_platforms or ["youtube_shorts"]),
                    json.dumps(editing_restrictions or {}),
                    expiration_at,
                    attribution_required,
                    json.dumps(disclosures_required or []),
                    float(duration_sec),
                    CURRENT_PROCESSING_VERSION,
                    now,
                    now,
                ),
            )
        return self.get_source(sid) or {"source_id": sid}

    def get_source(self, source_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            r = conn.execute("SELECT * FROM sources WHERE source_id = ?", (source_id,)).fetchone()
            return self._row_to_source(r) if r else None

    @staticmethod
    def _row_to_source(r: sqlite3.Row) -> Dict[str, Any]:
        d = dict(r)
        d["allowed_platforms"] = json.loads(d.pop("allowed_platforms_json", "[]") or "[]")
        d["editing_restrictions"] = json.loads(d.pop("editing_restrictions_json", "{}") or "{}")
        d["disclosures_required"] = json.loads(d.pop("disclosures_required_json", "[]") or "[]")
        return d

    def update_source_stage(self, source_id: str, stage_status: str, last_chunk_index: Optional[int] = None):
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            if last_chunk_index is not None:
                conn.execute(
                    "UPDATE sources SET stage_status=?, last_chunk_index=?, updated_at=? WHERE source_id=?",
                    (stage_status, int(last_chunk_index), now, source_id),
                )
            else:
                conn.execute(
                    "UPDATE sources SET stage_status=?, updated_at=? WHERE source_id=?",
                    (stage_status, now, source_id),
                )

    def save_transcript_chunk_segments(
        self,
        source_id: str,
        chunk_index: int,
        segments: List[Dict[str, Any]],
        language: str = "en",
    ):
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM transcript_segments WHERE source_id = ? AND chunk_index = ?",
                (source_id, int(chunk_index)),
            )
            for seg in segments:
                conn.execute(
                    """
                    INSERT INTO transcript_segments (
                        source_id, chunk_index, start_sec, end_sec, speaker, language, text, words_json, processing_version
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        source_id,
                        int(chunk_index),
                        float(seg.get("start", 0.0)),
                        float(seg.get("end", 0.0)),
                        str(seg.get("speaker") or ""),
                        str(seg.get("language") or language),
                        str(seg.get("text") or "").strip(),
                        json.dumps(seg.get("words") or [], ensure_ascii=False),
                        CURRENT_PROCESSING_VERSION,
                    ),
                )
        self.update_source_stage(source_id, "TRANSCRIBING", last_chunk_index=chunk_index)

    def finalize_transcript(self, source_id: str) -> Dict[str, Any]:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            segs = conn.execute(
                "SELECT * FROM transcript_segments WHERE source_id = ? ORDER BY start_sec ASC",
                (source_id,),
            ).fetchall()
            full_text = " ".join(str(s["text"]).strip() for s in segs if str(s["text"]).strip())
            langs = []
            for s in segs:
                lg = s["language"] or "en"
                if not langs or langs[-1] != lg:
                    langs.append(lg)
            primary_lang = langs[0] if langs else "en"
            conn.execute(
                """
                INSERT OR REPLACE INTO transcripts (
                    source_id, full_text, primary_language, language_changes_json, processing_version, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, COALESCE((SELECT created_at FROM transcripts WHERE source_id=?), ?), ?)
                """,
                (source_id, full_text, primary_lang, json.dumps(langs), CURRENT_PROCESSING_VERSION, source_id, now, now),
            )
        self.update_source_stage(source_id, "TRANSCRIBED")
        return {"source_id": source_id, "segment_count": len(segs), "primary_language": primary_lang, "language_changes": langs}

    def get_transcript_segments(self, source_id: str) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM transcript_segments WHERE source_id = ? ORDER BY start_sec ASC",
                (source_id,),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["words"] = json.loads(d.pop("words_json", "[]") or "[]")
                out.append(d)
            return out

    def save_rag_chunks(self, source_id: str, chunks: List[Dict[str, Any]]):
        with self._connect() as conn:
            conn.execute("DELETE FROM transcript_chunks WHERE source_id = ?", (source_id,))
            for ch in chunks:
                conn.execute(
                    """
                    INSERT INTO transcript_chunks (
                        chunk_id, source_id, start_sec, end_sec, speaker, text, topic,
                        context_before, context_after, embedding_json, processing_version
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ch["chunk_id"],
                        source_id,
                        float(ch["start_sec"]),
                        float(ch["end_sec"]),
                        str(ch.get("speaker") or ""),
                        ch["text"],
                        str(ch.get("topic") or ""),
                        str(ch.get("context_before") or ""),
                        str(ch.get("context_after") or ""),
                        json.dumps(ch.get("embedding") or []),
                        CURRENT_PROCESSING_VERSION,
                    ),
                )
        self.update_source_stage(source_id, "INDEXED")

    def get_rag_chunks(self, source_id: str) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM transcript_chunks WHERE source_id = ? ORDER BY start_sec ASC",
                (source_id,),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["embedding"] = json.loads(d.pop("embedding_json", "[]") or "[]")
                out.append(d)
            return out

    def save_audio_timeline(self, source_id: str, frames: List[Dict[str, Any]]):
        with self._connect() as conn:
            conn.execute("DELETE FROM audio_features WHERE source_id = ?", (source_id,))
            for f in frames:
                conn.execute(
                    """
                    INSERT INTO audio_features (
                        source_id, start_sec, end_sec, rms, short_term_energy, dynamic_range_db,
                        pitch_var_hz, speech_rate_wps, pause_duration_sec, voice_activity, event_tag
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        source_id,
                        float(f["start_sec"]),
                        float(f["end_sec"]),
                        float(f.get("rms", 0.0)),
                        float(f.get("short_term_energy", 0.0)),
                        float(f.get("dynamic_range_db", 0.0)),
                        float(f.get("pitch_var_hz", 0.0)),
                        float(f.get("speech_rate_wps", 0.0)),
                        float(f.get("pause_duration_sec", 0.0)),
                        int(bool(f.get("voice_activity", False))),
                        str(f.get("event_tag") or "conversational"),
                    ),
                )
        self.update_source_stage(source_id, "AUDIO_ANALYZED")

    def get_audio_timeline(self, source_id: str, start_sec: float = 0.0, end_sec: Optional[float] = None) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            if end_sec is None:
                rows = conn.execute(
                    "SELECT * FROM audio_features WHERE source_id = ? AND end_sec >= ? ORDER BY start_sec ASC",
                    (source_id, float(start_sec)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM audio_features WHERE source_id = ? AND end_sec >= ? AND start_sec <= ? ORDER BY start_sec ASC",
                    (source_id, float(start_sec), float(end_sec)),
                ).fetchall()
            return [dict(r) for r in rows]

    def save_candidates(self, source_id: str, candidates: List[Dict[str, Any]]):
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute("DELETE FROM candidate_moments WHERE source_id = ?", (source_id,))
            for c in candidates:
                conn.execute(
                    """
                    INSERT INTO candidate_moments (
                        candidate_id, source_id, start_sec, end_sec, transcript_context, speakers_json,
                        audio_summary_json, visual_summary_json, suggested_opening, suggested_ending,
                        suggested_duration, category, confidence, score_total, scoring_breakdown_json,
                        processing_version, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        c.get("candidate_id") or f"cand_{uuid.uuid4().hex[:10]}",
                        source_id,
                        float(c["start_sec"]),
                        float(c["end_sec"]),
                        c["transcript_context"],
                        json.dumps(c.get("speakers") or []),
                        json.dumps(c.get("audio_summary") or {}),
                        json.dumps(c.get("visual_summary") or {}),
                        str(c.get("suggested_opening") or ""),
                        str(c.get("suggested_ending") or ""),
                        float(c.get("suggested_duration", c["end_sec"] - c["start_sec"])),
                        str(c.get("category") or "highlight"),
                        float(c.get("confidence", 0.7)),
                        float(c.get("score_total", 0.0)),
                        json.dumps(c.get("scoring_breakdown") or {}),
                        CURRENT_PROCESSING_VERSION,
                        now,
                    ),
                )
        self.update_source_stage(source_id, "CANDIDATES_RANKED")

    def list_candidates(self, source_id: Optional[str] = None, limit: int = 30) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            if source_id:
                rows = conn.execute(
                    "SELECT * FROM candidate_moments WHERE source_id = ? ORDER BY score_total DESC LIMIT ?",
                    (source_id, int(limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM candidate_moments ORDER BY score_total DESC, created_at DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["speakers"] = json.loads(d.pop("speakers_json", "[]") or "[]")
                d["audio_summary"] = json.loads(d.pop("audio_summary_json", "{}") or "{}")
                d["visual_summary"] = json.loads(d.pop("visual_summary_json", "{}") or "{}")
                d["scoring_breakdown"] = json.loads(d.pop("scoring_breakdown_json", "{}") or "{}")
                out.append(d)
            return out

    def record_workspace_decision(self, candidate_id: str, workspace_id: str, decision: str, campaign_id: str = "", reason: str = ""):
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO workspace_candidate_decisions (candidate_id, workspace_id, campaign_id, decision, reason, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (candidate_id, workspace_id, campaign_id, decision, reason, now),
            )

    def get_engine_summary(self) -> Dict[str, Any]:
        with self._connect() as conn:
            s_cnt = conn.execute("SELECT COUNT(*) AS c FROM sources").fetchone()["c"]
            t_cnt = conn.execute("SELECT COUNT(*) AS c FROM transcripts").fetchone()["c"]
            ch_cnt = conn.execute("SELECT COUNT(*) AS c FROM transcript_chunks").fetchone()["c"]
            cand_cnt = conn.execute("SELECT COUNT(*) AS c FROM candidate_moments").fetchone()["c"]
            dec_rows = conn.execute(
                "SELECT workspace_id, COUNT(*) AS c FROM workspace_candidate_decisions GROUP BY workspace_id"
            ).fetchall()
            sources = conn.execute(
                "SELECT source_id, source_owner, workspace_scope, stage_status, duration_sec, updated_at FROM sources ORDER BY updated_at DESC LIMIT 10"
            ).fetchall()
        return {
            "sources_total": int(s_cnt),
            "transcripts_completed": int(t_cnt),
            "rag_chunks_indexed": int(ch_cnt),
            "candidates_discovered": int(cand_cnt),
            "decisions_by_workspace": {r["workspace_id"]: int(r["c"]) for r in dec_rows},
            "recent_sources": [dict(r) for r in sources],
        }
