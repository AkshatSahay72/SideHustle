"""Module: Podcast Peak Scanner (Auto-Captions Hook Scorer + Vocal Cadence Fallback)

Zero-cloud, CPU-only peak detector tailored for podcasts, interviews, and discussions
where raw loudness spikes fail because studio mics are normalized.

Tier 1: Fetches YouTube auto-captions (.json3/.vtt) without downloading media and scores
        90s windows for curiosity hooks, question density, laughter/applause, and WPM bursts.
Tier 2: If captions are unavailable, analyzes lightweight audio on CPU for rapid
        turn-taking (VAD pause/burst transitions) and vocal brightness/energy variance.
"""

import json
import re
import subprocess
import uuid
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple
import numpy as np
import yt_dlp

from src.utils.config import TEMP_DIR
from src.utils.logger import logger


HOOK_PATTERNS = re.compile(
    r"\b("
    r"wait|nobody|truth|secret|crazy|actually|mistake|never|shocking|"
    r"problem|reason|lie|fact|listen|stop|insane|literally|honestly|"
    r"wrong|dangerous|scary|impossible|billion|million|brain|money|"
    r"sach|bhai|kyu|kya|galat|asli|khatarnak"
    r")\b",
    re.IGNORECASE,
)
REACTION_PATTERNS = re.compile(r"\[(laughter|applause|cheering)\]", re.IGNORECASE)
PODCAST_KEYWORDS = (
    "podcast", "rogan", "fridman", "huberman", "shamani", "trs",
    "interview", "debate", "discussion", "talk show", "diary of a ceo",
    "ranveer", "episode", "ep.", "ep "
)


def is_podcast_content(query: str = "", title: str = "") -> bool:
    """Returns True if the query or video title indicates podcast/discussion content."""
    combined = f"{query} {title}".lower()
    return any(kw in combined for kw in PODCAST_KEYWORDS)


class PodcastPeakScanner:
    """Detects high-retention podcast moments via caption hooks and vocal cadence."""

    def __init__(self, temp_dir: Path = TEMP_DIR):
        self.temp_dir = Path(temp_dir)
        self.temp_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _parse_json3(file_path: Path) -> List[Tuple[float, float, str]]:
        """Parses YouTube json3 caption file into (start_sec, end_sec, text) tuples."""
        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            data = json.load(f)

        segments: List[Tuple[float, float, str]] = []
        for ev in data.get("events", []):
            segs = ev.get("segs")
            if not segs:
                continue
            text = "".join(s.get("utf8", "") for s in segs).replace("\n", " ").strip()
            if not text:
                continue
            start_sec = ev.get("tStartMs", 0) / 1000.0
            dur_sec = ev.get("dDurationMs", 2000) / 1000.0
            segments.append((start_sec, start_sec + dur_sec, text))
        return segments

    @staticmethod
    def _parse_vtt(file_path: Path) -> List[Tuple[float, float, str]]:
        """Parses WebVTT caption file into (start_sec, end_sec, text) tuples."""
        def _ts_to_sec(ts: str) -> float:
            parts = ts.replace(",", ".").split(":")
            if len(parts) == 3:
                return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
            if len(parts) == 2:
                return int(parts[0]) * 60 + float(parts[1])
            return 0.0

        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()

        segments: List[Tuple[float, float, str]] = []
        ts_re = re.compile(r"(\d{1,2}:?\d{2}:\d{2}[.,]\d{3})\s*-->\s*(\d{1,2}:?\d{2}:\d{2}[.,]\d{3})")
        cur_start, cur_end = 0.0, 0.0
        cur_text: List[str] = []

        for raw in lines:
            line = raw.strip()
            m = ts_re.search(line)
            if m:
                if cur_text:
                    cleaned = re.sub(r"<[^>]+>", "", " ".join(cur_text)).strip()
                    if cleaned:
                        segments.append((cur_start, cur_end, cleaned))
                    cur_text = []
                cur_start = _ts_to_sec(m.group(1))
                cur_end = _ts_to_sec(m.group(2))
            elif not line:
                if cur_text:
                    cleaned = re.sub(r"<[^>]+>", "", " ".join(cur_text)).strip()
                    if cleaned:
                        segments.append((cur_start, cur_end, cleaned))
                    cur_text = []
            elif not line.startswith(("WEBVTT", "Kind:", "Language:")) and not line.isdigit():
                cur_text.append(line)

        if cur_text:
            cleaned = re.sub(r"<[^>]+>", "", " ".join(cur_text)).strip()
            if cleaned:
                segments.append((cur_start, cur_end, cleaned))
        return segments

    def scan_captions(
        self,
        stream_url_or_id: str,
        max_peaks: int = 5,
        window_sec: float = 90.0,
        hop_sec: float = 15.0,
        min_peak_distance_sec: float = 90.0,
    ) -> List[Dict[str, Any]]:
        """
        Tier 1: Fetches YouTube captions without downloading media and scores 90s windows
        for hook phrases, question density, audience reactions, and WPM bursts.
        """
        target = (
            stream_url_or_id
            if stream_url_or_id.startswith("http")
            else f"https://www.youtube.com/watch?v={stream_url_or_id}"
        )
        run_tag = uuid.uuid4().hex[:8]
        out_tpl = str(self.temp_dir / f"caps_{run_tag}.%(ext)s")

        ydl_opts = {
            "skip_download": True,
            "writesubtitles": True,
            "writeautomaticsub": True,
            "subtitleslangs": ["en", "en-US", "en-GB", "hi"],
            "subtitlesformat": "json3/vtt",
            "outtmpl": out_tpl,
            "quiet": True,
            "no_warnings": True,
            "nocheckcertificate": True,
            "socket_timeout": 20,
        }

        sub_files: List[Path] = []
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                ydl.extract_info(target, download=True)

            sub_files = sorted(self.temp_dir.glob(f"caps_{run_tag}.*"))
            if not sub_files:
                logger.info("No YouTube captions available for podcast hook scan.")
                return []

            # Prefer json3 over vtt if both exist
            chosen = next((p for p in sub_files if p.suffix == ".json3"), sub_files[0])
            segments = (
                self._parse_json3(chosen)
                if chosen.suffix == ".json3"
                else self._parse_vtt(chosen)
            )
            if len(segments) < 10:
                return []

            total_dur = segments[-1][1]
            if total_dur < window_sec:
                return []

            # Compute baseline WPM across the full transcript
            total_words = sum(len(t.split()) for _, _, t in segments)
            baseline_wpm = max(60.0, (total_words / max(1.0, total_dur)) * 60.0)

            candidates: List[Dict[str, Any]] = []
            t = 30.0  # Skip intro boilerplate
            while t + window_sec <= total_dur - 15.0:
                w_end = t + window_sec
                win_texts = [txt for s, e, txt in segments if e >= t and s <= w_end]
                if win_texts:
                    joined = " ".join(win_texts)
                    words = joined.split()
                    wpm = (len(words) / window_sec) * 60.0
                    wpm_boost = max(0.0, (wpm - baseline_wpm) / baseline_wpm) * 15.0
                    hook_hits = len(HOOK_PATTERNS.findall(joined))
                    question_hits = joined.count("?")
                    reaction_hits = len(REACTION_PATTERNS.findall(joined))

                    score = (
                        hook_hits * 3.0
                        + question_hits * 2.5
                        + reaction_hits * 5.0
                        + wpm_boost
                    )
                    if score > 0:
                        candidates.append({
                            "timestamp": round(t + window_sec / 2.0, 1),
                            "score": round(score, 2),
                            "hook_hits": hook_hits,
                            "questions": question_hits,
                            "wpm": round(wpm, 1),
                            "source": "Podcast Caption Hooks",
                        })
                t += hop_sec

            if not candidates:
                return []

            candidates.sort(key=lambda x: x["score"], reverse=True)
            selected: List[Dict[str, Any]] = []
            for cand in candidates:
                if all(abs(cand["timestamp"] - p["timestamp"]) >= min_peak_distance_sec for p in selected):
                    selected.append(cand)
                    if len(selected) >= max_peaks:
                        break

            selected.sort(key=lambda x: x["timestamp"])
            summaries = [
                f"{int(p['timestamp']//60)}m{int(p['timestamp']%60)}s (score={p['score']}, hooks={p['hook_hits']})"
                for p in selected
            ]
            logger.info(
                f"Podcast Caption Scanner detected {len(selected)} peak(s) across {total_dur/60:.1f} mins: {summaries}"
            )
            return selected

        except Exception as err:
            logger.warning(f"Podcast caption scan failed: {err}")
            return []
        finally:
            for sf in self.temp_dir.glob(f"caps_{run_tag}.*"):
                try:
                    sf.unlink()
                except Exception:
                    pass

    def scan_vocal_cadence(
        self,
        audio_file_path: str,
        sample_rate: int = 8000,
        min_peak_distance_sec: float = 60.0,
        max_peaks: int = 5,
    ) -> List[Dict[str, Any]]:
        """
        Tier 2 Fallback (when captions are disabled):
        Detects rapid speaker turn-taking (short pause-to-speech transitions) and
        vocal brightness/energy variance across 15s windows using fast CPU numpy analysis.
        """
        p = Path(audio_file_path)
        if not p.exists():
            logger.error(f"Audio file not found for vocal cadence scanning: {audio_file_path}")
            return []

        logger.info(f"Scanning podcast vocal cadence & turn-taking on CPU for: {p.name}...")
        cmd = [
            "ffmpeg", "-y", "-i", str(p.resolve()),
            "-vn", "-ac", "1", "-ar", str(sample_rate), "-f", "s16le", "pipe:1"
        ]
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            raw_pcm, _ = proc.communicate(timeout=60)
            if proc.returncode != 0 or not raw_pcm:
                return []
        except Exception as err:
            logger.warning(f"Vocal cadence PCM extraction failed: {err}")
            return []

        samples = np.frombuffer(raw_pcm, dtype=np.int16).astype(np.float32)
        duration_sec = len(samples) / sample_rate
        if duration_sec < 20.0:
            return []

        # Compute 100ms frame RMS and Zero-Crossing Rate (proxy for vocal brightness/excitement)
        frame_len = int(sample_rate * 0.1)
        num_frames = len(samples) // frame_len
        if num_frames < 150:
            return []

        frames = samples[: num_frames * frame_len].reshape(num_frames, frame_len)
        frame_rms = np.sqrt(np.mean(frames ** 2, axis=1))
        # Zero-crossing rate per frame
        zcr = np.mean(np.abs(np.diff(np.signbit(frames), axis=1)), axis=1)

        # Adaptive VAD threshold anchored to active speech (90th percentile) to ignore room noise
        nonzero_rms = frame_rms[frame_rms > 1e-3]
        if len(nonzero_rms) == 0:
            return []
        vad_thresh = max(1e-3, float(np.percentile(nonzero_rms, 90)) * 0.25)
        is_speech = (frame_rms > vad_thresh).astype(np.int16)

        # Slide 15-second (150-frame) window with 3-second (30-frame) hop
        win_frames = 150
        hop_frames = 30
        candidates: List[Dict[str, Any]] = []

        for start_f in range(0, num_frames - win_frames, hop_frames):
            end_f = start_f + win_frames
            w_speech = is_speech[start_f:end_f]
            speech_ratio = float(np.mean(w_speech))
            # Ignore silent intros or dead air
            if speech_ratio < 0.35:
                continue

            # Count speech-to-pause / pause-to-speech transitions (rapid turn-taking & punchy cadence)
            transitions = int(np.sum(np.abs(np.diff(w_speech))))
            active_rms = frame_rms[start_f:end_f][w_speech == 1]
            active_zcr = zcr[start_f:end_f][w_speech == 1]

            rms_cv = float(np.std(active_rms) / max(1e-4, np.mean(active_rms)))
            zcr_var = float(np.std(active_zcr)) * 10.0

            cadence_score = transitions * 0.6 + rms_cv * 8.0 + zcr_var * 4.0
            mid_sec = ((start_f + end_f) / 2.0) * 0.1
            if duration_sec > 60.0 and (mid_sec < 10.0 or mid_sec > duration_sec - 5.0):
                continue

            candidates.append({
                "timestamp": round(mid_sec, 1),
                "score": round(cadence_score, 2),
                "transitions": transitions,
                "source": "Podcast Vocal Cadence",
            })

        if not candidates:
            return []

        candidates.sort(key=lambda x: x["score"], reverse=True)
        selected: List[Dict[str, Any]] = []
        for cand in candidates:
            if all(abs(cand["timestamp"] - p["timestamp"]) >= min_peak_distance_sec for p in selected):
                selected.append(cand)
                if len(selected) >= max_peaks:
                    break

        selected.sort(key=lambda x: x["timestamp"])
        summaries = [
            f"{int(p['timestamp']//60)}m{int(p['timestamp']%60)}s (cadence={p['score']}, turns={p['transitions']})"
            for p in selected
        ]
        logger.info(
            f"Podcast Vocal Cadence Scanner detected {len(selected)} peak(s) across {duration_sec/60:.1f} mins: {summaries}"
        )
        return selected
