"""Modular Chatterbox Adaptive Male Narration Service for SideHustle Core.

Runs Chatterbox TTS inside the isolated `.venv_chatterbox` environment, enforces
authorized male voice reference audio (never silently falling back to female or
unknown voices), auto-detects English / Hindi / Hinglish from script content,
and adapts delivery parameters (exaggeration, CFG weight, pace, pauses) to the
video's subject, mood, and storytelling style.
"""

import json
import re
import subprocess
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

from src.utils.config import (
    CHATTERBOX_CACHE_DIR,
    CHATTERBOX_DEVICE,
    CHATTERBOX_MAX_VRAM_MB,
    CHATTERBOX_MODEL_VARIANT,
    CHATTERBOX_PYTHON,
    MALE_ENGLISH_REF_WAV,
    MALE_HINDI_REF_WAV,
    TEMP_DIR,
)
from src.utils.logger import logger

WORKER_SCRIPT = Path(__file__).resolve().parent / "chatterbox_worker.py"

SPOKEN_WRITING_RULES = (
    "NATURAL SPOKEN VOICE RULES (use as flexible guidance, keep natural flow):\n"
    "- Keep my meaning and my way of speaking. Don't add new points.\n"
    "- Use short sentences, one idea each, with varied length.\n"
    "- Use contractions and everyday spoken words.\n"
    "- Use commas for short pauses and full stops for longer ones.\n"
    "- To stress a word, move it to the end of its sentence or give it its own short sentence.\n"
    "- Write numbers, symbols, and abbreviations as they are spoken.\n"
    "- Put each sentence on its own line, followed by | and the pause after it in seconds: "
    "0.2 within a thought, 0.4 between sentences, 0.8 before a new topic or key point."
)


def strip_pause_markers(text: str) -> str:
    """Removes inline `| 0.4` pause tags so subtitles and displays stay clean."""
    cleaned_lines = [re.sub(r"\s*\|\s*[0-9]+(?:\.[0-9]+)?\s*$", "", ln).strip() for ln in (text or "").splitlines()]
    return re.sub(r"\s+", " ", " ".join(ln for ln in cleaned_lines if ln)).strip()

HINGLISH_MARKERS = {
    "kya", "hai", "hain", "nahi", "bhai", "yaar", "lekin", "kyunki", "aur",
    "dekho", "samjho", "karo", "kaise", "matlab", "bahut", "sabse", "abhi",
    "toh", "bhi", "yeh", "woh", "iska", "uska", "mera", "tera", "apna",
}

DELIVERY_PROFILES: Dict[str, Dict[str, Any]] = {
    "technology_ai": {
        "mood": "confident_curious",
        "exaggeration": 0.44,
        "cfg_weight": 0.55,
        "temperature": 0.70,
        "chunk_pause_sec": 0.22,
    },
    "business_money": {
        "mood": "authoritative_engaging",
        "exaggeration": 0.42,
        "cfg_weight": 0.55,
        "temperature": 0.70,
        "chunk_pause_sec": 0.26,
    },
    "gaming_internet": {
        "mood": "energetic_conversational",
        "exaggeration": 0.54,
        "cfg_weight": 0.48,
        "temperature": 0.76,
        "chunk_pause_sec": 0.16,
    },
    "mystery_suspense": {
        "mood": "controlled_suspense",
        "exaggeration": 0.56,
        "cfg_weight": 0.44,
        "temperature": 0.74,
        "chunk_pause_sec": 0.54,
    },
    "educational": {
        "mood": "clear_confident",
        "exaggeration": 0.50,
        "cfg_weight": 0.48,
        "temperature": 0.74,
        "chunk_pause_sec": 0.36,
    },
    "emotional_story": {
        "mood": "expressive_grounded",
        "exaggeration": 0.60,
        "cfg_weight": 0.42,
        "temperature": 0.78,
        "chunk_pause_sec": 0.48,
    },
    "general_creator": {
        "mood": "confident_energetic",
        "exaggeration": 0.48,
        "cfg_weight": 0.50,
        "temperature": 0.74,
        "chunk_pause_sec": 0.22,
    },
}


class MissingMaleReferenceError(FileNotFoundError):
    """Raised when the required authorized male reference recording is missing."""


class ChatterboxAdaptiveNarrator:
    """Adaptive, male-only Chatterbox TTS service integrated with SideHustle Core."""

    def __init__(
        self,
        python_exe: Optional[Path] = None,
        cache_dir: Optional[Path] = None,
        english_ref: Optional[Path] = None,
        hindi_ref: Optional[Path] = None,
        model_variant: str = CHATTERBOX_MODEL_VARIANT,
    ):
        self.python_exe = Path(python_exe or CHATTERBOX_PYTHON)
        self.cache_dir = Path(cache_dir or CHATTERBOX_CACHE_DIR)
        self.english_ref = Path(english_ref or MALE_ENGLISH_REF_WAV)
        self.hindi_ref = Path(hindi_ref or MALE_HINDI_REF_WAV)
        self.model_variant = model_variant

    @staticmethod
    def detect_script_language(text: str) -> Dict[str, Any]:
        """
        Inspects actual narration script text to classify:
          - 'en' (English)
          - 'hi' (Hindi - Devanagari)
          - 'hinglish' (mixed Hindi-English code-switching)
        Never translates or modifies the script.
        """
        devanagari_chars = len(re.findall(r"[\u0900-\u097F]", text))
        latin_chars = len(re.findall(r"[A-Za-z]", text))
        tokens = re.findall(r"[A-Za-z]+", text.lower())
        hinglish_hits = sum(1 for t in tokens if t in HINGLISH_MARKERS)

        total_alpha = max(1, devanagari_chars + latin_chars)
        dev_ratio = devanagari_chars / total_alpha

        if dev_ratio >= 0.65:
            return {"detected": "hi", "chatterbox_lang": "hi", "devanagari_ratio": round(dev_ratio, 3)}
        if devanagari_chars > 0 and latin_chars > 0:
            return {"detected": "hinglish", "chatterbox_lang": "hi", "devanagari_ratio": round(dev_ratio, 3)}
        if hinglish_hits >= 2 and len(tokens) > 0 and (hinglish_hits / len(tokens)) >= 0.15:
            return {"detected": "hinglish", "chatterbox_lang": "hi", "hinglish_hits": hinglish_hits}
        return {"detected": "en", "chatterbox_lang": "en", "devanagari_ratio": round(dev_ratio, 3)}

    def resolve_male_reference(self, detected_lang: str) -> Path:
        """
        Enforces consistent male speaker identity.
        Never falls back to a female or unknown default voice.
        """
        if detected_lang == "en":
            if self.english_ref.exists() and self.english_ref.stat().st_size > 1000:
                return self.english_ref
            raise MissingMaleReferenceError(
                f"Required male English reference audio is missing: {self.english_ref}. "
                "Please supply an authorized male recording before generating English narration."
            )

        if detected_lang == "hi":
            if self.hindi_ref.exists() and self.hindi_ref.stat().st_size > 1000:
                return self.hindi_ref
            raise MissingMaleReferenceError(
                f"Required male Hindi reference audio is missing: {self.hindi_ref}. "
                "Please supply an authorized male recording before generating Hindi narration."
            )

        # Hinglish / mixed-language conditioning: prefer Hindi male reference, else English male reference
        if self.hindi_ref.exists() and self.hindi_ref.stat().st_size > 1000:
            return self.hindi_ref
        if self.english_ref.exists() and self.english_ref.stat().st_size > 1000:
            return self.english_ref
        raise MissingMaleReferenceError(
            f"No authorized male reference audio found for mixed-language narration "
            f"(checked {self.hindi_ref} and {self.english_ref})."
        )

    @staticmethod
    def analyze_narration_profile(
        text: str,
        topic: str = "",
        category: str = "",
        mood_hint: str = "",
    ) -> Dict[str, Any]:
        """Infers subject, mood, and calibrated Chatterbox delivery controls."""
        combined = f"{topic} {category} {mood_hint} {text}".lower()
        if any(k in combined for k in ("ai", "tech", "software", "model", "gpu", "code", "science", "robotics")):
            profile_key = "technology_ai"
        elif any(k in combined for k in ("business", "money", "finance", "startup", "revenue", "market", "invest")):
            profile_key = "business_money"
        elif any(k in combined for k in ("game", "gaming", "stream", "gta", "meme", "viral", "react")):
            profile_key = "gaming_internet"
        elif any(k in combined for k in ("mystery", "secret", "warning", "dark", "suspense", "crime")):
            profile_key = "mystery_suspense"
        elif any(k in combined for k in ("learn", "explain", "how", "guide", "why", "lesson")):
            profile_key = "educational"
        elif any(k in combined for k in ("emotion", "story", "heart", "life", "struggle", "cinema", "dream")):
            profile_key = "emotional_story"
        else:
            profile_key = "general_creator"

        cfg = dict(DELIVERY_PROFILES[profile_key])
        cfg["profile"] = profile_key
        return cfg

    def _select_device(self) -> str:
        if CHATTERBOX_DEVICE in ("cuda", "cpu"):
            return CHATTERBOX_DEVICE
        try:
            from src.core.resource_manager import ResourceManager
            rm = ResourceManager()
            if rm.is_emergency_stopped():
                raise RuntimeError("SideHustle Core emergency stop is active; refusing heavy TTS generation.")
            snap = rm.get_snapshot()
            vram_free = float(snap.get("gpu", {}).get("vram_free_mb") or 0.0)
            ram_free = float(snap.get("ram", {}).get("available_gb") or 0.0)
            if vram_free >= 4200 and ram_free >= 6.0:
                return "cuda"
            logger.warning(
                f"[Chatterbox] Using CPU fallback (vram_free={vram_free:.0f}MB, ram_free={ram_free:.2f}GB)."
            )
            return "cpu"
        except Exception as exc:
            if "emergency stop" in str(exc).lower():
                raise
            return "cuda"

    def synthesize(
        self,
        text: str,
        output_wav: str,
        topic: str = "",
        category: str = "",
        mood_hint: str = "",
        overrides: Optional[Dict[str, Any]] = None,
        timeout_sec: int = 240,
    ) -> Dict[str, Any]:
        """Generates adaptive male narration via isolated `.venv_chatterbox`."""
        if not self.python_exe.exists():
            raise FileNotFoundError(
                f"Isolated Chatterbox Python environment not found at {self.python_exe}."
            )

        lang_info = self.detect_script_language(text)
        ref_path = self.resolve_male_reference(lang_info["detected"])
        profile = self.analyze_narration_profile(text, topic=topic, category=category, mood_hint=mood_hint)
        if overrides:
            profile.update({k: v for k, v in overrides.items() if v is not None})

        device = self._select_device()
        payload_path = TEMP_DIR / f"chatterbox_req_{uuid.uuid4().hex[:8]}.json"
        payload = {
            "text": text,
            "language_id": lang_info["chatterbox_lang"],
            "audio_prompt_path": str(ref_path.resolve()),
            "output_wav": str(Path(output_wav).resolve()),
            "cache_dir": str(self.cache_dir.resolve()),
            "device": device,
            "exaggeration": profile["exaggeration"],
            "cfg_weight": profile["cfg_weight"],
            "temperature": profile["temperature"],
            "chunk_pause_sec": profile["chunk_pause_sec"],
            "model_variant": self.model_variant,
        }
        payload_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

        try:
            proc = subprocess.run(
                [str(self.python_exe.resolve()), str(WORKER_SCRIPT.resolve()), "--payload-json", str(payload_path.resolve())],
                capture_output=True,
                text=True,
                timeout=timeout_sec,
            )
            if proc.returncode != 0:
                raise RuntimeError(f"Chatterbox worker failed: {proc.stderr[-600:]}")

            result_line = None
            for line in proc.stdout.splitlines():
                if line.startswith("CHATTERBOX_RESULT_JSON:"):
                    result_line = line.split("CHATTERBOX_RESULT_JSON:", 1)[1]
            if not result_line:
                raise RuntimeError(f"Chatterbox worker did not emit result JSON. stdout={proc.stdout[-300:]}")

            res = json.loads(result_line)
            res["detected_language"] = lang_info["detected"]
            res["reference_audio"] = str(ref_path)
            res["delivery_profile"] = profile
            res["engine"] = "chatterbox"
            if float(res.get("peak_vram_mb", 0)) > CHATTERBOX_MAX_VRAM_MB:
                logger.warning(
                    f"[Chatterbox] Peak VRAM {res['peak_vram_mb']}MB exceeded configured limit {CHATTERBOX_MAX_VRAM_MB}MB."
                )
            return res
        finally:
            try:
                payload_path.unlink(missing_ok=True)
            except Exception:
                pass
