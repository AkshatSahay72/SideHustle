"""Module: Video Formatting and Rendering via FFmpeg

Cuts clip, crops 16:9 to vertical 9:16 (1080x1920), burns Hormozi ASS subtitles,
and encodes using high-efficiency multi-threaded CPU/GPU pipelines.
"""

import os
import subprocess
from pathlib import Path
from typing import Optional, Dict, Any, List
import numpy as np
from src.utils.config import OUTPUT_DIR
from src.utils.logger import logger

class VideoRenderer:
    _nvenc_supported: Optional[bool] = None

    def __init__(self, output_dir: Optional[Path] = None):
        self.output_dir = Path(output_dir) if output_dir else OUTPUT_DIR
        self.output_dir.mkdir(parents=True, exist_ok=True)

    @classmethod
    def check_nvenc_support(cls) -> bool:
        """Checks whether h264_nvenc is supported by current NVIDIA driver."""
        if cls._nvenc_supported is not None:
            return cls._nvenc_supported
        try:
            res = subprocess.run(
                ["ffmpeg", "-f", "lavfi", "-i", "nullsrc=s=256x256:d=0.1", "-c:v", "h264_nvenc", "-f", "null", "-"],
                capture_output=True,
                text=True,
                timeout=5
            )
            cls._nvenc_supported = (res.returncode == 0)
        except Exception:
            cls._nvenc_supported = False
        return cls._nvenc_supported

    def escape_ffmpeg_path(self, path: Path) -> str:
        """Escapes Windows path for FFmpeg filter argument."""
        # Convert to POSIX format, escape colon after drive letter: C:/path -> C\:/path
        posix = path.resolve().as_posix()
        return posix.replace(":", r"\:")

    @staticmethod
    def detect_audio_punch_peaks(
        raw_video_path: str,
        clip_start: float,
        clip_end: float,
        max_peaks: int = 3,
        min_spacing_sec: float = 5.0,
    ) -> List[float]:
        """Detects high-energy audio moments inside [clip_start, clip_end] for punch-in zoom cuts.
        Streams 16kHz mono PCM from FFmpeg stdout (zero temp files, deterministic CPU/NumPy).
        """
        dur = float(clip_end) - float(clip_start)
        if dur < 8.0 or not Path(raw_video_path).exists():
            return []
        try:
            cmd = [
                "ffmpeg", "-v", "quiet",
                "-ss", str(clip_start),
                "-to", str(clip_end),
                "-i", str(Path(raw_video_path).resolve()),
                "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "pipe:1",
            ]
            res = subprocess.run(cmd, capture_output=True, timeout=20)
            if res.returncode != 0 or not res.stdout:
                return []
            samples = np.frombuffer(res.stdout, dtype=np.int16).astype(np.float32) / 32768.0
            win = 4000  # 0.25s windows at 16kHz
            n_wins = len(samples) // win
            if n_wins < 20:
                return []
            rms = np.sqrt(np.mean(samples[: n_wins * win].reshape(n_wins, win) ** 2, axis=1))
            mean_r = float(np.mean(rms))
            std_r = float(np.std(rms))
            if std_r <= 1e-4:
                return []
            thresh = mean_r + 1.1 * std_r
            # Ignore first 2.0s and last 1.5s so opening hook and ending stay clean
            valid = [
                (i * 0.25, float(rms[i]))
                for i in range(n_wins)
                if 2.0 <= i * 0.25 <= (dur - 1.5) and rms[i] >= thresh
            ]
            valid.sort(key=lambda x: x[1], reverse=True)
            chosen: List[float] = []
            for t_sec, _ in valid:
                if all(abs(t_sec - p) >= min_spacing_sec for p in chosen):
                    chosen.append(round(t_sec, 2))
                if len(chosen) >= max_peaks:
                    break
            chosen.sort()
            return chosen
        except Exception as e:
            logger.debug(f"Audio punch-peak scan skipped: {e}")
            return []

    @staticmethod
    def build_zoom_crop_filter(punch_peaks: Optional[List[float]] = None, punch_amount: float = 0.12, hold_sec: float = 1.8) -> str:
        """Builds an FFmpeg crop expression combining smooth 1.0->1.06x push-in with punch-in peak zooms."""
        terms = ["1", "0.06*min(t/35\\,1)"]
        for pk in (punch_peaks or [])[:3]:
            p0 = round(float(pk), 2)
            p1 = round(float(pk) + hold_sec, 2)
            terms.append(f"{punch_amount}*between(t\\,{p0}\\,{p1})")
        z_expr = "+".join(terms)
        return f"crop=w='trunc(iw/({z_expr})/2)*2':h='trunc(ih/({z_expr})/2)*2':x='(iw-ow)/2':y='(ih-oh)/2'"

    def render_vertical_short(
        self,
        raw_video_path: str,
        clip_start: float,
        clip_end: float,
        ass_subtitle_path: Optional[str],
        output_filename: str,
        use_gpu: bool = False,
        framing_mode: str = "center",
        use_punch_zoom: bool = True,
        punch_peaks: Optional[List[float]] = None,
    ) -> str:
        """
        Renders the vertical video with optional burned-in animated subtitles.
        Pass ass_subtitle_path=None to render a clean video first (e.g. before
        voiceover mixing and final-audio caption alignment).
        framing_mode:
          - 'center': standard 9:16 center crop (ideal for gaming/streams)
          - 'cinema_blur': preserves full 16:9 widescreen frame centered over a blurred
                           darkened background so actor/speaker faces are never cropped off.
        """
        raw_p = Path(raw_video_path)
        out_p = self.output_dir / output_filename

        ass_filter_suffix = ""
        if ass_subtitle_path:
            escaped_ass = self.escape_ffmpeg_path(Path(ass_subtitle_path))
            ass_filter_suffix = f",ass='{escaped_ass}'"

        # Dynamic zoom: smooth 1.0x -> 1.06x push-in + instant +0.12x punch-in zooms on audio reaction peaks
        peaks = punch_peaks
        if peaks is None and use_punch_zoom:
            peaks = self.detect_audio_punch_peaks(raw_video_path, clip_start, clip_end, max_peaks=3)
            if peaks:
                logger.info(f"Audio punch-in zoom cuts armed at: {[f'{p:.1f}s' for p in peaks]}")
        push_in = self.build_zoom_crop_filter(peaks if use_punch_zoom else [])
        if framing_mode == "cinema_blur":
            video_filter = (
                "split=2[bg][fg];"
                "[bg]scale=1080:1920:force_original_aspect_ratio=increase,"
                "crop=1080:1920,boxblur=22:2,eq=brightness=-0.18[bgblur];"
                f"[fg]{push_in},scale=1080:-2:force_original_aspect_ratio=decrease[fgscaled];"
                f"[bgblur][fgscaled]overlay=(W-w)/2:(H-h)/2{ass_filter_suffix}"
            )
        else:
            video_filter = f"crop=ih*9/16:ih,{push_in},scale=1080:1920{ass_filter_suffix}"

        # Determine video encoder cleanly
        can_use_nvenc = use_gpu and self.check_nvenc_support()
        vcodec = "h264_nvenc" if can_use_nvenc else "libx264"

        cmd = [
            "ffmpeg",
            "-y",
            "-ss", str(clip_start),
            "-to", str(clip_end),
            "-i", str(raw_p.resolve()),
            "-vf", video_filter,
            "-c:v", vcodec,
            "-preset", "p4" if vcodec == "h264_nvenc" else "veryfast",
            "-crf", "22",
            "-threads", "0",
            # Preserve natural viral dynamic range with a -1.5 dB true-peak limiter (from 43-clip Shorts study)
            "-af", "alimiter=limit=0.84:attack=5:release=50",
            "-c:a", "aac",
            "-b:a", "192k",
            "-movflags", "+faststart",
            str(out_p.resolve())
        ]

        logger.info(f"Rendering vertical video using {vcodec} to: {out_p.name}...")
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        if result.returncode != 0 and vcodec == "h264_nvenc":
            logger.warning("NVENC render failed. Retrying with libx264 CPU fallback...")
            cmd[cmd.index("h264_nvenc")] = "libx264"
            cmd[cmd.index("-preset") + 1] = "veryfast"
            result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        if result.returncode != 0:
            logger.error(f"FFmpeg rendering failed: {result.stderr}")
            raise RuntimeError(f"FFmpeg rendering failed: {result.stderr}")

        logger.info(f"Successfully rendered vertical short: {out_p.resolve()}")
        return str(out_p.resolve())

    def burn_subtitles(
        self,
        video_path: str,
        ass_subtitle_path: str,
        output_filename: str,
        use_gpu: bool = False,
    ) -> str:
        """Burns an .ass subtitle file onto an already-rendered & voiced video while copying audio."""
        v_in = Path(video_path)
        ass_p = Path(ass_subtitle_path)
        out_p = self.output_dir / output_filename
        escaped_ass = self.escape_ffmpeg_path(ass_p)

        can_use_nvenc = use_gpu and self.check_nvenc_support()
        vcodec = "h264_nvenc" if can_use_nvenc else "libx264"

        cmd = [
            "ffmpeg",
            "-y",
            "-i", str(v_in.resolve()),
            "-vf", f"ass='{escaped_ass}'",
            "-c:v", vcodec,
            "-preset", "p4" if vcodec == "h264_nvenc" else "veryfast",
            "-crf", "22",
            "-threads", "0",
            "-c:a", "copy",
            "-movflags", "+faststart",
            str(out_p.resolve()),
        ]

        logger.info(f"Burning final-audio synchronized ASS subtitles into {out_p.name} using {vcodec}...")
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if result.returncode != 0 and vcodec == "h264_nvenc":
            logger.warning("NVENC subtitle burn failed. Retrying with libx264 CPU fallback...")
            cmd[cmd.index("h264_nvenc")] = "libx264"
            cmd[cmd.index("-preset") + 1] = "veryfast"
            result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        if result.returncode != 0:
            logger.error(f"FFmpeg subtitle burn failed: {result.stderr}")
            raise RuntimeError(f"FFmpeg subtitle burn failed: {result.stderr}")

        return str(out_p.resolve())
