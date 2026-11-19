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

    @staticmethod
    def is_gta6_title(title: str) -> bool:
        """Verifies that the video is GTA 6 / GTA VI, and not older GTA 5."""
        upper = title.upper()
        has_gta6 = any(k in upper for k in ["GTA 6", "GTA VI", "GTA6", "GRAND THEFT AUTO 6", "GRAND THEFT AUTO VI"])
        is_only_gta5 = ("GTA 5" in upper or "GTA V" in upper) and not has_gta6
        return has_gta6 and not is_only_gta5

    def discover_streams(
        self,
        query_or_urls: str,
        max_streams: int = 5,
        min_duration_sec: int = 1800,
        require_gta6: bool = True
    ) -> List[Dict[str, Any]]:
        """
        Discovers candidate streams from a search query, comma-separated URLs, or playlist.
        Filters for long streams (at least min_duration_sec, e.g. 30+ mins) and strictly
        enforces GTA 6 / GTA VI content when require_gta6 is True.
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
        search_count = max(10, max_streams * 4)
        search_target = f"ytsearch{search_count}:{search_query}"
        logger.info(f"Discovering candidate 30+ min GTA 6 streams for query: '{search_query}' (min {min_duration_sec/60:.0f}m)")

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
                    title = entry.get('title', '')
                    if not v_id or not title:
                        continue

                    # Strict GTA 6 Content Gate: Reject pure GTA 5 videos
                    if require_gta6 and not self.is_gta6_title(title):
                        continue

                    dur = entry.get('duration') or 0
                    # Filter for long-form streams (at least 30 minutes, or min_duration_sec)
                    if dur > 0 and dur < min_duration_sec:
                        continue

                    view_count = entry.get('view_count') or 0
                    candidates.append({
                        "id": v_id,
                        "title": title,
                        "url": entry.get('url') or f"https://www.youtube.com/watch?v={v_id}",
                        "duration": dur,
                        "uploader": entry.get('uploader') or entry.get('channel', 'Unknown Creator'),
                        "view_count": view_count
                    })

                # If no streams met min_duration, relax duration but keep GTA 6 filter
                if not candidates and entries:
                    logger.info("Relaxing duration filter for GTA 6 streams...")
                    for entry in entries:
                        if entry and entry.get('id'):
                            t = entry.get('title', '')
                            if require_gta6 and not self.is_gta6_title(t):
                                continue
                            candidates.append({
                                "id": entry.get('id'),
                                "title": t,
                                "url": f"https://www.youtube.com/watch?v={entry.get('id')}",
                                "duration": entry.get('duration', 0),
                                "uploader": entry.get('uploader', 'Unknown'),
                                "view_count": entry.get('view_count', 0)
                            })
                            if len(candidates) >= max_streams:
                                break

                # Prioritize highest viewed / high engagement streams
                candidates.sort(key=lambda x: x.get('view_count', 0), reverse=True)
                logger.info(f"Discovered {len(candidates)} candidate long-form streams.")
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

    def download_stream_segment(
        self,
        stream_url_or_id: str,
        max_duration_sec: int = 600,
        custom_offset_ratio: Optional[float] = None
    ) -> Dict[str, Any]:
        """
        Downloads a segment of a specific candidate stream into temp/.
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
        if custom_offset_ratio is not None and 0.0 < custom_offset_ratio < 0.95 and total_duration > 600:
            start_sec = int(total_duration * custom_offset_ratio)
            logger.info(f"Custom offset applied ({custom_offset_ratio*100:.0f}%): sampling from {start_sec/60:.1f}m to {(start_sec + max_duration_sec)/60:.1f}m...")
        elif total_duration > 1800:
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
            'external_downloader': 'ffmpeg',
            'external_downloader_args': {'ffmpeg_i': ['-ss', str(start_sec), '-t', str(max_duration_sec)]},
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
