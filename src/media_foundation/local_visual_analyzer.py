"""Local-First 4-Stage Hierarchical Visual Video Analyzer (Phases 2-4).

Strictly local — ZERO cloud vision API calls (never uses Gemini Vision).
- Stage 1: Lightweight full-video scan (ffprobe metadata, FFmpeg scene transitions, blackdetect).
- Stage 2: Adaptive keyframe extraction + 64-bit dHash perceptual duplicate filtering (PIL/NumPy).
- Stage 3: Local Ollama VLM inference ONLY if a compatible vision model is installed & resources allow;
           otherwise cleanly defers (`deferred_no_local_vlm`).
- Stage 4: Contextual sequence inspection (before / during / after) for top candidates.
"""

import base64
import hashlib
import json
import re
import sqlite3
import subprocess
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import requests
from PIL import Image

from src.core.model_router import OLLAMA_BASE_URL
from src.core.resource_manager import ResourceManager
from src.discovery.source_store import SHARED_DISCOVERY_DB_PATH
from src.utils.config import TEMP_DIR

VISUAL_PIPELINE_VERSION = "lv_v1.0"
KNOWN_VLM_HINTS = ("smolvlm", "llava", "moondream", "minicpm-v", "qwen2.5vl", "qwen2-vl", "bakllava", "gemma3")


class LocalVisualAnalyzer:
    """Hierarchical local-first visual analyzer backed by SQLite caching."""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        ollama_url: str = OLLAMA_BASE_URL,
        resource_manager: Optional[ResourceManager] = None,
    ):
        self.db_path = Path(db_path or SHARED_DISCOVERY_DB_PATH)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.ollama_url = ollama_url.rstrip("/")
        self.rm = resource_manager or ResourceManager()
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
                CREATE TABLE IF NOT EXISTS local_visual_scans (
                    source_id TEXT PRIMARY KEY,
                    processing_version TEXT NOT NULL,
                    duration_sec REAL DEFAULT 0.0,
                    width INTEGER DEFAULT 0,
                    height INTEGER DEFAULT 0,
                    fps REAL DEFAULT 0.0,
                    aspect_ratio TEXT DEFAULT '',
                    scenes_json TEXT DEFAULT '[]',
                    black_frames_json TEXT DEFAULT '[]',
                    frames_extracted INTEGER DEFAULT 0,
                    frames_filtered_duplicates INTEGER DEFAULT 0,
                    frames_analyzed_locally INTEGER DEFAULT 0,
                    vlm_model TEXT DEFAULT '',
                    vlm_status TEXT DEFAULT 'deferred_no_local_vlm',
                    analysis_duration_sec REAL DEFAULT 0.0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS visual_keyframes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_id TEXT NOT NULL,
                    timestamp_sec REAL NOT NULL,
                    reason TEXT NOT NULL,
                    dhash TEXT NOT NULL,
                    brightness REAL DEFAULT 0.0,
                    local_description TEXT DEFAULT '',
                    model_version TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_vkf_src ON visual_keyframes(source_id, timestamp_sec);
                """
            )

    @staticmethod
    def compute_dhash(image_path: Path, hash_size: int = 8) -> str:
        """Computes a 64-bit perceptual difference hash via PIL + NumPy."""
        with Image.open(image_path) as im:
            gray = im.convert("L").resize((hash_size + 1, hash_size), Image.Resampling.LANCZOS)
            arr = np.asarray(gray, dtype=np.int16)
            diff = arr[:, 1:] > arr[:, :-1]
        bits = diff.flatten().astype(np.uint8)
        return "".join(f"{int(''.join(map(str, bits[i:i+4])), 2):x}" for i in range(0, len(bits), 4))

    @staticmethod
    def hamming_distance(hex_a: str, hex_b: str) -> int:
        if len(hex_a) != len(hex_b):
            return 64
        return bin(int(hex_a, 16) ^ int(hex_b, 16)).count("1")

    def detect_local_vlm(self) -> Optional[str]:
        """Checks local Ollama runtime for an installed vision-language model (never calls cloud)."""
        try:
            r = requests.get(f"{self.ollama_url}/api/tags", timeout=2)
            if r.status_code != 200:
                return None
            models = [m.get("name", "") for m in r.json().get("models", [])]
            # Prefer moondream first (verified fast & stable on RTX 3050 6GB; qwen2.5vl:3b hits token repeat errors)
            for m in models:
                if "moondream" in m.lower():
                    return m
            for m in models:
                ml = m.lower()
                if any(h in ml for h in KNOWN_VLM_HINTS):
                    return m
        except Exception:
            pass
        return None

    @staticmethod
    def _sanitize_vlm_text(text: str) -> str:
        """Drops broken Ollama token-repeat loops, non-ASCII garbage runs, and leaked bbox arrays."""
        s = (text or "").strip().replace("\n", " ")
        if not s:
            return ""
        # Drop coordinate leaks or obvious repeated punctuation/token loops
        if re.search(r"\[[0-9.,\s]{6,}\]", s) or re.search(r"(.{3,12})\1{3,}", s):
            return ""
        # Drop outputs dominated by non-Latin/garbage characters
        ascii_chars = sum(1 for ch in s if ord(ch) < 128)
        if len(s) >= 8 and (ascii_chars / len(s)) < 0.70:
            return ""
        return s[:220]

    def _describe_frame_local(self, image_path: Path, model_name: str, prompt: str = "Describe what is visible in this video frame in one short sentence.") -> Optional[str]:
        ok, _ = self.rm.can_run_local_llm()
        if not ok:
            return None
        try:
            b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
            resp = requests.post(
                f"{self.ollama_url}/api/generate",
                json={"model": model_name, "prompt": prompt, "images": [b64], "stream": False, "keep_alive": 0},
                timeout=30,
            )
            if resp.status_code == 200:
                cleaned = self._sanitize_vlm_text(resp.json().get("response") or "")
                return cleaned or None
        except Exception:
            pass
        return None

    @staticmethod
    def _score_bottom_caption_band(image_path: Path) -> Dict[str, float]:
        """Deterministic CPU detector for bold overlaid subtitles in the bottom band (55%-88% height).
        Measures high-contrast horizontal stroke edges + bright-pixel peaks without relying on a flaky VLM.
        """
        with Image.open(image_path) as im:
            gray = np.asarray(im.convert("L"), dtype=np.float32)
        h, w = gray.shape
        if h < 64 or w < 64:
            return {"edge_density": 0.0, "bright_ratio": 0.0, "score": 0.0}
        band = gray[int(h * 0.55):int(h * 0.88), int(w * 0.08):int(w * 0.92)]
        dx = np.abs(np.diff(band, axis=1))
        dy = np.abs(np.diff(band, axis=0))
        strong_edges = float(np.mean(dx > 55.0)) * 0.6 + float(np.mean(dy > 55.0)) * 0.4
        bright_ratio = float(np.mean(band > 215.0))
        # High stroke density + localized bright text pixels (not an all-white blown-out frame)
        valid_bright = bright_ratio if (0.008 <= bright_ratio <= 0.35) else 0.0
        score = round(strong_edges * 100.0 + valid_bright * 40.0, 2)
        return {"edge_density": round(strong_edges, 4), "bright_ratio": round(bright_ratio, 4), "score": score}

    def detect_burned_in_captions(
        self,
        media_path: str,
        duration_sec: float = 0.0,
        model_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Detects burned-in subtitles deterministically using CPU PIL/NumPy edge contrast across 3 frames."""
        dur = float(duration_sec or 0.0)
        if dur <= 0:
            sample_times = [2.0, 8.0, 14.0]
        else:
            sample_times = sorted({round(max(0.5, dur * f), 1) for f in (0.20, 0.50, 0.80)})

        hits = 0
        checked = 0
        scores: List[float] = []
        for idx, t_sec in enumerate(sample_times):
            fp = TEMP_DIR / f"capchk_{int(time.time()*1000)}_{idx}.jpg"
            try:
                subprocess.run(
                    ["ffmpeg", "-y", "-ss", str(t_sec), "-i", str(Path(media_path).resolve()), "-vframes", "1", "-q:v", "5", str(fp)],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15,
                )
                if not fp.exists():
                    continue
                m = self._score_bottom_caption_band(fp)
                checked += 1
                scores.append(m["score"])
                if m["edge_density"] >= 0.065 and 0.008 <= m["bright_ratio"] <= 0.35:
                    hits += 1
            except Exception:
                pass
            finally:
                if fp.exists():
                    fp.unlink(missing_ok=True)

        has_caps = checked > 0 and hits >= 2
        return {
            "has_burned_captions": has_caps,
            "votes_yes": hits,
            "frames_checked": checked,
            "scores": scores,
            "model": "deterministic_edge_cpu",
            "status": "checked",
        }

    @staticmethod
    def stage1_full_scan(media_path: str, scene_threshold: float = 0.30) -> Dict[str, Any]:
        """CPU-first full-timeline scan via ffprobe + FFmpeg scene/blackdetect."""
        p = Path(media_path)
        if not p.exists():
            return {"duration_sec": 0.0, "width": 0, "height": 0, "fps": 0.0, "aspect_ratio": "unknown", "scenes": [], "black_frames": []}

        duration, width, height, fps = 0.0, 0, 0, 0.0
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
                    rfps = str(s.get("r_frame_rate") or "0/1")
                    if "/" in rfps:
                        num, den = rfps.split("/", 1)
                        fps = round(float(num) / max(1.0, float(den)), 2)
                    break

        aspect = "9:16" if (height > width > 0) else ("16:9" if (width > height > 0) else "unknown")

        scenes: List[float] = []
        black_frames: List[Dict[str, float]] = []
        sc = subprocess.run(
            ["ffmpeg", "-i", str(p.resolve()), "-vf", f"select='gt(scene,{scene_threshold})',showinfo,blackdetect=d=0.4:pix_th=0.10", "-f", "null", "-"],
            capture_output=True, text=True, timeout=120,
        )
        stderr = sc.stderr or ""
        for m in re.finditer(r"pts_time:([0-9]+\.?[0-9]*)", stderr):
            scenes.append(round(float(m.group(1)), 2))
        for m in re.finditer(r"black_start:([0-9]+\.?[0-9]*)\s+black_end:([0-9]+\.?[0-9]*)", stderr):
            black_frames.append({"start": round(float(m.group(1)), 2), "end": round(float(m.group(2)), 2)})

        return {
            "duration_sec": round(duration, 2),
            "width": width,
            "height": height,
            "fps": fps,
            "aspect_ratio": aspect,
            "scenes": scenes[:200],
            "black_frames": black_frames[:50],
        }

    def analyze_video(
        self,
        *,
        source_id: str,
        media_path: str,
        audio_event_timestamps: Optional[List[float]] = None,
        scan_interval_sec: float = 6.0,
        max_keyframes: int = 16,
        force_refresh: bool = False,
    ) -> Dict[str, Any]:
        """Runs Stages 1-3 sequentially with SQLite caching and zero cloud vision calls."""
        if not force_refresh:
            with self._connect() as conn:
                cached = conn.execute("SELECT * FROM local_visual_scans WHERE source_id = ?", (source_id,)).fetchone()
                if cached:
                    kfs = conn.execute("SELECT * FROM visual_keyframes WHERE source_id = ? ORDER BY timestamp_sec ASC", (source_id,)).fetchall()
                    out = dict(cached)
                    out["scenes"] = json.loads(out.pop("scenes_json", "[]") or "[]")
                    out["black_frames"] = json.loads(out.pop("black_frames_json", "[]") or "[]")
                    out["keyframes"] = [dict(k) for k in kfs]
                    out["cached"] = True
                    return out

        t0 = time.time()
        scan = self.stage1_full_scan(media_path)
        dur = scan["duration_sec"]
        if dur <= 0:
            return {"source_id": source_id, "error": "Invalid or unreadable video duration.", "cloud_vision_used": False}

        # Stage 2: Adaptive keyframe timestamp plan (broad scan + scene boundaries + audio events)
        targets: Dict[float, str] = {}
        ts = 0.5
        while ts < dur:
            targets[round(ts, 1)] = "broad_scan"
            ts += max(3.0, float(scan_interval_sec))
        for s_ts in scan["scenes"][:10]:
            targets[round(min(dur - 0.1, s_ts + 0.2), 1)] = "scene_boundary"
        for a_ts in (audio_event_timestamps or [])[:8]:
            if 0 <= a_ts < dur:
                targets[round(a_ts, 1)] = "audio_event"

        sorted_targets = sorted(targets.items(), key=lambda x: x[0])[: max_keyframes * 2]

        # Local VLM check (never falls back to cloud)
        vlm_model = self.detect_local_vlm()
        vlm_status = "ready" if vlm_model else "deferred_no_local_vlm"

        kept_keyframes: List[Dict[str, Any]] = []
        seen_hashes: List[str] = []
        dup_filtered = 0
        analyzed_locally = 0
        now = datetime.now(timezone.utc).isoformat()

        for t_sec, reason in sorted_targets:
            if len(kept_keyframes) >= max_keyframes:
                break
            fp = TEMP_DIR / f"lv_{source_id}_{int(t_sec*10)}.jpg"
            try:
                subprocess.run(
                    ["ffmpeg", "-y", "-ss", str(t_sec), "-i", str(Path(media_path).resolve()), "-vframes", "1", "-q:v", "5", str(fp)],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15,
                )
                if not fp.exists():
                    continue
                dh = self.compute_dhash(fp)
                if any(self.hamming_distance(dh, prev) <= 6 for prev in seen_hashes):
                    dup_filtered += 1
                    continue
                seen_hashes.append(dh)

                with Image.open(fp) as im:
                    brightness = round(float(np.mean(np.asarray(im.convert("L"), dtype=np.float32))), 1)

                desc = ""
                if vlm_model and analyzed_locally < 6:
                    d_txt = self._describe_frame_local(fp, vlm_model)
                    if d_txt:
                        desc = d_txt
                        analyzed_locally += 1

                kept_keyframes.append({
                    "timestamp_sec": t_sec,
                    "reason": reason,
                    "dhash": dh,
                    "brightness": brightness,
                    "local_description": desc,
                    "model_version": vlm_model or "dhash_cpu_only",
                })
            finally:
                if fp.exists():
                    fp.unlink(missing_ok=True)

        elapsed = round(time.time() - t0, 2)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO local_visual_scans (
                    source_id, processing_version, duration_sec, width, height, fps, aspect_ratio,
                    scenes_json, black_frames_json, frames_extracted, frames_filtered_duplicates,
                    frames_analyzed_locally, vlm_model, vlm_status, analysis_duration_sec, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    source_id, VISUAL_PIPELINE_VERSION, scan["duration_sec"], scan["width"], scan["height"],
                    scan["fps"], scan["aspect_ratio"], json.dumps(scan["scenes"]), json.dumps(scan["black_frames"]),
                    len(kept_keyframes) + dup_filtered, dup_filtered, analyzed_locally,
                    vlm_model or "", vlm_status, elapsed, now,
                ),
            )
            conn.execute("DELETE FROM visual_keyframes WHERE source_id = ?", (source_id,))
            for kf in kept_keyframes:
                conn.execute(
                    """
                    INSERT INTO visual_keyframes (source_id, timestamp_sec, reason, dhash, brightness, local_description, model_version, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (source_id, kf["timestamp_sec"], kf["reason"], kf["dhash"], kf["brightness"], kf["local_description"], kf["model_version"], now),
                )

        return {
            "source_id": source_id,
            "cached": False,
            "cloud_vision_used": False,
            "duration_sec": scan["duration_sec"],
            "width": scan["width"],
            "height": scan["height"],
            "fps": scan["fps"],
            "aspect_ratio": scan["aspect_ratio"],
            "scenes": scan["scenes"],
            "black_frames": scan["black_frames"],
            "frames_extracted": len(kept_keyframes) + dup_filtered,
            "frames_filtered_duplicates": dup_filtered,
            "frames_analyzed_locally": analyzed_locally,
            "vlm_model": vlm_model or "",
            "vlm_status": vlm_status,
            "analysis_duration_sec": elapsed,
            "keyframes": kept_keyframes,
        }

    def inspect_sequence_context(self, media_path: str, start_sec: float, end_sec: float) -> Dict[str, Any]:
        """Stage 4: Checks before / during / after brightness & visual hash continuity."""
        pts = {
            "before": max(0.0, start_sec - 1.5),
            "during": (start_sec + end_sec) / 2.0,
            "after": end_sec + 1.5,
        }
        hashes: Dict[str, str] = {}
        for label, t in pts.items():
            fp = TEMP_DIR / f"seq_{label}_{int(t*10)}.jpg"
            try:
                subprocess.run(
                    ["ffmpeg", "-y", "-ss", str(t), "-i", str(Path(media_path).resolve()), "-vframes", "1", "-q:v", "6", str(fp)],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=10,
                )
                if fp.exists():
                    hashes[label] = self.compute_dhash(fp)
            finally:
                if fp.exists():
                    fp.unlink(missing_ok=True)
        visual_shift = self.hamming_distance(hashes.get("before", ""), hashes.get("during", "")) if ("before" in hashes and "during" in hashes) else 0
        return {
            "checked_points": pts,
            "hashes": hashes,
            "visual_shift_before_to_during": visual_shift,
            "continuity_preserved": len(hashes) >= 2,
        }

    def verify_video_matches_query(
        self,
        media_path: str,
        *,
        expected_kind: str = "gameplay",
        query_text: str = "",
        num_frames: int = 3,
    ) -> Dict[str, Any]:
        """
        Visually verifies that a downloaded/found video actually matches what was searched for,
        combining deterministic CPU checks (resolution, brightness, frame-to-frame motion)
        with local Ollama VLM inspection (zero cloud vision calls).
        """
        p = Path(media_path)
        if not p.exists() or p.stat().st_size < 10_000:
            return {
                "verified": False,
                "confidence": 0.0,
                "expected_kind": expected_kind,
                "query_text": query_text,
                "motion_score": 0.0,
                "avg_brightness": 0.0,
                "vlm_model": "",
                "vlm_status": "file_missing",
                "vlm_votes_yes": 0,
                "frames_checked": 0,
                "descriptions": [],
                "reason": "Video file missing or too small.",
            }

        # Lightweight ffprobe for duration
        dur = 0.0
        try:
            pr = subprocess.run(
                ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(p.resolve())],
                capture_output=True, text=True, timeout=10,
            )
            if pr.returncode == 0 and pr.stdout.strip():
                dur = float(pr.stdout.strip())
        except Exception:
            pass
        if dur <= 1.0:
            return {
                "verified": False,
                "confidence": 0.0,
                "expected_kind": expected_kind,
                "query_text": query_text,
                "motion_score": 0.0,
                "avg_brightness": 0.0,
                "vlm_model": "",
                "vlm_status": "invalid_duration",
                "vlm_votes_yes": 0,
                "frames_checked": 0,
                "descriptions": [],
                "reason": f"Invalid video duration ({dur:.2f}s).",
            }

        fracs = [0.20, 0.50, 0.80] if num_frames >= 3 else [0.30, 0.70]
        sample_times = [round(max(0.5, min(dur - 0.5, dur * f)), 1) for f in fracs[:max(1, num_frames)]]
        vlm_model = self.detect_local_vlm()

        if expected_kind.lower() == "gameplay":
            vlm_prompt = (
                "Look at this video frame. Is this showing video game gameplay "
                "(like Minecraft, parkour, racing, GTA, Subway Surfers, FPS, or 3D/2D game graphics)? "
                "Answer starting with YES or NO, then write one short sentence describing what is visible."
            )
            positive_hints = ("game", "gameplay", "minecraft", "block", "parkour", "racing", "car", "road", "character", "screen", "player", "fps", "3d", "world", "platform", "city", "sky", "run", "jump")
            negative_hints = ("webcam only", "podcast studio", "talking head", "text slide", "whiteboard", "black screen", "logo only")
        else:
            q_label = (query_text or expected_kind).strip()[:80]
            vlm_prompt = (
                f"Look at this video frame. Does it visually match '{q_label}'? "
                "Answer starting with YES or NO, then write one short sentence describing what is visible."
            )
            positive_hints = tuple(w.lower() for w in re.findall(r"[a-zA-Z]{4,}", q_label)[:8])
            negative_hints = ("black screen", "blank screen", "error message")

        prev_arr: Optional[np.ndarray] = None
        motion_deltas: List[float] = []
        brightness_vals: List[float] = []
        descriptions: List[str] = []
        vlm_votes_yes = 0
        vlm_votes_no = 0
        frames_checked = 0

        for idx, t_sec in enumerate(sample_times):
            fp = TEMP_DIR / f"vfy_{int(time.time()*1000)}_{idx}.jpg"
            try:
                subprocess.run(
                    ["ffmpeg", "-y", "-ss", str(t_sec), "-i", str(p.resolve()), "-vframes", "1", "-q:v", "5", str(fp)],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15,
                )
                if not fp.exists():
                    continue
                frames_checked += 1
                with Image.open(fp) as im:
                    gray_small = im.convert("L").resize((64, 36), Image.Resampling.BILINEAR)
                    arr = np.asarray(gray_small, dtype=np.float32)
                    brightness_vals.append(float(np.mean(arr)))
                    if prev_arr is not None:
                        motion_deltas.append(float(np.mean(np.abs(arr - prev_arr))))
                    prev_arr = arr

                if vlm_model:
                    try:
                        img_b64 = base64.b64encode(fp.read_bytes()).decode("ascii")
                        resp = requests.post(
                            f"{self.ollama_url}/api/generate",
                            json={
                                "model": vlm_model,
                                "prompt": vlm_prompt,
                                "images": [img_b64],
                                "stream": False,
                                "options": {"num_predict": 48, "temperature": 0.1},
                            },
                            timeout=45,
                        )
                        if resp.status_code == 200:
                            raw_txt = str(resp.json().get("response") or "")
                            cleaned = self._sanitize_vlm_text(raw_txt)
                            if cleaned:
                                descriptions.append(cleaned[:140])
                                low = cleaned.lower()
                                if low.startswith("yes") or any(h in low for h in positive_hints):
                                    if not any(neg in low for neg in negative_hints):
                                        vlm_votes_yes += 1
                                    else:
                                        vlm_votes_no += 1
                                elif low.startswith("no") or any(neg in low for neg in negative_hints):
                                    vlm_votes_no += 1
                    except Exception:
                        pass
            except Exception:
                pass
            finally:
                if fp.exists():
                    fp.unlink(missing_ok=True)

        avg_brightness = round(sum(brightness_vals) / max(1, len(brightness_vals)), 1) if brightness_vals else 0.0
        motion_score = round(sum(motion_deltas) / max(1, len(motion_deltas)), 2) if motion_deltas else 0.0

        # Deterministic rejection for black/dead/static clips
        if frames_checked == 0:
            return {
                "verified": False,
                "confidence": 0.0,
                "expected_kind": expected_kind,
                "query_text": query_text,
                "motion_score": motion_score,
                "avg_brightness": avg_brightness,
                "vlm_model": vlm_model or "",
                "vlm_status": "frame_extract_failed",
                "vlm_votes_yes": 0,
                "frames_checked": 0,
                "descriptions": [],
                "reason": "Could not extract verification frames.",
            }
        if avg_brightness < 12.0:
            return {
                "verified": False,
                "confidence": 0.05,
                "expected_kind": expected_kind,
                "query_text": query_text,
                "motion_score": motion_score,
                "avg_brightness": avg_brightness,
                "vlm_model": vlm_model or "",
                "vlm_status": "rejected_dark_screen",
                "vlm_votes_yes": vlm_votes_yes,
                "frames_checked": frames_checked,
                "descriptions": descriptions,
                "reason": f"Rejected: frame too dark (brightness={avg_brightness}).",
            }
        if expected_kind.lower() == "gameplay" and len(motion_deltas) >= 1 and motion_score < 2.5:
            return {
                "verified": False,
                "confidence": 0.15,
                "expected_kind": expected_kind,
                "query_text": query_text,
                "motion_score": motion_score,
                "avg_brightness": avg_brightness,
                "vlm_model": vlm_model or "",
                "vlm_status": "rejected_static_frames",
                "vlm_votes_yes": vlm_votes_yes,
                "frames_checked": frames_checked,
                "descriptions": descriptions,
                "reason": f"Rejected: video appears static (motion_score={motion_score}).",
            }

        # Decide verdict combining VLM (when available & >=2 clean votes) + motion sanity
        total_vlm_votes = vlm_votes_yes + vlm_votes_no
        if vlm_model and total_vlm_votes >= 2:
            ratio = vlm_votes_yes / total_vlm_votes
            verified = vlm_votes_yes >= 1 and ratio >= 0.5
            confidence = round(min(0.95, 0.45 + 0.35 * ratio + (0.15 if motion_score >= 8.0 else 0.05)), 2)
            vlm_status = "vlm_verified" if verified else "vlm_rejected"
            reason = (
                f"Local VLM ({vlm_model}) {vlm_votes_yes}/{total_vlm_votes} YES "
                f"• motion={motion_score} • brightness={avg_brightness}"
            )
        elif expected_kind.lower() == "gameplay" and motion_score >= 12.0 and avg_brightness >= 30.0:
            # High-motion bright video confirmed on CPU when flaky local VLM returned <2 usable votes
            verified = True
            confidence = 0.68 if vlm_votes_yes >= 1 else 0.62
            vlm_status = "vlm_weak_cpu_motion_verified"
            reason = (
                f"High-motion verified (motion={motion_score}, brightness={avg_brightness}, "
                f"vlm={vlm_model or 'none'} {vlm_votes_yes}/{total_vlm_votes} YES)"
            )
        else:
            # Fallback when Ollama VLM returned empty/garbage loop: accept only if motion & brightness look healthy
            verified = motion_score >= 6.0 and avg_brightness >= 20.0
            confidence = 0.58 if verified else 0.25
            vlm_status = "cpu_motion_fallback"
            reason = f"CPU motion check (motion={motion_score}, brightness={avg_brightness}, vlm={vlm_model or 'none'})"

        return {
            "verified": verified,
            "confidence": confidence,
            "expected_kind": expected_kind,
            "query_text": query_text,
            "motion_score": motion_score,
            "avg_brightness": avg_brightness,
            "vlm_model": vlm_model or "",
            "vlm_status": vlm_status,
            "vlm_votes_yes": vlm_votes_yes,
            "frames_checked": frames_checked,
            "descriptions": descriptions,
            "reason": reason,
        }

    def get_summary(self) -> Dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS scans_completed,
                    COALESCE(SUM(frames_extracted), 0) AS total_frames_extracted,
                    COALESCE(SUM(frames_filtered_duplicates), 0) AS total_duplicates_filtered,
                    COALESCE(SUM(frames_analyzed_locally), 0) AS total_frames_vlm_analyzed,
                    COALESCE(AVG(analysis_duration_sec), 0.0) AS avg_duration_sec
                FROM local_visual_scans
                """
            ).fetchone()
        return {
            "scans_completed": int(row["scans_completed"]) if row else 0,
            "total_frames_extracted": int(row["total_frames_extracted"]) if row else 0,
            "total_duplicates_filtered": int(row["total_duplicates_filtered"]) if row else 0,
            "total_frames_vlm_analyzed": int(row["total_frames_vlm_analyzed"]) if row else 0,
            "avg_duration_sec": round(float(row["avg_duration_sec"] or 0.0), 2) if row else 0.0,
            "local_vlm_detected": self.detect_local_vlm(),
            "cloud_vision_used": False,
        }
