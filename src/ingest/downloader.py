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

    def discover_streams(self, query_or_urls: str, max_streams: int = 5) -> List[Dict[str, Any]]:
        """
        Discovers candidate streams from a search query, comma-separated URLs, or playlist.
        Uses flat extraction so metadata is gathered rapidly without downloading full videos.
        """
        raw_items = [u.strip() for u in query_or_urls.split(",") if u.strip()]
        candidates = []

        # Case 1: Direct URLs provided
        if all(u.startswith("http://") or u.startswith("https://") or len(u) == 11 for u in raw_items):
            for item in raw_items[:max_streams]:
                url = item if item.startswith("http") else f"https://www.youtube.com/watch?v={item}"
                candidates.append({
                    "id": item.split("v=")[-1] if "v=" in item else item,
                    "title": f"Target Video: {item}",
                    "url": url,
                    "uploader": "Direct Target",
                    "duration": 0
                })
            return candidates

        # Case 2: YouTube Search Query
        search_query = query_or_urls.strip()
        search_target = f"ytsearch{max_streams}:{search_query}"
        logger.info(f"Discovering up to {max_streams} candidate streams for query: '{search_query}'")

        ydl_opts = {
            'quiet': True,
            'extract_flat': True,
            'skip_download': True,
            'no_warnings': True,
        }

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(search_target, download=False)
                entries = info.get('entries', []) if info else []

                for entry in entries:
                    if not entry:
                        continue
                    v_id = entry.get('id')
                    if not v_id:
                        continue
                    view_count = entry.get('view_count') or 0
                    candidates.append({
                        "id": v_id,
                        "title": entry.get('title', 'Unknown Stream Title'),
                        "url": entry.get('url') or f"https://www.youtube.com/watch?v={v_id}",
                        "duration": entry.get('duration', 0),
                        "uploader": entry.get('uploader') or entry.get('channel', 'Unknown Creator'),
                        "view_count": view_count
                    })

                # Prioritize highest viewed / high engagement streams
                candidates.sort(key=lambda x: x.get('view_count', 0), reverse=True)
                logger.info(f"Discovered {len(candidates)} candidate streams (sorted by engagement/views).")
                return candidates[:max_streams]
        except Exception as e:
            logger.error(f"Error discovering candidate streams: {e}")
            # Fallback to single target
            return [{
                "id": "single",
                "title": search_query,
                "url": search_query,
                "duration": 0,
                "uploader": "Unknown"
            }]

    def download_stream_segment(self, stream_url_or_id: str, max_duration_sec: int = 600) -> Dict[str, Any]:
        """
        Downloads a 10-minute segment of a specific candidate stream into temp/.
        Intelligently samples from the middle/meat of the stream to bypass
        intro talk, mic checks, and streamer chit-chat.
        """
        target = stream_url_or_id if stream_url_or_id.startswith("http") else f"https://www.youtube.com/watch?v={stream_url_or_id}"
        output_template = str(self.temp_dir / "raw_%(id)s.%(ext)s")

        # First extract duration metadata to calculate middle offset
        total_duration = 0
        try:
            with yt_dlp.YoutubeDL({'quiet': True, 'skip_download': True, 'no_warnings': True}) as meta_ydl:
                meta = meta_ydl.extract_info(target, download=False)
                total_duration = meta.get("duration", 0) if meta else 0
        except Exception as e:
            logger.warning(f"Could not pre-fetch stream duration: {e}")

        # Intelligent Middle-Sampling: Skip streamer intro talks & chatting
        if total_duration > 1800:
            # Long streams (>30 mins): sample around the 30% mark for pure gameplay
            start_sec = int(total_duration * 0.30)
            logger.info(f"Stream duration is {total_duration/60:.1f}m. Bypassing intro; sampling middle gameplay from {start_sec/60:.1f}m to {(start_sec + max_duration_sec)/60:.1f}m...")
        elif total_duration > 600:
            # Medium streams (10-30 mins): skip first 3.5 minutes
            start_sec = 210
            logger.info(f"Stream duration is {total_duration/60:.1f}m. Skipping intro chatter; sampling from {start_sec}s...")
        else:
            start_sec = 0

        end_sec = start_sec + max_duration_sec
        logger.info(f"Downloading stream segment for: {target} [range {start_sec}s - {end_sec}s]...")

        ydl_opts = {
            'format': 'bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[height<=1080][ext=mp4]/best',
            'outtmpl': output_template,
            'quiet': False,
            'no_warnings': False,
            'merge_output_format': 'mp4',
            'download_ranges': yt_dlp.utils.download_range_func(None, [(start_sec, end_sec)]),
            'force_keyframes_at_cuts': True,
        }

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(target, download=True)
            if 'entries' in info and info['entries']:
                video_info = info['entries'][0]
            else:
                video_info = info

            video_id = video_info.get('id', 'unknown')
            title = video_info.get('title', 'Unknown Title')

            expected_file = self.temp_dir / f"raw_{video_id}.mp4"
            if not expected_file.exists():
                matched_files = list(self.temp_dir.glob(f"raw_{video_id}.*"))
                if matched_files:
                    expected_file = matched_files[0]
                else:
                    raise FileNotFoundError(f"Downloaded video file not found for ID: {video_id}")

            logger.info(f"Successfully downloaded stream chunk: '{title}' ({expected_file.name})")

            return {
                "id": video_id,
                "title": title,
                "file_path": str(expected_file.resolve()),
                "duration": video_info.get("duration", 0),
                "uploader": video_info.get("uploader", "Unknown"),
            }

    def search_and_download(self, query_or_url: str, max_duration_sec: int = 600) -> Dict[str, Any]:
        """
        Download a video or search top result, downloading up to max_duration_sec
        to prevent VRAM overflow.
        """
        candidates = self.discover_streams(query_or_url, max_streams=1)
        if not candidates:
            raise RuntimeError(f"No candidate streams found for query: {query_or_url}")
        
        target = candidates[0]["url"]
        return self.download_stream_segment(target, max_duration_sec=max_duration_sec)
