"""Module: YouTube Most Replayed Heatmap Extractor

Fetches YouTube's crowd-sourced 'Most Replayed' retention heatmap data
directly via player metadata without downloading any media.
Locates peak retention timestamps where thousands of viewers rewound or rewatched.
"""

import json
import re
from typing import Optional, List, Dict, Any
import yt_dlp
from src.utils.logger import logger

class HeatmapExtractor:
    """Extracts crowd-sourced heatmap peaks from YouTube videos/streams."""

    @staticmethod
    def extract_video_id(url_or_id: str) -> str:
        url_or_id = url_or_id.strip()
        if len(url_or_id) == 11 and re.match(r'^[a-zA-Z0-9_-]{11}$', url_or_id):
            return url_or_id
        match = re.search(r'(?:v=|\/|youtu\.be\/|embed\/)([a-zA-Z0-9_-]{11})', url_or_id)
        if match:
            return match.group(1)
        return url_or_id

    @classmethod
    def fetch_heatmap_peaks(
        cls,
        url_or_id: str,
        min_intensity: float = 0.55,
        min_peak_distance_sec: float = 60.0,
        max_peaks: int = 5
    ) -> Optional[List[Dict[str, Any]]]:
        """
        Extracts peak timestamps from YouTube's 'Most Replayed' heatmap graph.
        Returns a sorted list of peak dictionaries, or None if no heatmap is available.
        Each item: {"timestamp": float, "intensity": float, "source": "heatmap"}
        """
        video_id = cls.extract_video_id(url_or_id)
        target_url = f"https://www.youtube.com/watch?v={video_id}"

        ydl_opts = {
            'quiet': True,
            'skip_download': True,
            'no_warnings': True,
            'nocheckcertificate': True,
            'extract_flat': False
        }

        raw_markers = []

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(target_url, download=False)
                if not info:
                    return None

                # Check if heatmap is exposed in info dict directly
                heatmap = info.get("heatmap")
                if heatmap and isinstance(heatmap, list):
                    raw_markers = heatmap
                else:
                    # In newer yt-dlp versions or raw player responses, check markers
                    markers = info.get("markers") or info.get("heat_markers")
                    if markers and isinstance(markers, list):
                        raw_markers = markers

        except Exception as e:
            logger.warning(f"Could not extract heatmap for {video_id}: {e}")
            return None

        if not raw_markers:
            logger.info(f"No YouTube heatmap found for {video_id} (stream may be too new or below view threshold).")
            return None

        # Parse normalized intensity points
        # Structure typically: [{'start_time': float, 'end_time': float, 'value': float (0..1)}, ...]
        points = []
        for m in raw_markers:
            start_t = m.get("start_time", m.get("start", 0.0))
            end_t = m.get("end_time", m.get("end", start_t + 15.0))
            mid_t = (start_t + end_t) / 2.0
            val = float(m.get("value", m.get("intensity", 0.0)))
            points.append((mid_t, val))

        if not points:
            return None

        # Sort points by timestamp
        points.sort(key=lambda x: x[0])

        # Detect local maxima
        peaks = []
        for i in range(len(points)):
            t, val = points[i]
            if val < min_intensity:
                continue

            # Check if local maximum compared to immediate neighbors
            prev_val = points[i - 1][1] if i > 0 else 0.0
            next_val = points[i + 1][1] if i < len(points) - 1 else 0.0

            if val >= prev_val and val >= next_val:
                peaks.append({"timestamp": round(t, 1), "intensity": round(val, 3), "source": "heatmap"})

        # If no strict local maxima exceeded threshold, pick top points by intensity
        if not peaks:
            sorted_by_val = sorted(points, key=lambda x: x[1], reverse=True)
            for t, val in sorted_by_val[:max_peaks]:
                if val >= 0.40:
                    peaks.append({"timestamp": round(t, 1), "intensity": round(val, 3), "source": "heatmap"})

        # Apply Non-Maximum Suppression (NMS) to space out peaks
        peaks.sort(key=lambda x: x["intensity"], reverse=True)
        selected_peaks = []
        for cand in peaks:
            c_time = cand["timestamp"]
            if all(abs(c_time - p["timestamp"]) >= min_peak_distance_sec for p in selected_peaks):
                selected_peaks.append(cand)
                if len(selected_peaks) >= max_peaks:
                    break

        # Re-sort chronologically for orderly pipeline evaluation
        selected_peaks.sort(key=lambda x: x["timestamp"])

        if selected_peaks:
            peak_summaries = [f"{int(p['timestamp']//60)}m{int(p['timestamp']%60)}s ({int(p['intensity']*100)}%)" for p in selected_peaks]
            logger.info(f"Identified {len(selected_peaks)} crowd-verified heatmap peak(s) for {video_id}: {peak_summaries}")
            return selected_peaks

        return None
