"""Unified Media Understanding Layer (Section 3).

Provides consistent cached Video + Audio + Semantic understanding of authorized
media in `logs/shared_clip_engine.db` (`media_understanding_cache`), avoiding
repeated processing of unchanged media.
"""

import hashlib
import json
import re
import sqlite3
import subprocess
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.discovery.audio_timeline import AudioTimelineAnalyzer
from src.discovery.source_store import SHARED_DISCOVERY_DB_PATH, SharedDiscoveryDB

MEDIA_UNDERSTANDING_VERSION = "mu_v1.0"


class MediaUnderstandingLayer:
    """Caches video shot/scene, audio energy, and semantic narrative structure."""

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = Path(db_path or SHARED_DISCOVERY_DB_PATH)
        self.store = SharedDiscoveryDB(db_path=self.db_path)
        self.audio = AudioTimelineAnalyzer(store=self.store)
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
                CREATE TABLE IF NOT EXISTS media_understanding_cache (
                    cache_key TEXT PRIMARY KEY,
                    source_id TEXT NOT NULL,
                    processing_version TEXT NOT NULL,
                    video_json TEXT NOT NULL,
                    audio_json TEXT NOT NULL,
                    semantic_json TEXT NOT NULL,
                    confidence REAL DEFAULT 0.7,
                    created_at TEXT NOT NULL
                );
                """
            )

    @staticmethod
    def _detect_scene_changes(media_path: str, threshold: float = 0.32) -> Dict[str, Any]:
        p = Path(media_path)
        if not p.exists():
            return {"duration_sec": 0.0, "width": 0, "height": 0, "scene_timestamps": [], "cuts_per_min": 0.0}

        duration, width, height = 0.0, 0, 0
        try:
            pr = subprocess.run(
                ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", str(p.resolve())],
                capture_output=True, text=True, timeout=15,
            )
            if pr.returncode == 0 and pr.stdout.strip():
                info = json.loads(pr.stdout)
                duration = float((info.get("format") or {}).get("duration") or 0.0)
                for s in info.get("streams") or []:
                    if s.get("codec_type") == "video":
                        width = int(s.get("width") or 0)
                        height = int(s.get("height") or 0)
                        break
        except Exception:
            pass

        scene_ts: List[float] = []
        try:
            sc = subprocess.run(
                ["ffmpeg", "-i", str(p.resolve()), "-vf", f"select='gt(scene,{threshold})',showinfo", "-f", "null", "-"],
                capture_output=True, text=True, timeout=60,
            )
            for m in re.finditer(r"pts_time:([0-9]+\.?[0-9]*)", sc.stderr or ""):
                scene_ts.append(round(float(m.group(1)), 2))
        except Exception:
            pass

        cuts_per_min = round((len(scene_ts) / max(0.1, duration / 60.0)), 2) if duration > 0 else 0.0
        composition = "vertical_9_16" if (height > width > 0) else ("landscape_16_9" if (width > height > 0) else "unknown")
        return {
            "duration_sec": round(duration, 2),
            "width": width,
            "height": height,
            "composition": composition,
            "scene_timestamps": scene_ts[:100],
            "cuts_per_min": cuts_per_min,
        }

    @staticmethod
    def _extract_semantic_structure(transcript_segments: List[Dict[str, Any]]) -> Dict[str, Any]:
        if not transcript_segments:
            return {"beginning": "", "development": "", "payoff": "", "narrative_complete": False, "key_ideas": []}
        n = len(transcript_segments)
        b_end = max(1, n // 3)
        d_end = max(b_end + 1, (2 * n) // 3) if n >= 3 else n
        beginning = " ".join(s.get("text", "") for s in transcript_segments[:b_end]).strip()
        development = " ".join(s.get("text", "") for s in transcript_segments[b_end:d_end]).strip()
        payoff = " ".join(s.get("text", "") for s in transcript_segments[d_end:]).strip() or development
        complete = bool(beginning) and bool(payoff) and payoff.endswith((".", "!", "?"))
        # Simple key idea extraction (longest distinct sentences)
        ideas = sorted(
            [s.get("text", "").strip() for s in transcript_segments if len((s.get("text") or "").split()) >= 6],
            key=len,
            reverse=True,
        )[:3]
        return {
            "beginning": beginning[:300],
            "development": development[:400],
            "payoff": payoff[:300],
            "narrative_complete": complete,
            "key_ideas": ideas,
        }

    def understand_media(
        self,
        *,
        source_id: str,
        media_path: Optional[str] = None,
        transcript_segments: Optional[List[Dict[str, Any]]] = None,
        content_hash: str = "",
        force_refresh: bool = False,
    ) -> Dict[str, Any]:
        sig = content_hash or hashlib.sha256(f"{source_id}|{media_path or ''}".encode("utf-8")).hexdigest()[:16]
        cache_key = f"{source_id}:{sig}:{MEDIA_UNDERSTANDING_VERSION}"

        if not force_refresh:
            with self._connect() as conn:
                row = conn.execute("SELECT * FROM media_understanding_cache WHERE cache_key = ?", (cache_key,)).fetchone()
                if row:
                    return {
                        "source_id": source_id,
                        "cached": True,
                        "processing_version": row["processing_version"],
                        "video": json.loads(row["video_json"]),
                        "audio": json.loads(row["audio_json"]),
                        "semantic": json.loads(row["semantic_json"]),
                        "confidence": row["confidence"],
                    }

        video_info = self._detect_scene_changes(media_path) if media_path else {"duration_sec": 0.0, "scene_timestamps": [], "cuts_per_min": 0.0, "composition": "unknown"}
        segs = transcript_segments if transcript_segments is not None else self.store.get_transcript_segments(source_id)
        if media_path and not self.store.get_audio_timeline(source_id):
            self.audio.analyze_media(source_id, media_path)
        audio_frames = self.store.get_audio_timeline(source_id)
        audio_info = {
            "frames": len(audio_frames),
            "voice_activity_ratio": round(sum(1 for f in audio_frames if f.get("voice_activity")) / max(1, len(audio_frames)), 2) if audio_frames else None,
            "silence_ratio": round(sum(1 for f in audio_frames if not f.get("voice_activity")) / max(1, len(audio_frames)), 2) if audio_frames else None,
            "events": list(dict.fromkeys(f["event_tag"] for f in audio_frames if f.get("event_tag") not in (None, "conversational"))),
        }
        semantic_info = self._extract_semantic_structure(segs)
        conf = round(0.4 + (0.25 if video_info.get("duration_sec", 0) > 0 else 0.0) + (0.2 if segs else 0.0) + (0.15 if audio_frames else 0.0), 2)
        now = datetime.now(timezone.utc).isoformat()

        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO media_understanding_cache (
                    cache_key, source_id, processing_version, video_json, audio_json, semantic_json, confidence, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (cache_key, source_id, MEDIA_UNDERSTANDING_VERSION, json.dumps(video_info), json.dumps(audio_info), json.dumps(semantic_info), conf, now),
            )

        return {
            "source_id": source_id,
            "cached": False,
            "processing_version": MEDIA_UNDERSTANDING_VERSION,
            "video": video_info,
            "audio": audio_info,
            "semantic": semantic_info,
            "confidence": conf,
        }
