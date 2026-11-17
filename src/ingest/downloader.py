"""Module: Video Ingestion via yt-dlp

Downloads GTA 6 streams or user-specified search queries in 10-minute segments.
"""

import os
import subprocess
from pathlib import Path
from typing import Optional, List, Dict, Any
import yt_dlp

from src.utils.config import TEMP_DIR
from src.utils.logger import logger

class VideoDownloader:
    def __init__(self, temp_dir: Optional[Path] = None):
        self.temp_dir = Path(temp_dir) if temp_dir else TEMP_DIR
        self.temp_dir.mkdir(parents=True, exist_ok=True)

    def search_and_download(self, query_or_url: str, max_duration_sec: int = 600) -> Dict[str, Any]:
        """
        Download a video or search top result, downloading up to max_duration_sec
        to prevent VRAM overflow.
        """
        is_url = query_or_url.startswith("http://") or query_or_url.startswith("https://")
        search_target = query_or_url if is_url else f"ytsearch1:{query_or_url}"

        output_template = str(self.temp_dir / "raw_%(id)s.%(ext)s")

        logger.info(f"Initiating ingestion for target: {query_or_url}")

        ydl_opts = {
            'format': 'bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[height<=1080][ext=mp4]/best',
            'outtmpl': output_template,
            'quiet': False,
            'no_warnings': False,
            'merge_output_format': 'mp4',
            # Limit download duration using post-processor or download sections if possible
            'download_ranges': yt_dlp.utils.download_range_func(None, [(0, max_duration_sec)]),
            'force_keyframes_at_cuts': True,
        }

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(search_target, download=True)
            if 'entries' in info and info['entries']:
                video_info = info['entries'][0]
            else:
                video_info = info

            video_id = video_info.get('id', 'unknown')
            title = video_info.get('title', 'Unknown Title')
            
            # Find the downloaded file
            expected_file = self.temp_dir / f"raw_{video_id}.mp4"
            if not expected_file.exists():
                # Check if file has another extension
                matched_files = list(self.temp_dir.glob(f"raw_{video_id}.*"))
                if matched_files:
                    expected_file = matched_files[0]
                else:
                    raise FileNotFoundError(f"Downloaded video file not found for ID: {video_id}")

            logger.info(f"Successfully downloaded stream chunk: '{title}' ({expected_file})")

            return {
                "id": video_id,
                "title": title,
                "file_path": str(expected_file.resolve()),
                "duration": video_info.get("duration", 0),
                "uploader": video_info.get("uploader", "Unknown"),
            }
