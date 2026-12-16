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

    def transcribe_full_source_resumable(
        self,
        media_path: str,
        source_id: str,
        store: Any,
        chunk_sec: float = 300.0,
    ) -> Dict[str, Any]:
        """Resumable chunked Whisper transcription across a complete authorized source."""
        src = store.get_source(source_id)
        if src and src.get("stage_status") in ("TRANSCRIBED", "INDEXED", "AUDIO_ANALYZED", "CANDIDATES_RANKED"):
            logger.info(f"[SharedTranscriber] Reusing cached transcript for {source_id}.")
            segs = store.get_transcript_segments(source_id)
            return {"source_id": source_id, "cached": True, "segments": segs}

        wav_path = self.extract_audio(media_path)
        try:
            import wave
            with wave.open(wav_path, "rb") as wf:
                total_dur = wf.getnframes() / float(wf.getframerate() or 16000)

            start_chunk = int(src.get("last_chunk_index", -1)) + 1 if src else 0
            num_chunks = max(1, int((total_dur + chunk_sec - 1) // chunk_sec))

            for idx in range(start_chunk, num_chunks):
                offset = idx * chunk_sec
                chunk_wav = Path(TEMP_DIR) / f"{source_id}_chunk_{idx}.wav"
                cmd = [
                    "ffmpeg", "-y", "-ss", str(offset), "-t", str(chunk_sec),
                    "-i", wav_path, "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1",
                    str(chunk_wav),
                ]
                subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
                try:
                    segments, info = self.model.transcribe(
                        str(chunk_wav),
                        beam_size=5,
                        word_timestamps=True,
                        vad_filter=True,
                        vad_parameters=dict(min_silence_duration_ms=500),
                    )
                    chunk_segs = []
                    for seg in segments:
                        words = [
                            {
                                "word": w.word.strip(),
                                "start": round(w.start + offset, 3),
                                "end": round(w.end + offset, 3),
                                "probability": round(w.probability, 3),
                            }
                            for w in (seg.words or [])
                        ]
                        chunk_segs.append({
                            "start": round(seg.start + offset, 3),
                            "end": round(seg.end + offset, 3),
                            "language": info.language,
                            "text": seg.text.strip(),
                            "words": words,
                        })
                    store.save_transcript_chunk_segments(source_id, idx, chunk_segs, language=info.language)
                finally:
                    if chunk_wav.exists():
                        chunk_wav.unlink(missing_ok=True)

            fin = store.finalize_transcript(source_id)
            return {"source_id": source_id, "cached": False, "segments": store.get_transcript_segments(source_id), **fin}
        finally:
            if wav_path != str(Path(media_path).resolve()) and os.path.exists(wav_path):
                try:
                    os.remove(wav_path)
                except Exception:
                    pass
