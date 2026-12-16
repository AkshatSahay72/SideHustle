"""Audio & Voice-Energy Timeline Analyzer (Phase 4).

Builds a timestamp-aligned acoustic timeline across a complete source using
CPU NumPy + FFmpeg PCM extraction. Measures RMS, short-term energy, dynamic range,
pitch variation proxy (ZCR), speech rate, pause duration, voice activity, and
notable acoustic events as supporting evidence (never equating loudness with quality).
"""

import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

from src.discovery.source_store import SharedDiscoveryDB
from src.utils.logger import logger


class AudioTimelineAnalyzer:
    """Computes timestamp-aligned audio features for candidate clip discovery."""

    def __init__(self, store: Optional[SharedDiscoveryDB] = None, sample_rate: int = 8000, window_sec: float = 2.0, hop_sec: float = 1.0):
        self.store = store or SharedDiscoveryDB()
        self.sample_rate = sample_rate
        self.window_samples = int(sample_rate * window_sec)
        self.hop_samples = int(sample_rate * hop_sec)

    def analyze_media(self, source_id: str, media_path: str) -> List[Dict[str, Any]]:
        cached = self.store.get_audio_timeline(source_id)
        if cached:
            return cached

        p = Path(media_path)
        if not p.exists():
            logger.warning(f"[AudioTimeline] Media not found: {media_path}")
            return []

        cmd = ["ffmpeg", "-y", "-i", str(p.resolve()), "-vn", "-ac", "1", "-ar", str(self.sample_rate), "-f", "s16le", "pipe:1"]
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            raw_pcm, _ = proc.communicate(timeout=120)
            if proc.returncode != 0 or not raw_pcm:
                return []
        except Exception as e:
            logger.warning(f"[AudioTimeline] FFmpeg decode failed: {e}")
            return []

        samples = np.frombuffer(raw_pcm, dtype=np.int16).astype(np.float32) / 32768.0
        return self.analyze_samples(source_id, samples)

    def analyze_samples(self, source_id: str, samples: np.ndarray) -> List[Dict[str, Any]]:
        total = len(samples)
        if total < self.window_samples:
            return []

        segments = self.store.get_transcript_segments(source_id)
        frames: List[Dict[str, Any]] = []
        rms_list: List[float] = []

        for idx in range(0, total - self.window_samples + 1, self.hop_samples):
            chunk = samples[idx : idx + self.window_samples]
            start_s = idx / self.sample_rate
            end_s = (idx + self.window_samples) / self.sample_rate
            rms = float(np.sqrt(np.mean(chunk ** 2)))
            ste = float(np.mean(chunk ** 2))
            peak = float(np.max(np.abs(chunk)))
            p10 = float(np.percentile(np.abs(chunk), 10)) + 1e-6
            dyn_db = float(20.0 * np.log10((peak + 1e-6) / p10))
            # Zero-crossing rate as lightweight pitch-variation proxy (Hz)
            zcr = float(np.sum(np.abs(np.diff(np.signbit(chunk)))) / (2.0 * (len(chunk) / self.sample_rate)))
            vad = rms > 0.015
            rms_list.append(rms)

            # Speech rate from aligned transcript words if available
            word_count = 0
            for seg in segments:
                if float(seg["end_sec"]) >= start_s and float(seg["start_sec"]) <= end_s:
                    word_count += len((seg["text"] or "").split())
            wps = round(word_count / max(0.5, end_s - start_s), 2)
            pause_sec = round((end_s - start_s) if not vad else 0.0, 2)

            frames.append(
                {
                    "start_sec": round(start_s, 2),
                    "end_sec": round(end_s, 2),
                    "rms": round(rms, 5),
                    "short_term_energy": round(ste, 6),
                    "dynamic_range_db": round(dyn_db, 2),
                    "pitch_var_hz": round(zcr, 1),
                    "speech_rate_wps": wps,
                    "pause_duration_sec": pause_sec,
                    "voice_activity": vad,
                    "event_tag": "conversational",
                }
            )

        if frames:
            median_rms = float(np.median(rms_list)) or 1e-4
            for idx, f in enumerate(frames):
                ratio = f["rms"] / median_rms
                prev_ratio = (frames[idx - 1]["rms"] / median_rms) if idx > 0 else ratio
                if not f["voice_activity"]:
                    f["event_tag"] = "dramatic_pause"
                elif prev_ratio < 0.7 and ratio > 1.5:
                    f["event_tag"] = "quiet_to_strong"
                elif ratio >= 2.0 and f["dynamic_range_db"] > 18.0:
                    f["event_tag"] = "laughter_or_burst"
                elif ratio >= 1.4:
                    f["event_tag"] = "raised_emphasis"

        self.store.save_audio_timeline(source_id, frames)
        return frames

    def summarize_window(self, source_id: str, start_sec: float, end_sec: float) -> Dict[str, Any]:
        frames = self.store.get_audio_timeline(source_id, start_sec=start_sec, end_sec=end_sec)
        if not frames:
            return {"frames": 0, "avg_rms": 0.0, "dynamic_range_db": 0.0, "events": [], "audio_clarity_score": 0.6}

        avg_rms = sum(f["rms"] for f in frames) / len(frames)
        avg_dyn = sum(f["dynamic_range_db"] for f in frames) / len(frames)
        avg_wps = sum(f["speech_rate_wps"] for f in frames) / len(frames)
        vad_ratio = sum(1 for f in frames if f["voice_activity"]) / len(frames)
        events = list(dict.fromkeys(f["event_tag"] for f in frames if f["event_tag"] != "conversational"))

        # Clarity favors intelligible voice activity & healthy dynamic range, not raw loudness
        clarity = min(1.0, 0.4 + 0.4 * vad_ratio + (0.2 if 8.0 <= avg_dyn <= 35.0 else 0.05))
        return {
            "frames": len(frames),
            "avg_rms": round(avg_rms, 5),
            "dynamic_range_db": round(avg_dyn, 2),
            "avg_speech_rate_wps": round(avg_wps, 2),
            "voice_activity_ratio": round(vad_ratio, 2),
            "events": events,
            "audio_clarity_score": round(clarity, 3),
        }
