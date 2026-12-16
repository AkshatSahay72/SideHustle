"""Module: CPU Audio Loudness & Vocal Energy Peak Scanner

Fast, zero-GPU, zero-cloud audio scanner that measures acoustic volume and vocal intensity
across streams (e.g. 1-hour audio) to pinpoint moments of screaming, intense laughter,
explosions, and chaos.
"""

import os
import subprocess
from pathlib import Path
from typing import List, Dict, Any, Optional
import numpy as np

from src.utils.logger import logger

class AudioLoudnessScanner:
    """Detects peak decibel / RMS vocal outbursts in audio files using fast CPU numpy analysis."""

    def __init__(self, sample_rate: int = 8000, window_sec: float = 2.5, hop_sec: float = 1.0):
        self.sample_rate = sample_rate
        self.window_samples = int(sample_rate * window_sec)
        self.hop_samples = int(sample_rate * hop_sec)

    def scan_peaks(
        self,
        audio_file_path: str,
        min_peak_distance_sec: float = 60.0,
        max_peaks: int = 5,
        relative_threshold_ratio: float = 1.6
    ) -> List[Dict[str, Any]]:
        """
        Scans an audio file (e.g. 1-hour m4a/mp3/wav) and returns the top peak timestamps
        where loudness significantly exceeds baseline conversational energy.

        Returns:
            List of dicts: [{"timestamp": float, "rms": float, "db_above_baseline": float, "source": "loudness"}, ...]
        """
        p = Path(audio_file_path)
        if not p.exists():
            logger.error(f"Audio file not found for loudness scanning: {audio_file_path}")
            return []

        logger.info(f"Scanning audio loudness energy on CPU for: {p.name}...")

        # Fast decode to 8kHz 16-bit mono PCM via FFmpeg pipe (runs at ~150x real-time)
        cmd = [
            "ffmpeg",
            "-y",
            "-i", str(p.resolve()),
            "-vn",
            "-ac", "1",
            "-ar", str(self.sample_rate),
            "-f", "s16le",
            "pipe:1"
        ]

        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            raw_pcm, _ = proc.communicate(timeout=60)
            if proc.returncode != 0 or not raw_pcm:
                logger.warning(f"FFmpeg PCM extraction failed or returned empty for {p.name}")
                return []
        except Exception as err:
            logger.warning(f"Error during audio PCM extraction: {err}")
            return []

        samples = np.frombuffer(raw_pcm, dtype=np.int16).astype(np.float32)
        total_samples = len(samples)
        if total_samples < self.window_samples:
            logger.info("Audio duration too short for loudness peak analysis.")
            return []

        duration_sec = total_samples / self.sample_rate
        logger.info(f"Decoded {duration_sec:.1f}s of audio ({total_samples} samples). Computing rolling RMS energy...")

        # Compute rolling window RMS
        rms_values = []
        timestamps = []

        for start_idx in range(0, total_samples - self.window_samples, self.hop_samples):
            chunk = samples[start_idx : start_idx + self.window_samples]
            # RMS formula: sqrt(mean(chunk^2))
            rms = np.sqrt(np.mean(chunk ** 2))
            mid_time = (start_idx + (self.window_samples / 2)) / self.sample_rate
            rms_values.append(rms)
            timestamps.append(mid_time)

        if not rms_values:
            return []

        rms_arr = np.array(rms_values)
        baseline_rms = np.median(rms_arr)
        if baseline_rms < 1e-4:
            baseline_rms = 1e-4

        # Convert to relative multiplier over conversational baseline
        relative_energy = rms_arr / baseline_rms

        # Detect candidate peaks (local maxima exceeding threshold)
        candidates = []
        for i in range(1, len(rms_arr) - 1):
            if relative_energy[i] >= relative_threshold_ratio:
                # Must be greater than or equal to adjacent points
                if relative_energy[i] >= relative_energy[i - 1] and relative_energy[i] >= relative_energy[i + 1]:
                    db_boost = round(20 * np.log10(max(1.0, relative_energy[i])), 1)
                    candidates.append({
                        "timestamp": round(timestamps[i], 1),
                        "rms": float(rms_arr[i]),
                        "relative_energy": float(relative_energy[i]),
                        "db_above_baseline": db_boost,
                        "source": "loudness_spike"
                    })

        # Fallback: if no moments crossed strict relative threshold, pick the top energy timestamps
        if not candidates:
            logger.info("No spikes crossed strict threshold. Selecting top energy moments in audio...")
            top_indices = np.argsort(rms_arr)[::-1][:max_peaks * 2]
            for idx in top_indices:
                candidates.append({
                    "timestamp": round(timestamps[idx], 1),
                    "rms": float(rms_arr[idx]),
                    "relative_energy": float(relative_energy[idx]),
                    "db_above_baseline": round(20 * np.log10(max(1.0, relative_energy[idx])), 1),
                    "source": "loudness_peak"
                })

        # Apply Non-Maximum Suppression (NMS) to space out peaks by at least min_peak_distance_sec
        candidates.sort(key=lambda x: x["relative_energy"], reverse=True)
        selected_peaks = []
        for cand in candidates:
            c_time = cand["timestamp"]
            # For long streams (>60s), avoid edge artifacts (very first 10s and last 5s)
            if duration_sec > 60.0 and (c_time < 10.0 or c_time > (duration_sec - 5.0)):
                continue

            if all(abs(c_time - p["timestamp"]) >= min_peak_distance_sec for p in selected_peaks):
                selected_peaks.append(cand)
                if len(selected_peaks) >= max_peaks:
                    break

        # Re-sort chronologically for structured pipeline processing
        selected_peaks.sort(key=lambda x: x["timestamp"])

        peak_summaries = [f"{int(p['timestamp']//60)}m{int(p['timestamp']%60)}s (+{p['db_above_baseline']}dB)" for p in selected_peaks]
        logger.info(
            f"Loudness Scanner detected {len(selected_peaks)} peak action moment(s) across {duration_sec/60:.1f} mins: {peak_summaries}"
        )

        return selected_peaks
