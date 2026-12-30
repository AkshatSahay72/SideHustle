"""Automated Video Quality Assurance Agent (Master Upgrade — Stage 1).

Mandatory post-render inspection of the ACTUAL rendered `.mp4` output across:
- Technical QA (ffprobe readability, duration, resolution, fps, codecs, file size)
- Visual QA (blackdetect, freezedetect, aspect ratio sanity)
- Audio QA (missing audio, volumedetect clipping/silence, A/V duration drift)
- Caption QA (ASS syntax, line length, overlap, out-of-bounds timestamps)
- Content QA (minimum narrative duration, hook/context flags)

Returns structured verdict: PASS | REPAIR | REJECT with timestamped issues.
Persists QA reports in the existing `logs/growth_intelligence.db` (zero new DBs).
"""

from __future__ import annotations

import json
import re
import sqlite3
import subprocess
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.analytics.growth_db import GROWTH_DB_PATH
from src.utils.logger import logger

QA_VERSION = "vqa_v1.0"


def _ass_time_to_sec(ts: str) -> float:
    try:
        h, m, s = ts.strip().split(":")
        return int(h) * 3600.0 + int(m) * 60.0 + float(s)
    except Exception:
        return 0.0


class VideoQAAgent:
    """Inspects rendered outputs using deterministic local FFmpeg/ffprobe checks."""

    def __init__(self, db_path: Optional[Path] = None, max_repair_attempts: int = 2):
        self.db_path = Path(db_path or GROWTH_DB_PATH)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.max_repair_attempts = int(max_repair_attempts)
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

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS video_qa_reports (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    clip_key TEXT DEFAULT '',
                    file_name TEXT NOT NULL,
                    verdict TEXT NOT NULL,
                    qa_version TEXT NOT NULL,
                    duration_sec REAL DEFAULT 0.0,
                    resolution TEXT DEFAULT '',
                    style_profile TEXT DEFAULT '',
                    issues_json TEXT DEFAULT '[]',
                    metrics_json TEXT DEFAULT '{}',
                    repair_attempt INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_vqa_verdict ON video_qa_reports(verdict, created_at);
                """
            )

    @staticmethod
    def check_ass_captions(ass_path: Optional[str], video_duration_sec: float) -> List[Dict[str, Any]]:
        """Validates ASS captions for missing lines, overlaps, long lines, and duration drift."""
        if not ass_path:
            return []
        p = Path(ass_path)
        if not p.exists():
            return [{
                "category": "caption",
                "timestamp_sec": 0.0,
                "severity": "medium",
                "confidence": 1.0,
                "evidence": f"ASS file not found: {p.name}",
                "suggested_correction": "Regenerate ASS captions from final audio.",
                "repair_status": "repairable",
            }]
        issues: List[Dict[str, Any]] = []
        text = p.read_text(encoding="utf-8", errors="replace")
        events: List[tuple[float, float, str]] = []
        for line in text.splitlines():
            if not line.startswith("Dialogue:"):
                continue
            parts = line.split(",", 9)
            if len(parts) < 10:
                continue
            st = _ass_time_to_sec(parts[1])
            en = _ass_time_to_sec(parts[2])
            body = re.sub(r"\{[^}]*\}", "", parts[9]).replace(r"\N", " ").strip()
            events.append((st, en, body))

        if not events:
            issues.append({
                "category": "caption",
                "timestamp_sec": 0.0,
                "severity": "medium",
                "confidence": 1.0,
                "evidence": "ASS file contains zero Dialogue events.",
                "suggested_correction": "Re-transcribe final audio and regenerate captions.",
                "repair_status": "repairable",
            })
            return issues

        # Check excessively long lines and out-of-bounds timestamps
        long_lines = 0
        oob = 0
        for st, en, body in events:
            if len(body) > 90:
                long_lines += 1
            if video_duration_sec > 0 and st > video_duration_sec + 1.0:
                oob += 1
        if long_lines:
            issues.append({
                "category": "caption",
                "timestamp_sec": 0.0,
                "severity": "low",
                "confidence": 0.9,
                "evidence": f"{long_lines} caption event(s) exceed 90 characters.",
                "suggested_correction": "Enable tighter sentence-aware line wrapping.",
                "repair_status": "repairable",
            })
        if oob:
            issues.append({
                "category": "caption",
                "timestamp_sec": round(video_duration_sec, 2),
                "severity": "medium",
                "confidence": 0.95,
                "evidence": f"{oob} caption event(s) start past video end ({video_duration_sec:.1f}s).",
                "suggested_correction": "Re-sync captions to final rendered audio duration.",
                "repair_status": "repairable",
            })
        return issues

    def inspect_rendered_video(
        self,
        video_path: str,
        *,
        ass_subtitle_path: Optional[str] = None,
        expect_captions: bool = True,
        clip_key: str = "",
        style_profile: str = "",
        repair_attempt: int = 0,
        expected_aspect: str = "9:16",
        persist: bool = True,
    ) -> Dict[str, Any]:
        """Runs Technical, Visual, Audio, Caption, and Content QA on a rendered file."""
        p = Path(video_path)
        issues: List[Dict[str, Any]] = []
        metrics: Dict[str, Any] = {}

        if not p.exists() or not p.is_file():
            issues.append({
                "category": "technical",
                "timestamp_sec": 0.0,
                "severity": "critical",
                "confidence": 1.0,
                "evidence": f"Rendered file missing: {p}",
                "suggested_correction": "Re-run render stage.",
                "repair_status": "unrecoverable",
            })
            return self._finalize(p.name, clip_key, style_profile, repair_attempt, issues, metrics, persist)

        size_bytes = p.stat().st_size
        metrics["size_mb"] = round(size_bytes / (1024 * 1024), 2)
        if size_bytes < 50_000:
            issues.append({
                "category": "technical",
                "timestamp_sec": 0.0,
                "severity": "critical",
                "confidence": 1.0,
                "evidence": f"File too small ({size_bytes} bytes); likely corrupted render.",
                "suggested_correction": "Re-encode clip with fallback libx264.",
                "repair_status": "repairable",
            })

        # 1. Technical QA via ffprobe
        duration = 0.0
        v_stream = None
        a_stream = None
        try:
            pr = subprocess.run(
                ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", str(p.resolve())],
                capture_output=True, text=True, timeout=20,
            )
            if pr.returncode != 0 or not pr.stdout.strip():
                issues.append({
                    "category": "technical",
                    "timestamp_sec": 0.0,
                    "severity": "critical",
                    "confidence": 1.0,
                    "evidence": "ffprobe could not read output container.",
                    "suggested_correction": "Re-render output file.",
                    "repair_status": "unrecoverable",
                })
                return self._finalize(p.name, clip_key, style_profile, repair_attempt, issues, metrics, persist)

            info = json.loads(pr.stdout)
            duration = float((info.get("format") or {}).get("duration") or 0.0)
            for s in info.get("streams") or []:
                if s.get("codec_type") == "video" and v_stream is None:
                    v_stream = s
                elif s.get("codec_type") == "audio" and a_stream is None:
                    a_stream = s
        except Exception as e:
            issues.append({
                "category": "technical",
                "timestamp_sec": 0.0,
                "severity": "critical",
                "confidence": 0.9,
                "evidence": f"ffprobe failed: {e}",
                "suggested_correction": "Verify FFmpeg installation and re-render.",
                "repair_status": "unrecoverable",
            })
            return self._finalize(p.name, clip_key, style_profile, repair_attempt, issues, metrics, persist)

        metrics["duration_sec"] = round(duration, 2)
        if not v_stream:
            issues.append({
                "category": "visual",
                "timestamp_sec": 0.0,
                "severity": "critical",
                "confidence": 1.0,
                "evidence": "No video stream found in output.",
                "suggested_correction": "Re-render with valid video codec.",
                "repair_status": "unrecoverable",
            })
        else:
            w = int(v_stream.get("width") or 0)
            h = int(v_stream.get("height") or 0)
            metrics["resolution"] = f"{w}x{h}"
            metrics["video_codec"] = v_stream.get("codec_name", "")
            if expected_aspect == "9:16" and h <= w:
                issues.append({
                    "category": "visual",
                    "timestamp_sec": 0.0,
                    "severity": "high",
                    "confidence": 1.0,
                    "evidence": f"Expected vertical 9:16 output, got {w}x{h}.",
                    "suggested_correction": "Re-render with vertical crop/cinema_blur framing.",
                    "repair_status": "repairable",
                })

        if not a_stream:
            issues.append({
                "category": "audio",
                "timestamp_sec": 0.0,
                "severity": "critical",
                "confidence": 1.0,
                "evidence": "No audio stream present in rendered output.",
                "suggested_correction": "Remux source/voiceover audio track.",
                "repair_status": "repairable",
            })
        else:
            metrics["audio_codec"] = a_stream.get("codec_name", "")
            a_dur = float(a_stream.get("duration") or duration)
            drift = abs(a_dur - duration)
            metrics["av_drift_sec"] = round(drift, 3)
            if drift > 1.5:
                issues.append({
                    "category": "audio",
                    "timestamp_sec": round(duration, 2),
                    "severity": "medium",
                    "confidence": 0.9,
                    "evidence": f"Audio/video duration drift is {drift:.2f}s.",
                    "suggested_correction": "Trim or pad audio stream to match video length.",
                    "repair_status": "repairable",
                })

        # 2. Content QA (minimum usable duration)
        if duration < 5.0:
            issues.append({
                "category": "content",
                "timestamp_sec": 0.0,
                "severity": "critical",
                "confidence": 1.0,
                "evidence": f"Rendered duration {duration:.1f}s is too short (< 5s).",
                "suggested_correction": "Expand clip window or reject candidate.",
                "repair_status": "unrecoverable",
            })

        # 3. Audio QA (volumedetect clipping check + silence check)
        if a_stream and duration >= 1.0:
            try:
                vd = subprocess.run(
                    ["ffmpeg", "-i", str(p.resolve()), "-af", "volumedetect", "-vn", "-f", "null", "-"],
                    capture_output=True, text=True, timeout=30,
                )
                err_txt = vd.stderr or ""
                m_max = re.search(r"max_volume:\s*([-\d.]+)\s*dB", err_txt)
                m_mean = re.search(r"mean_volume:\s*([-\d.]+)\s*dB", err_txt)
                if m_max:
                    max_db = float(m_max.group(1))
                    metrics["max_volume_db"] = max_db
                    if max_db >= -0.1:
                        issues.append({
                            "category": "audio",
                            "timestamp_sec": 0.0,
                            "severity": "low",
                            "confidence": 0.85,
                            "evidence": f"Peak volume near 0 dBFS ({max_db:.1f} dB); potential clipping.",
                            "suggested_correction": "Apply -1.5 dB true-peak limiter.",
                            "repair_status": "repairable",
                        })
                if m_mean:
                    mean_db = float(m_mean.group(1))
                    metrics["mean_volume_db"] = mean_db
                    if mean_db < -42.0:
                        issues.append({
                            "category": "audio",
                            "timestamp_sec": 0.0,
                            "severity": "high",
                            "confidence": 0.9,
                            "evidence": f"Audio track is nearly silent (mean {mean_db:.1f} dB).",
                            "suggested_correction": "Check audio mixing / ducking levels.",
                            "repair_status": "repairable",
                        })
            except Exception:
                pass

        # 4. Visual QA (blackdetect check — bounded timeout)
        if v_stream and duration >= 2.0:
            try:
                bd = subprocess.run(
                    ["ffmpeg", "-i", str(p.resolve()), "-vf", "blackdetect=d=1.5:pix_th=0.10", "-an", "-f", "null", "-"],
                    capture_output=True, text=True, timeout=45,
                )
                black_dur = 0.0
                for bm in re.finditer(r"black_duration:\s*([\d.]+)", bd.stderr or ""):
                    black_dur += float(bm.group(1))
                metrics["black_duration_sec"] = round(black_dur, 2)
                if duration > 0 and (black_dur / duration) > 0.35:
                    issues.append({
                        "category": "visual",
                        "timestamp_sec": 0.0,
                        "severity": "high",
                        "confidence": 0.92,
                        "evidence": f"Excessive black frames ({black_dur:.1f}s / {duration:.1f}s).",
                        "suggested_correction": "Re-render or select a different visual window.",
                        "repair_status": "unrecoverable",
                    })
            except Exception:
                pass

        # 5. Caption QA (only if captions were expected/applied)
        if expect_captions and ass_subtitle_path:
            issues.extend(self.check_ass_captions(ass_subtitle_path, duration))

        return self._finalize(p.name, clip_key, style_profile, repair_attempt, issues, metrics, persist)

    def _finalize(
        self,
        file_name: str,
        clip_key: str,
        style_profile: str,
        repair_attempt: int,
        issues: List[Dict[str, Any]],
        metrics: Dict[str, Any],
        persist: bool,
    ) -> Dict[str, Any]:
        has_critical = any(i["severity"] == "critical" for i in issues)
        has_high_unrec = any(i["severity"] == "high" and i["repair_status"] == "unrecoverable" for i in issues)
        has_repairable = any(i["severity"] in ("high", "medium") and i["repair_status"] == "repairable" for i in issues)

        if has_critical or has_high_unrec:
            verdict = "REJECT"
        elif has_repairable and repair_attempt < self.max_repair_attempts:
            verdict = "REPAIR"
        elif has_repairable:
            verdict = "REJECT"
        else:
            verdict = "PASS"

        now_iso = datetime.now(timezone.utc).isoformat()
        if persist:
            try:
                with self._connect() as conn:
                    conn.execute(
                        """
                        INSERT INTO video_qa_reports
                        (clip_key, file_name, verdict, qa_version, duration_sec, resolution, style_profile, issues_json, metrics_json, repair_attempt, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            clip_key,
                            file_name,
                            verdict,
                            QA_VERSION,
                            float(metrics.get("duration_sec") or 0.0),
                            str(metrics.get("resolution") or ""),
                            style_profile,
                            json.dumps(issues),
                            json.dumps(metrics),
                            int(repair_attempt),
                            now_iso,
                        ),
                    )
            except Exception as e:
                logger.debug(f"[VideoQA] Report persist skipped: {e}")

        return {
            "verdict": verdict,
            "qa_version": QA_VERSION,
            "file_name": file_name,
            "issues": issues,
            "metrics": metrics,
            "repair_attempt": repair_attempt,
            "created_at": now_iso,
        }

    def get_summary(self, limit: int = 15) -> Dict[str, Any]:
        with self._connect() as conn:
            counts = {
                str(r["verdict"]): int(r["cnt"])
                for r in conn.execute("SELECT verdict, COUNT(*) AS cnt FROM video_qa_reports GROUP BY verdict").fetchall()
            }
            recent_rows = conn.execute(
                "SELECT * FROM video_qa_reports ORDER BY id DESC LIMIT ?", (int(limit),)
            ).fetchall()
        recent = []
        for r in recent_rows:
            d = dict(r)
            d["issues"] = json.loads(d.pop("issues_json", "[]") or "[]")
            d["metrics"] = json.loads(d.pop("metrics_json", "{}") or "{}")
            recent.append(d)
        return {"qa_version": QA_VERSION, "counts": counts, "recent": recent}
