"""Module: Video Ingestion via yt-dlp

Topic-agnostic, zero-cost video downloading engine.
Supports direct YouTube URLs (single or comma-separated) and dynamic search queries.
Performs intelligent stream-copy chunk sampling to bypass intro chatter without slow re-encoding.
"""

import os
import re
import subprocess
from pathlib import Path
from typing import Optional, List, Dict, Any
import yt_dlp

from src.utils.config import TEMP_DIR
from src.utils.logger import logger
from src.ingest.selector import FinetunedVideoSelector

class VideoDownloader:
    COPYRIGHT_RISK_TITLE_TERMS = (
        "official music video", "lyric video", "lyrics", "full movie",
        "movie scene", "official trailer", "teaser trailer", "soundtrack",
        "ost", "audio only", "album", "vevo", "remix"
    )
    COPYRIGHT_RISK_CHANNELS = ("vevo", "records", "music", "sony", "t-series", "warner", "universal")

    def __init__(self, temp_dir: Optional[Path] = None):
        self.temp_dir = Path(temp_dir) if temp_dir else TEMP_DIR
        self.temp_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _apply_yt_auth_opts(ydl_opts: Dict[str, Any]) -> Dict[str, Any]:
        """Adds optional cookies.txt and polite request pacing to reduce YouTube 429/bot blocks."""
        from src.utils.config import ROOT_DIR
        cookies_path = ROOT_DIR / "cookies.txt"
        if cookies_path.exists() and cookies_path.stat().st_size > 100:
            ydl_opts["cookiefile"] = str(cookies_path.resolve())
        ydl_opts.setdefault("sleep_interval_requests", 1.2)
        ydl_opts.setdefault("retries", 2)
        ydl_opts.setdefault("extractor_retries", 2)
        return ydl_opts

    @classmethod
    def _is_copyright_risk(cls, title: str, uploader: str = "") -> bool:
        """Filters out copyrighted music videos, movie clips, and official trailers."""
        t_low = (title or "").lower()
        u_low = (uploader or "").lower()
        if any(term in t_low for term in cls.COPYRIGHT_RISK_TITLE_TERMS):
            return True
        if any(ch in u_low for ch in cls.COPYRIGHT_RISK_CHANNELS):
            return True
        return False

    @staticmethod
    def extract_video_id(url_or_id: str) -> str:
        """Extracts standard 11-character YouTube video ID."""
        url_or_id = url_or_id.strip()
        if len(url_or_id) == 11 and re.match(r'^[a-zA-Z0-9_-]{11}$', url_or_id):
            return url_or_id
        match = re.search(r'(?:v=|\/|youtu\.be\/|embed\/)([a-zA-Z0-9_-]{11})', url_or_id)
        if match:
            return match.group(1)
        return url_or_id

    def discover_streams(
        self,
        query_or_urls: str,
        max_streams: int = 5,
        min_duration_sec: int = 600,
        max_duration_sec: int = 7200
    ) -> List[Dict[str, Any]]:
        """
        Discovers candidate streams from:
        1. Direct URLs (single or comma/space/newline separated)
        2. Dynamic YouTube search queries (English, Hindi, gaming, podcasts, IRL, etc.)
        Prioritizes high-engagement, long-form content.
        """
        query_or_urls = query_or_urls.strip()
        
        # Split by comma or newline if user entered multiple URLs/queries
        raw_items = [u.strip() for u in re.split(r'[,\n]+', query_or_urls) if u.strip()]
        
        # Check if direct YouTube URLs or video IDs were provided
        is_direct_url_batch = any(
            u.startswith("http://") or u.startswith("https://") or "youtube.com" in u or "youtu.be" in u
            for u in raw_items
        )

        candidates: List[Dict[str, Any]] = []

        if is_direct_url_batch:
            logger.info(f"Processing direct YouTube URL input ({len(raw_items)} target(s))...")
            ydl_opts = {
                'quiet': True,
                'skip_download': True,
                'no_warnings': True,
                'extract_flat': False,
                'nocheckcertificate': True,
            }
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                for item in raw_items[:max_streams]:
                    vid_id = self.extract_video_id(item)
                    url = item if item.startswith("http") else f"https://www.youtube.com/watch?v={vid_id}"
                    try:
                        info = ydl.extract_info(url, download=False)
                        candidates.append({
                            "id": info.get("id", vid_id),
                            "title": info.get("title", f"Video {vid_id}"),
                            "url": url,
                            "uploader": info.get("uploader", "Direct Input"),
                            "duration": info.get("duration", 0),
                            "view_count": info.get("view_count", 0)
                        })
                    except Exception as err:
                        logger.warning(f"Could not fetch metadata for direct URL {url}: {err}")
                        candidates.append({
                            "id": vid_id,
                            "title": f"Direct Video: {vid_id}",
                            "url": url,
                            "uploader": "Direct Input",
                            "duration": 0,
                            "view_count": 0
                        })
            return candidates

        # Otherwise, perform dynamic topic search
        search_query = query_or_urls.strip()
        search_count = max(10, max_streams * 4)
        search_target = f"ytsearch{search_count}:{search_query}"
        logger.info(f"Discovering candidate streams for dynamic query: '{search_query}' (target {max_streams} streams)")

        ydl_opts = {
            'quiet': True,
            'extract_flat': True,
            'skip_download': True,
            'no_warnings': True,
            'nocheckcertificate': True,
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

                    uploader = entry.get('uploader') or entry.get('channel', 'Unknown Creator')
                    if self._is_copyright_risk(title, uploader):
                        logger.debug(f"Skipping copyright-risk candidate: '{title}' ({uploader})")
                        continue

                    dur = entry.get('duration') or 0
                    # Filter for ideal videos/streams: 10m to 2h (avoid 10h unindexed livestreams & short copyrighted clips)
                    if dur > 0 and (dur < min_duration_sec or dur > max_duration_sec):
                        continue

                    view_count = entry.get('view_count') or 0
                    candidates.append({
                        "id": v_id,
                        "title": title,
                        "url": entry.get('url') or f"https://www.youtube.com/watch?v={v_id}",
                        "duration": dur,
                        "uploader": uploader,
                        "view_count": view_count
                    })

                # If no streams met min_duration, relax duration filter down to 5 mins (never below 300s to avoid music/trailers)
                if not candidates and entries:
                    logger.info("Relaxing minimum duration filter to >=5m safe long-form videos...")
                    for entry in entries:
                        if not entry or not entry.get('id'):
                            continue
                        t_str = entry.get('title', 'Unknown')
                        u_str = entry.get('uploader') or entry.get('channel', 'Unknown')
                        dur = entry.get('duration') or 0
                        if self._is_copyright_risk(t_str, u_str) or (dur > 0 and dur < 300):
                            continue
                        candidates.append({
                            "id": entry.get('id'),
                            "title": t_str,
                            "url": f"https://www.youtube.com/watch?v={entry.get('id')}",
                            "duration": dur,
                            "uploader": u_str,
                            "view_count": entry.get('view_count', 0)
                        })
                        if len(candidates) >= max_streams:
                            break

                logger.info(f"Discovered {len(candidates)} raw candidate streams for '{search_query}'.")

                # Apply Feedback-Tuned AI Video Selector & Quality Filter
                selector = FinetunedVideoSelector()
                ranked_candidates = selector.rank_and_filter(candidates, query=search_query, target_count=max_streams)
                return ranked_candidates
        except Exception as e:
            logger.error(f"Error discovering candidate streams: {e}")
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
        Downloads a segment of a candidate video into temp/.
        Intelligently samples from the middle (25-35% mark) of long streams
        to bypass streamer intro chit-chat, mic checks, and setup screens.
        Uses fast external ffmpeg stream-copy to finish in seconds without CPU re-encoding.
        """
        target = stream_url_or_id if stream_url_or_id.startswith("http") else f"https://www.youtube.com/watch?v={stream_url_or_id}"
        output_template = str(self.temp_dir / "raw_%(id)s.%(ext)s")

        # Extract duration & title metadata to calculate intelligent offset
        total_duration = 0
        meta_dict = {}
        try:
            with yt_dlp.YoutubeDL({'quiet': True, 'skip_download': True, 'no_warnings': True, 'nocheckcertificate': True}) as meta_ydl:
                meta = meta_ydl.extract_info(target, download=False)
                if meta:
                    total_duration = meta.get("duration", 0)
                    meta_dict = meta
        except Exception as e:
            logger.warning(f"Could not pre-fetch stream duration: {e}")

        # Intelligent Feedback-Tuned Action Sampling: Bypass intro talks, tutorials & setup screens
        start_sec, sample_reason = FinetunedVideoSelector.calculate_optimal_chunk_offset(
            meta_dict or {"duration": total_duration, "title": target}
        )
        if custom_offset_ratio is not None and 0.0 < custom_offset_ratio < 0.95 and total_duration > 600:
            start_sec = int(total_duration * custom_offset_ratio)
            sample_reason = f"Custom offset ({custom_offset_ratio*100:.0f}%)"

        logger.info(f"Stream sampling: {sample_reason} | [{start_sec}s -> {start_sec + max_duration_sec}s]...")

        end_sec = start_sec + max_duration_sec
        logger.info(f"Downloading stream segment for {target} [range {start_sec}s - {end_sec}s]...")

        def range_cb(info_dict, ydl):
            return [{'start_time': start_sec, 'end_time': end_sec}]

        ydl_opts = {
            'format': 'bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=1080]+bestaudio/best[height<=1080]/best',
            'outtmpl': output_template,
            'quiet': False,
            'no_warnings': False,
            'merge_output_format': 'mp4',
            'download_ranges': range_cb,
            'force_keyframes_at_cuts': False,
            'nocheckcertificate': True,
            'concurrent_fragment_downloads': 4,
            'external_downloader_args': {'ffmpeg_i': ['-tls_verify', '0']},
            'socket_timeout': 30,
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
                matched_files = list(self.temp_dir.glob(f"raw_{video_id}*.mp4"))
                if not matched_files:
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

    def download_stream_audio(
        self,
        stream_url_or_id: str,
        max_duration_sec: int = 240,
        start_sec: int = 0
    ) -> Dict[str, Any]:
        """
        Downloads a lightweight audio stream (e.g. 3-4 minutes m4a/opus, ~2-4MB)
        for fast, zero-GPU loudness analysis. Takes ~2-4 seconds.
        """
        target = stream_url_or_id if stream_url_or_id.startswith("http") else f"https://www.youtube.com/watch?v={stream_url_or_id}"
        video_id = self.extract_video_id(stream_url_or_id)
        output_template = str(self.temp_dir / f"audio_{video_id}.%(ext)s")

        logger.info(f"Fetching lightweight audio stream for: {video_id} [{start_sec}s -> {start_sec + max_duration_sec}s]...")

        def range_cb(info_dict, ydl):
            return [{'start_time': start_sec, 'end_time': start_sec + max_duration_sec}]

        ydl_opts = self._apply_yt_auth_opts({
            'format': '140/bestaudio[ext=m4a]/bestaudio/best[ext=mp4]/best',
            'outtmpl': output_template,
            'quiet': True,
            'no_warnings': True,
            'nocheckcertificate': True,
            'js_runtimes': {'node': {}},
            'download_ranges': range_cb if max_duration_sec > 0 else None,
            'force_keyframes_at_cuts': False,
            'concurrent_fragment_downloads': 4,
            'external_downloader_args': {'ffmpeg_i': ['-tls_verify', '0']},
            'socket_timeout': 30,
        })

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(target, download=True)
            title = info.get('title', f"Stream {video_id}")
            total_duration = info.get('duration', 0)

            # Match output file
            matched = list(self.temp_dir.glob(f"audio_{video_id}.*"))
            if not matched:
                raise FileNotFoundError(f"Audio file not found after download for {video_id}")

            audio_file = matched[0]
            logger.info(f"Successfully downloaded audio stream: '{title}' ({audio_file.stat().st_size / (1024*1024):.1f} MB)")

            return {
                "id": video_id,
                "title": title,
                "file_path": str(audio_file.resolve()),
                "duration": total_duration,
                "start_offset": start_sec,
                "uploader": info.get("uploader", "Unknown")
            }

    @staticmethod
    def extract_audio_window(
        source_audio_path: str,
        start_sec: float,
        end_sec: float,
        output_path: str
    ) -> str:
        """
        Fast clean cut & conversion of candidate window to 16kHz mono WAV for Whisper.
        Takes < 0.2s on CPU.
        """
        duration = max(1.0, end_sec - start_sec)
        cmd = [
            "ffmpeg",
            "-y",
            "-ss", str(start_sec),
            "-t", str(duration),
            "-i", source_audio_path,
            "-vn",
            "-acodec", "pcm_s16le",
            "-ar", "16000",
            "-ac", "1",
            output_path
        ]
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        if res.returncode != 0:
            logger.warning(f"Audio extraction fallback: {res.stderr[-200:] if res.stderr else 'error'}")
        return output_path

    def download_targeted_video_slice(
        self,
        stream_url_or_id: str,
        start_sec: float,
        end_sec: float,
        buffer_pad_sec: float = 1.0
    ) -> Dict[str, Any]:
        """
        Downloads ONLY the exact 30-50s highlight video in 1080p using yt-dlp download_ranges.
        Downloads in 2-4 seconds (~15MB), eliminating heavy 10-minute video downloads.
        """
        target = stream_url_or_id if stream_url_or_id.startswith("http") else f"https://www.youtube.com/watch?v={stream_url_or_id}"
        video_id = self.extract_video_id(stream_url_or_id)
        
        # Add 1s padding on each side to avoid black frames or cut-off speech
        fetch_start = max(0.0, start_sec - buffer_pad_sec)
        fetch_end = end_sec + buffer_pad_sec
        
        output_template = str(self.temp_dir / f"slice_{video_id}_{int(fetch_start)}_{int(fetch_end)}.%(ext)s")
        logger.info(f"Laser Video Fetch: Downloading exact slice [{fetch_start:.1f}s -> {fetch_end:.1f}s] in 1080p...")

        def range_cb(info_dict, ydl):
            return [{'start_time': fetch_start, 'end_time': fetch_end}]

        ydl_opts = {
            'format': 'bestvideo[height<=1080][protocol^=http][protocol!=m3u8_native]+bestaudio[protocol^=http][protocol!=m3u8_native]/bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=1080]+bestaudio/best[height<=1080]/best',
            'outtmpl': output_template,
            'quiet': True,
            'no_warnings': True,
            'merge_output_format': 'mp4',
            'js_runtimes': {'node': {}},
            'download_ranges': range_cb,
            'force_keyframes_at_cuts': False,
            'nocheckcertificate': True,
            'concurrent_fragment_downloads': 4,
            'external_downloader_args': {
                'ffmpeg_i': ['-tls_verify', '0'],
                'ffmpeg_i1': ['-tls_verify', '0'],
                'ffmpeg_i2': ['-tls_verify', '0'],
            },
            'socket_timeout': 30,
        }

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(target, download=True)
            matched = list(self.temp_dir.glob(f"slice_{video_id}_{int(fetch_start)}_{int(fetch_end)}*.mp4"))
            if not matched:
                matched = list(self.temp_dir.glob(f"slice_{video_id}_{int(fetch_start)}_{int(fetch_end)}*.*"))
            
            if not matched:
                raise FileNotFoundError(f"Targeted video slice not found for {video_id}")

            slice_file = matched[0]
            logger.info(f"Targeted slice ready: {slice_file.name} ({slice_file.stat().st_size / (1024*1024):.1f} MB)")

            return {
                "id": video_id,
                "file_path": str(slice_file.resolve()),
                "fetch_start": fetch_start,
                "fetch_end": fetch_end,
                "offset_applied": fetch_start
            }

    def search_and_download(self, query_or_url: str, max_duration_sec: int = 600) -> Dict[str, Any]:
        """
        Download a video or search top result, downloading up to max_duration_sec.
        """
        candidates = self.discover_streams(query_or_url, max_streams=1)
        if not candidates:
            raise RuntimeError(f"No candidate streams found for query: {query_or_url}")
        
        target = candidates[0]["url"]
        return self.download_stream_segment(target, max_duration_sec=max_duration_sec)
