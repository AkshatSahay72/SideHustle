"""Module: Video Formatting and Rendering via FFmpeg

Cuts clip, crops 16:9 to vertical 9:16 (1080x1920), burns Hormozi ASS subtitles,
and encodes using hardware acceleration (NVENC) or CPU fallback.
"""

import os
import subprocess
from pathlib import Path
from typing import Optional, Dict, Any
from src.utils.config import OUTPUT_DIR
from src.utils.logger import logger

class VideoRenderer:
    def __init__(self, output_dir: Optional[Path] = None):
        self.output_dir = Path(output_dir) if output_dir else OUTPUT_DIR
        self.output_dir.mkdir(parents=True, exist_ok=True)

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
        use_gpu: bool = True
    ) -> str:
        """
        Renders the final vertical video with burned-in animated subtitles.
        """
        raw_p = Path(raw_video_path)
        ass_p = Path(ass_subtitle_path)
        out_p = self.output_dir / output_filename

        escaped_ass = self.escape_ffmpeg_path(ass_p)
        video_filter = f"crop=ih*9/16:ih,scale=1080:1920,ass='{escaped_ass}'"

        # Determine video encoder (try h264_nvenc first for speed on RTX 3050)
        vcodec = "h264_nvenc" if use_gpu else "libx264"

        cmd = [
            "ffmpeg",
            "-y",
            "-ss", str(clip_start),
            "-to", str(clip_end),
            "-i", str(raw_p.resolve()),
            "-vf", video_filter,
            "-c:v", vcodec,
            "-preset", "p4" if vcodec == "h264_nvenc" else "fast",
            "-b:v", "6M",
            "-c:a", "aac",
            "-b:a", "192k",
            "-movflags", "+faststart",
            str(out_p.resolve())
        ]

        logger.info(f"Rendering vertical video using {vcodec} to: {out_p.name}...")
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        if result.returncode != 0:
            if vcodec == "h264_nvenc":
                logger.warning(f"NVENC render failed ({result.stderr}). Retrying with libx264 CPU fallback...")
                cmd[cmd.index("h264_nvenc")] = "libx264"
                cmd[cmd.index("-preset")] = "-preset"
                cmd[cmd.index("-preset") + 1] = "fast"
                result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

            if result.returncode != 0:
                logger.error(f"FFmpeg rendering failed: {result.stderr}")
                raise RuntimeError(f"FFmpeg rendering failed: {result.stderr}")

        logger.info(f"Successfully rendered vertical short: {out_p.resolve()}")
        return str(out_p.resolve())
