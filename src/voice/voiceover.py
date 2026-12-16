"""Module: Local GPU-Accelerated Expressive Voiceover Hook

Generates emotionally expressive, dynamic narrator hook audio using Kokoro-82M locally.
Zero external APIs. Zero cloud cost. Uses:
1. Expressive voice style blends (am_puck + am_fenrir for hype, am_michael + am_onyx for emotional stories)
2. Phrase-by-phrase synthesis with natural breath pauses and dynamic pacing contrast
3. Broadcast FFmpeg vocal mastering (chest warmth EQ, presence, compression, micro-room depth, and ducking)
"""

import re
import subprocess
from pathlib import Path
from typing import Optional, Dict, Any, Union, List, Tuple
import numpy as np

from src.utils.config import ROOT_DIR, TEMP_DIR
from src.utils.logger import logger

KOKORO_MODEL_PATH = ROOT_DIR / "models" / "kokoro" / "kokoro-v1.0.onnx"
KOKORO_VOICES_PATH = ROOT_DIR / "models" / "kokoro" / "voices-v1.0.bin"

# Expressive voice presets (weighted vector blends for confidence, excitement & natural warmth)
VOICE_PRESETS: Dict[str, Union[str, Dict[str, float]]] = {
    "Confident_Hype": {"am_michael": 0.50, "am_fenrir": 0.35, "am_echo": 0.15},
    "Energetic_Creator": {"am_liam": 0.50, "am_michael": 0.35, "am_onyx": 0.15},
    "Bold_Storyteller": {"am_adam": 0.45, "am_fenrir": 0.35, "am_michael": 0.20},
    "Sharp_British_Host": {"bm_daniel": 0.55, "bm_george": 0.25, "am_michael": 0.20},
    "Expressive_Female": {"af_heart": 0.65, "af_bella": 0.35},
    "Natural": {"am_michael": 0.50, "am_onyx": 0.30, "am_liam": 0.20},
    "Energetic": {"am_michael": 0.50, "am_fenrir": 0.35, "am_echo": 0.15},
    "Dramatic": {"am_adam": 0.45, "bm_george": 0.35, "am_onyx": 0.20},
    "Custom": {"am_michael": 0.50, "am_fenrir": 0.35, "am_echo": 0.15},
    "hype_streamer": {"am_michael": 0.50, "am_fenrir": 0.35, "am_echo": 0.15},
    "emotional_story": {"am_adam": 0.45, "bm_george": 0.35, "am_michael": 0.20},
    "podcast_deep": {"am_michael": 0.50, "am_onyx": 0.35, "bm_george": 0.15},
    "excited_creator": {"am_liam": 0.50, "am_michael": 0.35, "am_onyx": 0.15},
    "action_hero": {"am_fenrir": 0.60, "am_adam": 0.40},
    "witty_gamer": {"am_liam": 0.55, "am_michael": 0.45},
    "female_hype": {"af_heart": 0.65, "af_bella": 0.35},
}

NARRATION_PRESET_CONFIGS: Dict[str, Dict[str, float]] = {
    "Natural": {"base_speed": 0.98, "sentence_pause": 0.24, "clause_pause": 0.09},
    "Energetic": {"base_speed": 1.04, "sentence_pause": 0.19, "clause_pause": 0.07},
    "Dramatic": {"base_speed": 0.93, "sentence_pause": 0.30, "clause_pause": 0.12},
    "Custom": {"base_speed": 1.00, "sentence_pause": 0.23, "clause_pause": 0.09},
}

DELIVERY_STYLE_MODIFIERS: Dict[str, Dict[str, float]] = {
    "excited": {"speed_delta": 0.04, "sentence_pause": 0.18, "clause_pause": 0.07},
    "curious": {"speed_delta": -0.01, "sentence_pause": 0.24, "clause_pause": 0.09},
    "dramatic": {"speed_delta": -0.06, "sentence_pause": 0.30, "clause_pause": 0.12},
    "conversational": {"speed_delta": 0.00, "sentence_pause": 0.22, "clause_pause": 0.09},
    "serious": {"speed_delta": -0.04, "sentence_pause": 0.26, "clause_pause": 0.11},
    "calm": {"speed_delta": -0.05, "sentence_pause": 0.28, "clause_pause": 0.12},
    "emphatic": {"speed_delta": -0.02, "sentence_pause": 0.24, "clause_pause": 0.10},
}


class VoiceoverEngine:
    """Local, offline, zero-cost expressive voice hook generator."""

    _instance = None
    _kokoro = None

    def __init__(
        self,
        model_path: Optional[Path] = None,
        voices_path: Optional[Path] = None
    ):
        self.model_path = Path(model_path) if model_path else KOKORO_MODEL_PATH
        self.voices_path = Path(voices_path) if voices_path else KOKORO_VOICES_PATH

    def _load_model(self):
        if self._kokoro is not None:
            return self._kokoro

        if not self.model_path.exists() or not self.voices_path.exists():
            raise FileNotFoundError(
                f"Kokoro model assets not ready. Looking for:\n"
                f"- Model: {self.model_path}\n"
                f"- Voices: {self.voices_path}"
            )

        import kokoro_onnx
        logger.info(f"Loading local Kokoro-82M TTS engine from {self.model_path.name}...")
        self._kokoro = kokoro_onnx.Kokoro(
            model_path=str(self.model_path.resolve()),
            voices_path=str(self.voices_path.resolve())
        )
        logger.info("Kokoro-82M TTS engine loaded successfully.")
        return self._kokoro

    @staticmethod
    def _format_expressive_text(text: str) -> str:
        """
        Shapes spoken hook text for natural human TTS intonation:
        - Preserves apostrophes and contractions
        - Strips emojis/decorative quotes
        - Adds dramatic tension pauses and expressive ending inflection
        """
        cleaned = re.sub(r"[^\w\s\.,!\?'\-:;]", "", text or "").strip()
        cleaned = re.sub(r"\s+", " ", cleaned)
        if not cleaned:
            return "Wait... you need to see what happens next!"

        cleaned = re.sub(
            r"\s+(and this happened|until this happened|gone wrong|you won't believe|watch what|nobody noticed)\b",
            r"... \1",
            cleaned,
            flags=re.IGNORECASE,
        )
        cleaned = re.sub(r"\s*[-—:]\s*", "... ", cleaned)

        cleaned = cleaned.rstrip(".")
        if cleaned and cleaned[-1] not in ("!", "?"):
            if cleaned.lower().startswith(("why ", "how ", "what ", "did ", "can ", "is ", "would ", "ever ")):
                cleaned += "?!"
            else:
                cleaned += "!"
        return cleaned

    @staticmethod
    def _split_phrases(text: str) -> List[str]:
        """Splits multi-clause hook into 1-3 rhythmic phrases for dynamic pacing & breath pauses."""
        parts = [p.strip() for p in re.split(r"(?<=[!\?])\s+|\.\.\.\s*", text) if p.strip()]
        if not parts:
            return [text]
        # Keep at most 3 phrases so intro stays under ~4.5s
        if len(parts) > 3:
            parts = [parts[0], " ".join(parts[1:-1]), parts[-1]]
        return parts

    def _resolve_voice(self, kokoro, voice: str) -> Union[str, np.ndarray]:
        """Resolves a preset name, single voice ID, or weighted voice style blend."""
        spec = VOICE_PRESETS.get(voice, voice)
        if isinstance(spec, dict):
            blended = None
            for v_name, weight in spec.items():
                vec = kokoro.get_voice_style(v_name)
                blended = vec * weight if blended is None else blended + (vec * weight)
            return blended
        return spec

    @staticmethod
    def analyze_sentence_style(sentence: str, emotion_tone: str = "conversational") -> str:
        """
        Analyzes a narration sentence and selects an appropriate delivery style:
        excited, curious, dramatic, conversational, serious, calm, or emphatic.
        """
        s = sentence.strip()
        lower = s.lower()
        if "?" in s or lower.startswith(("why ", "how ", "what ", "did you ", "have you ", "ever wonder")):
            return "curious"
        if any(tok in lower for tok in ("never", "actually", "truth is", "everything changed", "nobody noticed", "secret", "warning", "deadly", "insane", "shocking")):
            return "dramatic"
        if "!" in s or any(tok in lower for tok in ("wait until", "watch this", "finally", "unbelievable", "crazy", "win", "breakthrough")):
            return "excited" if emotion_tone != "serious" else "emphatic"
        if any(tok in lower for tok in ("remember", "important", "key", "only", "must", "critical", "exact")):
            return "emphatic"
        if any(tok in lower for tok in ("risk", "mistake", "problem", "danger", "failed", "loss", "cost")):
            return "serious"
        if emotion_tone in ("calm", "emotional"):
            return "calm"
        return "conversational"

    def generate_hook_voiceover(
        self,
        text: str,
        output_wav: str,
        voice: str = "Natural",
        speed: Optional[float] = None,
        emotion_tone: str = "conversational",
        narration_preset: Optional[str] = None,
        custom_config: Optional[Dict[str, Any]] = None,
        tts_engine: Optional[str] = None,
        topic: str = "",
        category: str = "",
    ) -> Dict[str, Any]:
        """
        Generates natural, emotionally expressive narration locally.
        Routes to ChatterboxAdaptiveNarrator when tts_engine='chatterbox' (or TTS_ENGINE='chatterbox'),
        otherwise uses local Kokoro-82M with configurable presets and sentence-level delivery styles.
        """
        from src.utils.config import TTS_ENGINE
        selected_engine = (tts_engine or TTS_ENGINE or "kokoro").strip().lower()
        if selected_engine == "chatterbox":
            from src.voice.chatterbox_service import ChatterboxAdaptiveNarrator
            return ChatterboxAdaptiveNarrator().synthesize(
                text=text,
                output_wav=output_wav,
                topic=topic,
                category=category,
                mood_hint=emotion_tone,
                overrides=custom_config,
            )

        import soundfile as sf

        kokoro = self._load_model()
        preset_name = narration_preset or (voice if voice in NARRATION_PRESET_CONFIGS else "Natural")
        preset_cfg = dict(NARRATION_PRESET_CONFIGS.get(preset_name, NARRATION_PRESET_CONFIGS["Natural"]))
        if preset_name == "Custom" and custom_config:
            for k in ("base_speed", "sentence_pause", "clause_pause"):
                if k in custom_config and custom_config[k] is not None:
                    preset_cfg[k] = float(custom_config[k])

        base_speed = float(speed) if speed is not None else preset_cfg["base_speed"]
        # Use preset voice blend unless caller explicitly passed a specific voice/legacy preset
        selected_voice_key = (
            custom_config.get("voice", voice) if (preset_name == "Custom" and custom_config) else voice
        )
        if selected_voice_key in ("hype_streamer", "excited_creator") and narration_preset in ("Natural", "Dramatic"):
            selected_voice_key = narration_preset

        expressive_text = self._format_expressive_text(text)
        sentences = [s.strip() for s in re.split(r'(?<=[.!?])\s+', expressive_text) if s.strip()]
        if not sentences:
            sentences = [expressive_text]

        resolved_voice = self._resolve_voice(kokoro, selected_voice_key)
        voice_label = selected_voice_key if isinstance(resolved_voice, np.ndarray) else resolved_voice

        logger.info(
            f"Generating expressive narration [{preset_name}] ({len(sentences)} sentence(s), "
            f"voice={voice_label}, base_speed={base_speed:.2f}): '{expressive_text}'"
        )

        audio_chunks: List[np.ndarray] = []
        styles_used: List[str] = []
        sample_rate = 24000
        prev_style = None

        for idx, sentence in enumerate(sentences):
            style = self.analyze_sentence_style(sentence, emotion_tone=emotion_tone)
            # Avoid making every consecutive sentence overly excited
            if style == "excited" and prev_style == "excited":
                style = "emphatic"
            prev_style = style
            styles_used.append(style)

            mod = DELIVERY_STYLE_MODIFIERS.get(style, DELIVERY_STYLE_MODIFIERS["conversational"])
            s_speed = max(0.84, min(1.14, base_speed + mod["speed_delta"]))
            s_pause = max(0.12, min(0.45, (preset_cfg["sentence_pause"] + mod["sentence_pause"]) / 2.0))
            c_pause = max(0.05, min(0.20, (preset_cfg["clause_pause"] + mod["clause_pause"]) / 2.0))

            try:
                samples, sr = kokoro.create(
                    text=sentence,
                    voice=resolved_voice,
                    speed=s_speed,
                    lang="en-us",
                    trim=True,
                    sentence_pause=s_pause,
                    clause_pause=c_pause,
                    continuous=False,
                )
            except TypeError:
                samples, sr = kokoro.create(
                    text=sentence,
                    voice=resolved_voice,
                    speed=s_speed,
                    lang="en-us",
                )

            sample_rate = sr
            if len(samples) > 0:
                chunk = samples.astype(np.float32)
                # Gentle 18ms edge taper + subtle -58 dBFS mic room-tone pause
                fade_n = min(int(sample_rate * 0.018), len(chunk) // 4)
                if fade_n > 1:
                    chunk[:fade_n] *= np.linspace(0.0, 1.0, fade_n, dtype=np.float32)
                    chunk[-fade_n:] *= np.linspace(1.0, 0.0, fade_n, dtype=np.float32)
                audio_chunks.append(chunk)
                if idx < len(sentences) - 1:
                    pause_n = int(sample_rate * s_pause)
                    rng = np.random.default_rng(idx + 11)
                    audio_chunks.append(rng.normal(0.0, 0.0012, pause_n).astype(np.float32))

        # Trailing 180ms silence pad prevents final syllable truncation during AAC/MP4 muxing
        audio_chunks.append(np.zeros(int(sample_rate * 0.18), dtype=np.float32))
        full_samples = np.concatenate(audio_chunks) if audio_chunks else np.zeros(sample_rate, dtype=np.float32)

        # Normalize peak amplitude to -1 dBFS before FFmpeg studio mastering
        peak = float(np.max(np.abs(full_samples))) if len(full_samples) > 0 else 0.0
        if peak > 1e-4:
            full_samples = (full_samples / peak) * 0.89

        out_p = Path(output_wav)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(out_p.resolve()), full_samples, sample_rate)

        duration = len(full_samples) / sample_rate
        logger.info(
            f"Generated expressive narration: {out_p.name} ({duration:.2f}s, {sample_rate}Hz, styles={styles_used})"
        )

        return {
            "file_path": str(out_p.resolve()),
            "duration": duration,
            "sample_rate": sample_rate,
            "text": expressive_text,
            "preset": preset_name,
            "styles": styles_used,
        }

    @staticmethod
    def _ensure_sfx_and_music_bed() -> Tuple[Path, Path]:
        """
        Ensures 100% local, copyright-free intro whoosh SFX and subtle ambient music bed exist.
        Uses any user-supplied .mp3/.wav in ./assets/music/ if present, otherwise synthesizes
        a warm cinematic pad and crisp intro whoosh locally.
        """
        import numpy as np
        import soundfile as sf

        sfx_dir = ROOT_DIR / "models" / "sfx"
        sfx_dir.mkdir(parents=True, exist_ok=True)
        whoosh_path = sfx_dir / "intro_whoosh.wav"
        bed_path = sfx_dir / "ambient_bed.wav"

        sr = 24000
        if not whoosh_path.exists():
            dur = 0.28
            t = np.linspace(0, dur, int(sr * dur), endpoint=False, dtype=np.float32)
            rng = np.random.default_rng(42)
            noise = rng.normal(0, 1, len(t)).astype(np.float32)
            # Smooth moving-average lowpass for warm air whoosh + soft 85Hz sub thump
            kernel = np.ones(14, dtype=np.float32) / 14.0
            warm_noise = np.convolve(noise, kernel, mode="same")
            env = np.sin(np.pi * (t / dur)) ** 1.6
            thump = 0.45 * np.sin(2 * np.pi * (95.0 - 45.0 * (t / dur)) * t) * np.exp(-14.0 * t)
            whoosh = (warm_noise * env * 0.55 + thump)
            whoosh = (whoosh / max(float(np.max(np.abs(whoosh))), 1e-4)) * 0.75
            sf.write(str(whoosh_path), whoosh.astype(np.float32), sr)

        # Check for user-provided royalty-free tracks in ./assets/music/
        music_dir = ROOT_DIR / "assets" / "music"
        if music_dir.exists():
            custom_tracks = sorted(list(music_dir.glob("*.mp3")) + list(music_dir.glob("*.wav")))
            if custom_tracks:
                return whoosh_path, custom_tracks[0]

        if not bed_path.exists():
            dur = 60.0
            t = np.linspace(0, dur, int(sr * dur), endpoint=False, dtype=np.float32)
            # Warm C-minor / F-major cinematic ambient pad (root + fifth + octave + gentle LFO)
            lfo = 0.65 + 0.35 * np.sin(2 * np.pi * 0.12 * t)
            pad = (
                0.45 * np.sin(2 * np.pi * 130.81 * t)   # C3
                + 0.30 * np.sin(2 * np.pi * 196.00 * t) # G3
                + 0.20 * np.sin(2 * np.pi * 233.08 * t) # Bb3 (emotional warmth)
                + 0.15 * np.sin(2 * np.pi * 261.63 * t) # C4
            ) * lfo
            # Gentle fade in/out for seamless looping
            fade_n = int(sr * 1.5)
            pad[:fade_n] *= np.linspace(0, 1, fade_n, dtype=np.float32)
            pad[-fade_n:] *= np.linspace(1, 0, fade_n, dtype=np.float32)
            pad = (pad / max(float(np.max(np.abs(pad))), 1e-4)) * 0.45
            sf.write(str(bed_path), pad.astype(np.float32), sr)

        return whoosh_path, bed_path

    @staticmethod
    def overlay_voiceover_with_ducking(
        video_path: str,
        voiceover_wav_path: str,
        output_video_path: str,
        voice_start_delay: float = 0.08,
        duck_factor: float = 0.20,
        delay_clip_until_narration_ends: bool = True,
    ) -> str:
        """
        Masters the narration audio with chest warmth, presence, and subtle ambient bed.
        When delay_clip_until_narration_ends=True (default), freezes the opening video frame
        while the narration speaks and starts the actual clip video & clip audio only AFTER
        the narration finishes.
        """
        v_in = Path(video_path)
        v_out = Path(output_video_path)
        voice_wav = Path(voiceover_wav_path)

        if not voice_wav.exists() or voice_wav.stat().st_size < 1000:
            logger.warning("Voiceover file missing or empty. Skipping audio overlay.")
            return str(v_in.resolve())

        import soundfile as sf
        info = sf.info(str(voice_wav.resolve()))
        raw_voice_dur = float(info.duration)
        delay_ms = int(voice_start_delay * 1000)

        whoosh_path, bed_path = VoiceoverEngine._ensure_sfx_and_music_bed()

        STUDIO_VOCAL_FILTER = (
            "highpass=f=100,afftdn=nf=-25:tn=1,"
            "equalizer=f=140:t=q:w=1.2:g=-1.5,"
            "equalizer=f=380:t=q:w=1.5:g=-2.0,"
            "equalizer=f=2800:t=q:w=1.4:g=2.2,"
            "equalizer=f=6500:t=q:w=1.8:g=-2.5,"
            "acompressor=threshold=-18dB:ratio=2.3:attack=15:release=180:makeup=2.2,"
            "alimiter=limit=0.92"
        )

        if delay_clip_until_narration_ends:
            # Hold first frame while narration finishes, then start clip video & clip audio cleanly
            intro_hold = round(voice_start_delay + raw_voice_dur + 0.05, 3)
            clip_delay_ms = int(round(intro_hold * 1000))
            logger.info(
                f"Delaying clip start by {intro_hold:.2f}s until narration finishes "
                f"(voice={raw_voice_dur:.2f}s, delay={voice_start_delay:.2f}s)..."
            )
            filter_complex = (
                f"[0:v]tpad=start_duration={intro_hold}:start_mode=clone[vout];"
                f"[1:a]{STUDIO_VOCAL_FILTER},adelay={delay_ms}|{delay_ms}[voice];"
                f"[2:a]volume=0.22[sfx];"
                f"[3:a]volume=0.055,atrim=0:{intro_hold},afade=t=out:st={max(0.0, intro_hold - 0.35):.2f}:d=0.35[bed];"
                f"[0:a]adelay={clip_delay_ms}|{clip_delay_ms}[bg];"
                f"[bg][voice][sfx][bed]amix=inputs=4:duration=first:dropout_transition=0:normalize=0[aout]"
            )
            cmd = [
                "ffmpeg",
                "-y",
                "-i", str(v_in.resolve()),
                "-i", str(voice_wav.resolve()),
                "-i", str(whoosh_path.resolve()),
                "-stream_loop", "-1", "-i", str(bed_path.resolve()),
                "-filter_complex", filter_complex,
                "-map", "[vout]",
                "-map", "[aout]",
                "-c:v", "libx264",
                "-preset", "veryfast",
                "-crf", "22",
                "-c:a", "aac",
                "-b:a", "192k",
                "-movflags", "+faststart",
                str(v_out.resolve()),
            ]
        else:
            voice_dur = raw_voice_dur + 0.25
            duck_end = voice_start_delay + voice_dur
            logger.info(
                f"Applying studio vocal mastering + intro SFX + ambient bed + audio ducking "
                f"(factor {duck_factor:.2f}) from {voice_start_delay:.2f}s to {duck_end:.2f}s..."
            )
            filter_complex = (
                f"[1:a]{STUDIO_VOCAL_FILTER},adelay={delay_ms}|{delay_ms}[voice];"
                f"[2:a]volume=0.25[sfx];"
                f"[3:a]volume=0.065,volume=enable='between(t,{voice_start_delay},{duck_end})':volume=0.45[bed];"
                f"[0:a]volume=enable='between(t,{voice_start_delay},{duck_end})':volume={duck_factor}[bg];"
                f"[bg][voice][sfx][bed]amix=inputs=4:duration=first:dropout_transition=2:normalize=0[aout]"
            )
            cmd = [
                "ffmpeg",
                "-y",
                "-i", str(v_in.resolve()),
                "-i", str(voice_wav.resolve()),
                "-i", str(whoosh_path.resolve()),
                "-stream_loop", "-1", "-i", str(bed_path.resolve()),
                "-filter_complex", filter_complex,
                "-map", "0:v",
                "-map", "[aout]",
                "-c:v", "copy",
                "-c:a", "aac",
                "-b:a", "192k",
                str(v_out.resolve()),
            ]

        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        if res.returncode != 0:
            logger.warning(f"FFmpeg audio ducking failed ({res.stderr[-200:] if res.stderr else 'error'}). Keeping original video.")
            return str(v_in.resolve())

        logger.info(f"Successfully blended studio-mastered voice hook into {v_out.name}")
        return str(v_out.resolve())
