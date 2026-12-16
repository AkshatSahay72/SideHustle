"""Module: Transcription via faster-whisper

Extracts audio via FFmpeg and performs GPU-accelerated (CUDA float16)
word-level transcription.
"""

import os
import sys
import subprocess
from pathlib import Path
from typing import Dict, Any, List, Optional

# Ensure Windows finds CUDA DLLs (cublas, cudnn) bundled with PyTorch
if sys.platform == "win32":
    try:
        import torch
        torch_lib = Path(torch.__file__).parent / "lib"
        if torch_lib.exists():
            os.add_dll_directory(str(torch_lib.resolve()))
            if str(torch_lib.resolve()) not in os.environ.get("PATH", ""):
                os.environ["PATH"] = str(torch_lib.resolve()) + os.pathsep + os.environ.get("PATH", "")
    except Exception:
        pass

from faster_whisper import WhisperModel

from src.utils.config import (
    WHISPER_MODEL_SIZE,
    WHISPER_DEVICE,
    WHISPER_COMPUTE_TYPE,
    TEMP_DIR
)
from src.utils.logger import logger

class Transcriber:
    def __init__(
        self,
        model_size: str = WHISPER_MODEL_SIZE,
        device: str = WHISPER_DEVICE,
        compute_type: str = WHISPER_COMPUTE_TYPE
    ):
        logger.info(f"Loading WhisperModel: {model_size} on {device} ({compute_type})...")
        self.model = WhisperModel(
            model_size_or_path=model_size,
            device=device,
            compute_type=compute_type
        )
        logger.info("WhisperModel loaded successfully.")

    def extract_audio(self, video_path: str, output_wav_path: Optional[str] = None) -> str:
        """Extracts 16kHz mono audio from video or converts audio using FFmpeg."""
        video_p = Path(video_path)
        if not output_wav_path:
            output_wav = video_p.parent / f"{video_p.stem}_16k.wav"
        else:
            output_wav = Path(output_wav_path)

        # Prevent input == output in-place collision
        if video_p.resolve() == output_wav.resolve():
            output_wav = video_p.parent / f"{video_p.stem}_converted_16k.wav"

        cmd = [
            "ffmpeg",
            "-y",
            "-i", str(video_p.resolve()),
            "-vn",
            "-acodec", "pcm_s16le",
            "-ar", "16000",
            "-ac", "1",
            str(output_wav.resolve())
        ]

        logger.info(f"Extracting 16kHz audio from {video_p.name} to {output_wav.name}...")
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if result.returncode != 0:
            logger.error(f"FFmpeg audio extraction failed: {result.stderr}")
            raise RuntimeError(f"FFmpeg audio extraction failed: {result.stderr}")

        return str(output_wav.resolve())

    def transcribe(self, video_path: str) -> Dict[str, Any]:
        """
        Transcribes video audio with word-level timestamps.
        Returns a dictionary with full text, segments, and all word items.
        """
        wav_path = self.extract_audio(video_path)

        try:
            logger.info("Starting GPU transcription with word_timestamps=True...")
            segments, info = self.model.transcribe(
                wav_path,
                beam_size=5,
                word_timestamps=True,
                vad_filter=True,
                vad_parameters=dict(min_silence_duration_ms=500),
            )

            segment_list = []
            all_words = []
            full_text_parts = []

            for seg in segments:
                words = []
                if seg.words:
                    for w in seg.words:
                        word_data = {
                            "word": w.word.strip(),
                            "start": round(w.start, 3),
                            "end": round(w.end, 3),
                            "probability": round(w.probability, 3),
                        }
                        words.append(word_data)
                        all_words.append(word_data)

                seg_dict = {
                    "start": round(seg.start, 3),
                    "end": round(seg.end, 3),
                    "text": seg.text.strip(),
                    "words": words,
                }
                segment_list.append(seg_dict)
                full_text_parts.append(seg.text.strip())

            full_text = " ".join(full_text_parts)
            logger.info(f"Transcription complete: {len(segment_list)} segments, {len(all_words)} words.")

            return {
                "language": info.language,
                "duration": round(info.duration, 2),
                "full_text": full_text,
                "segments": segment_list,
                "words": all_words,
            }
        finally:
            # Purge the temporary extracted wav file if distinct from source
            if wav_path != str(Path(video_path).resolve()) and os.path.exists(wav_path):
                try:
                    os.remove(wav_path)
                except Exception as e:
                    logger.warning(f"Could not remove temporary wav: {e}")
