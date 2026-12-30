"""Adaptive Voiceover & Audio Quality Intelligence (Section 7).

Selects delivery profile (language, accent, speed, energy, emotion, pauses) from
content meaning & intended audience while preserving existing production TTS defaults.
Evaluates rendered WAV audio for peak/clipping safety and silence ratio.
"""

import wave
from pathlib import Path
from typing import Any, Dict, Optional

import numpy as np


class AdaptiveVoiceIntelligence:
    """Content-aware narration profile selector and audio QA evaluator."""

    def select_voice_profile(
        self,
        *,
        script_text: str,
        content_objective: str = "storytelling",
        audience_region: str = "IN",
        default_engine: str = "chatterbox",
    ) -> Dict[str, Any]:
        txt = (script_text or "").strip()
        txt_l = txt.lower()

        # Simple language detection (Devanagari vs Roman Hinglish markers vs English)
        has_devanagari = any("\u0900" <= ch <= "\u097f" for ch in txt)
        hinglish_markers = ("bhai", "yaar", "kya", "nahi", "kaise", "dekho", "matlab", "hai", "tha")
        is_hinglish = (not has_devanagari) and sum(1 for m in hinglish_markers if f" {m} " in f" {txt_l} ") >= 2
        language = "hi" if has_devanagari else ("hinglish" if is_hinglish else "en")

        obj = content_objective.lower()
        if any(k in obj for k in ("gaming", "chaos", "comedy", "hype")):
            emotion, speed, energy, pause_style = "energetic", 1.06, "high", "snappy"
        elif any(k in obj for k in ("mystery", "suspense", "drama", "emotional")):
            emotion, speed, energy, pause_style = "dramatic", 0.96, "controlled", "deliberate_breath"
        elif any(k in obj for k in ("business", "tech", "ai", "explainer")):
            emotion, speed, energy, pause_style = "confident_curious", 1.0, "balanced", "natural"
        else:
            emotion, speed, energy, pause_style = "conversational", 1.0, "balanced", "natural"

        return {
            "engine": default_engine,
            "preserve_production_default": True,
            "language": language,
            "accent": "neutral_american_clone" if language == "en" else "natural_indian_male",
            "emotion": emotion,
            "speed": speed,
            "energy": energy,
            "pause_style": pause_style,
            "consistent_speaker_identity": True,
            "audience_region": audience_region.upper(),
        }

    @staticmethod
    def evaluate_wav_quality(wav_path: str) -> Dict[str, Any]:
        p = Path(wav_path)
        if not p.exists():
            return {"ok": False, "error": "WAV file not found."}
        try:
            with wave.open(str(p), "rb") as wf:
                sr = wf.getframerate()
                n_frames = wf.getnframes()
                raw = wf.readframes(n_frames)
            samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            if len(samples) == 0:
                return {"ok": False, "error": "Empty audio."}
            dur = round(len(samples) / float(sr), 2)
            peak = float(np.max(np.abs(samples)))
            rms = float(np.sqrt(np.mean(samples ** 2)))
            clipped_pct = round(float(np.mean(np.abs(samples) >= 0.99)) * 100.0, 3)
            silence_pct = round(float(np.mean(np.abs(samples) < 0.01)) * 100.0, 2)
            ok = clipped_pct < 0.5 and silence_pct < 65.0 and rms > 0.01
            return {
                "ok": ok,
                "duration_sec": dur,
                "peak": round(peak, 4),
                "rms": round(rms, 4),
                "clipped_pct": clipped_pct,
                "silence_pct": silence_pct,
                "warnings": (
                    (["clipping_detected"] if clipped_pct >= 0.5 else [])
                    + (["excessive_silence"] if silence_pct >= 65.0 else [])
                ),
            }
        except Exception as e:
            return {"ok": False, "error": str(e)}
