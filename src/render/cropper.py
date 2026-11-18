"""Module: Video Formatting and Rendering via FFmpeg

Cuts clip, crops 16:9 to vertical 9:16 (1080x1920), burns Hormozi ASS subtitles,
and encodes using high-efficiency multi-threaded CPU/GPU pipelines.
"""

import os
import subprocess
from pathlib import Path
from typing import Optional, Dict, Any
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

    def render_vertical_short(
        self,
        raw_video_path: str,
        clip_start: float,
        clip_end: float,
        ass_subtitle_path: str,
        output_filename: str,
        use_gpu: bool = False
    ) -> str:
        """
        Renders the final vertical video with burned-in animated subtitles.
        """
        raw_p = Path(raw_video_path)
        ass_p = Path(ass_subtitle_path)
        out_p = self.output_dir / output_filename

        escaped_ass = self.escape_ffmpeg_path(ass_p)
        video_filter = f"crop=ih*9/16:ih,scale=1080:1920,ass='{escaped_ass}'"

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
