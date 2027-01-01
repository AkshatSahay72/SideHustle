"""SideHustle - Master AutoClipper Agent Pipeline

Orchestrates Steps 1 through 6:
1. Ingest (yt-dlp)
2. Local GPU Transcription (faster-whisper)
3. Highlight Detection (Gemini API)
4. Animated Hormozi Subtitles (.ass)
5. Video Formatting & Crop (FFmpeg)
6. Headless Multi-Platform Upload (Playwright)
"""

import os
import sys
import re
import json
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional, Dict, Any, Generator

from src.utils.config import (
    TEMP_DIR,
    OUTPUT_DIR,
    LOGS_DIR,
    TARGET_SEARCH_QUERY,
    CHUNK_DURATION_SECONDS,
    GEMINI_API_KEY
)
from src.utils.logger import logger
from src.ingest.downloader import VideoDownloader
from src.ingest.heatmap import HeatmapExtractor
from src.ingest.audio_scanner import AudioLoudnessScanner
from src.ingest.podcast_scanner import PodcastPeakScanner, is_podcast_content
from src.transcribe.transcriber import Transcriber
from src.highlight.detector import HighlightDetector
from src.subtitles.generator import SubtitleGenerator
from src.render.cropper import VideoRenderer
from src.upload.uploader import PlatformUploader
from src.utils.file_cleanup import prune_clip_from_ratings, purge_zero_byte_mp4s

DEFAULT_FALLBACK_QUERIES = [
    "Lex Fridman podcast deep insights full episode",
    "Diary of a CEO most powerful interview moments",
    "Linus Tech Tips WAN show funny tech moments",
    "Robert Downey Jr emotional interview Marvel Avengers full",
    "Nikhil Kamath WTF podcast business discussion",
    "CaseOh funny horror gaming stream highlights",
]

PODCAST_FALLBACK_QUERIES = [
    "Joe Rogan Experience best shocking moments",
    "Diary of a CEO most controversial moments",
    "Lex Fridman best deep insights clips",
    "Raj Shamani podcast best viral moments",
    "Ranveer Allahbadia TRS podcast best moments",
    "Andrew Huberman podcast mind blowing science facts",
]

class PipelinePausedException(Exception):
    """Raised when the user requests a graceful pipeline pause."""
    def __init__(self, step_num: int = 1, step_name: str = "Pause", stream_idx: int = 1, stream_title: str = ""):
        super().__init__(f"Pipeline paused at Step {step_num} ({step_name}) on stream #{stream_idx}")
        self.step_num = step_num
        self.step_name = step_name
        self.stream_idx = stream_idx
        self.stream_title = stream_title

class AutoClipperAgent:
    def __init__(
        self,
        query_or_url: Optional[str] = None,
        chunk_seconds: int = CHUNK_DURATION_SECONDS,
        max_candidate_streams: int = 5,
        target_clips: int = 1,
        upload_after_render: bool = False,
        relentless_goal_mode: bool = True,
        min_virality_score: int = 60,
        use_learning_selector: bool = True,
    ):
        self.query_or_url = query_or_url or TARGET_SEARCH_QUERY
        self.chunk_seconds = chunk_seconds
        self.max_candidate_streams = max(1, min(max_candidate_streams, 15))
        self.target_clips = max(1, target_clips)
        self.upload_after_render = upload_after_render
        self.relentless_goal_mode = relentless_goal_mode
        self.min_virality_score = min_virality_score
        self.use_learning_selector = bool(use_learning_selector)
        self._last_query_selection: Dict[str, Any] = {}

        self.downloader = VideoDownloader(TEMP_DIR)
        self.audio_scanner = AudioLoudnessScanner()
        self.podcast_scanner = PodcastPeakScanner(TEMP_DIR)
        self.transcriber = None  # Lazy-loaded to preserve VRAM until needed
        self.detector = HighlightDetector(GEMINI_API_KEY)
        self.sub_gen = SubtitleGenerator()
        self.renderer = VideoRenderer(OUTPUT_DIR)
        self.uploader = PlatformUploader()

    def _record_decision(
        self,
        status: str,
        title: str,
        stream_title: str,
        reason: str,
        score: Optional[float] = None,
        extra: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Appends a structured content decision trace to logs/pipeline_decisions.json (capped at 100)."""
        try:
            dec_file = LOGS_DIR / "pipeline_decisions.json"
            items = []
            if dec_file.exists():
                try:
                    loaded = json.loads(dec_file.read_text(encoding="utf-8"))
                    if isinstance(loaded, list):
                        items = loaded
                except Exception:
                    items = []
            entry: Dict[str, Any] = {
                "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "status": status,
                "title": str(title or "")[:140],
                "stream_source": str(stream_title or "")[:140],
                "reason": str(reason or "")[:600],
                "score": score,
            }
            if extra:
                entry.update(extra)
            items.append(entry)
            items = items[-100:]
            dec_file.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception as rec_err:
            logger.debug(f"Could not write pipeline decision trace: {rec_err}")

    def _is_goal_satisfied(self, created_clips: list) -> bool:
        """Checks whether the requested target (rendered or uploaded) is 100% satisfied."""
        if self.upload_after_render:
            uploaded = sum(1 for c in created_clips if c.get("upload_results", {}).get("youtube") is True)
            return uploaded >= self.target_clips
        return len(created_clips) >= self.target_clips

    def _get_progress_count(self, created_clips: list) -> int:
        """Returns current count of completed units (uploaded or rendered)."""
        if self.upload_after_render:
            return sum(1 for c in created_clips if c.get("upload_results", {}).get("youtube") is True)
        return len(created_clips)

    def discover_shared_candidates_for_source(
        self,
        *,
        media_path: str,
        source_url_or_path: str,
        source_owner: str = "youtube_creator",
        permission_basis: str = "fair_use_original_commentary",
        max_candidates: int = 5,
    ) -> Dict[str, Any]:
        """Connects the regular YouTube workspace to the SharedClipDiscoveryEngine."""
        from src.discovery.candidate_engine import SharedClipDiscoveryEngine

        if self.transcriber is None:
            self.transcriber = Transcriber()
        engine = SharedClipDiscoveryEngine()
        res = engine.process_authorized_source(
            media_path=media_path,
            source_url_or_path=source_url_or_path,
            source_owner=source_owner,
            permission_basis=permission_basis,
            workspace_scope="youtube_sidehustle",
            target_platform="youtube_shorts",
            transcriber=self.transcriber,
        )
        for c in res.get("candidates", [])[:max_candidates]:
            engine.store.record_workspace_decision(
                candidate_id=c["candidate_id"],
                workspace_id="youtube_sidehustle",
                decision="evaluated",
                reason=f"score={c.get('score_total')}",
            )
        return res

    def run(self, progress_callback=None, start_stream_idx: int = 1) -> Dict[str, Any]:
        """
        Executes the relentless goal-seeking video pipeline.
        Keeps searching, downloading, transcribing on local GPU, and evaluating highlights
        in a continuous loop until the exact target_clips count is 100% satisfied.
        """
        current_stream_idx = start_stream_idx
        current_stream_title = ""
        target_mode_label = "uploaded" if self.upload_after_render else "generated"

        # Organ Integration: ResourceManager guard + MemoryBrain context retrieval
        try:
            from src.core import ResourceManager, MemoryBrain
            rm = ResourceManager()
            if rm.is_emergency_stopped():
                logger.warning("[SideHustleCore] Emergency stop is active; aborting pipeline start.")
                return {"status": "aborted_emergency_stop", "streams_evaluated": 0, "clips_count": 0, "uploaded_count": 0, "clips": []}
            mem_ctx = MemoryBrain(resource_manager=rm).retrieve_memories("youtube_sidehustle", self.query_or_url, limit=3)
            if mem_ctx.get("items"):
                logger.info(f"[MemoryBrain] Recalled {len(mem_ctx['items'])} relevant workspace memories ({mem_ctx['mode']}).")
        except Exception as core_init_err:
            logger.debug(f"SideHustle Core pre-flight skipped: {core_init_err}")

        def update_progress(step_num: int, step_name: str, status: str, details: str = ""):
            logger.info(f"[Step {step_num}/6] {step_name}: {status} - {details}")
            if progress_callback:
                progress_callback(step_num, step_name, status, details, current_stream_idx, current_stream_title)

        is_direct_url = (
            self.query_or_url.startswith("http://") or 
            self.query_or_url.startswith("https://") or 
            "youtube.com" in self.query_or_url or 
            "youtu.be" in self.query_or_url
        )

        def query_generator():
            # Wave 1: Primary query or URL
            yield self.query_or_url

            is_podcast = any(k in self.query_or_url.lower() for k in (
                "podcast", "rogan", "fridman", "huberman", "shamani", "trs",
                "interview", "debate", "discussion", "cinema", "movie",
                "actor", "emotional", "story", "business", "tech", "ai", "science"
            ))
            default_topic = "Podcast" if is_podcast else "Viral Moments"

            clean_q = default_topic
            if not is_direct_url:
                clean_q = re.sub(r'\b(stream|gameplay|video|part\s*\d+|clips?)\b', '', self.query_or_url, flags=re.IGNORECASE).strip()
                if not clean_q:
                    clean_q = default_topic

            if is_podcast:
                for mod in [
                    "most shocking moments",
                    "heated debate highlights",
                    "emotional story clips",
                    "best viral interview moments",
                    "controversial discussion highlights"
                ]:
                    yield f"{clean_q} {mod}"
                for pq in PODCAST_FALLBACK_QUERIES:
                    yield pq
                if self.relentless_goal_mode:
                    hosts = [
                        "Joe Rogan", "Lex Fridman", "Andrew Huberman", "Diary of a CEO",
                        "Raj Shamani", "Ranveer Allahbadia", "Nikhil Kamath", "Chris Williamson"
                    ]
                    topics = ["shocking truth", "heated debate", "emotional story", "controversial opinion", "best advice"]
                    round_num = 1
                    while True:
                        for h in hosts:
                            for t in topics:
                                yield f"{h} podcast {t} #{round_num}"
                        round_num += 1
            else:
                # Wave 2: Adaptive multi-genre modifiers matching the user's topic
                for mod in [
                    "best moments",
                    "funny reaction highlights",
                    "insane clutch moments",
                    "live stream highlights",
                    "shocking moments",
                    "viral discussion"
                ]:
                    yield f"{clean_q} {mod}"

                # Wave 3: All-rounder multi-genre creator pools
                for fq in DEFAULT_FALLBACK_QUERIES:
                    yield fq

                # Wave 4: Extended all-rounder creators across gaming, tech, comedy & stories
                for ext in [
                    "Linus Tech Tips WAN show funny tech moments",
                    "Andrew Schulz Flagrant podcast funniest moments",
                    "Samay Raina comedy stream funniest moments",
                    "CaseOh funny horror gaming stream highlights",
                    "Shroud insane fps stream clutch moments",
                    "MKBHD Waveform podcast tech debate",
                    "Robert Downey Jr emotional interview full",
                    "Tanmay Bhat funny reaction stream highlights"
                ]:
                    yield ext

                # Wave 5: Relentless all-rounder permutation generator (No single-game lock-in)
                if self.relentless_goal_mode:
                    from src.analytics.channel_insights import ALL_ROUNDER_NICHES
                    all_queries = [q for q_list in ALL_ROUNDER_NICHES.values() for q in q_list]
                    round_num = 1
                    while True:
                        for aq in all_queries:
                            yield f"{aq} #{round_num}"
                        round_num += 1

        query_iter = query_generator()
        query_meta_map: Dict[str, Dict[str, Any]] = {}
        if not is_direct_url and self.use_learning_selector:
            try:
                from src.intelligence.query_selector import AdaptiveQuerySelector
                raw_pool = []
                for _ in range(18):
                    try:
                        raw_pool.append(next(query_iter))
                    except StopIteration:
                        break
                selector = AdaptiveQuerySelector(enabled=self.use_learning_selector)
                ranked = selector.select_next_queries(raw_pool, limit=len(raw_pool) + 2, include_urgent_news=True)
                for rec in ranked:
                    query_meta_map[rec["adjusted_query"]] = rec
                prioritized_queries = [rec["adjusted_query"] for rec in ranked]
                logger.info(
                    f"[QuerySelector] Ranked {len(prioritized_queries)} queries "
                    f"(urgent={sum(1 for r in ranked if r['bucket']=='urgent_news')}, "
                    f"proven={sum(1 for r in ranked if r['bucket']=='proven')}, "
                    f"exp={sum(1 for r in ranked if r['bucket']=='experimental')})."
                )

                def _prioritized_iter():
                    for pq in prioritized_queries:
                        yield pq
                    for rem in query_iter:
                        yield rem

                query_iter = _prioritized_iter()
            except Exception as qs_err:
                logger.warning(f"[QuerySelector] Fallback to baseline query order: {qs_err}")

        created_clips = []
        streams_evaluated = 0
        total_slots_tested = 0
        evaluated_stream_ids = set()
        loop_iteration = 0
        consecutive_upload_failures = 0
        stop_pipeline_reason = None
        max_loop_iterations = 8
        max_rendered_clips = max(self.target_clips * 2, self.target_clips + 2)

        while (
            not self._is_goal_satisfied(created_clips)
            and not stop_pipeline_reason
            and loop_iteration < max_loop_iterations
            and len(created_clips) < max_rendered_clips
            and (self.relentless_goal_mode or loop_iteration == 0)
        ):
            try:
                active_query = next(query_iter)
                loop_iteration += 1
            except StopIteration:
                if self.relentless_goal_mode:
                    query_iter = query_generator()
                    active_query = next(query_iter)
                    loop_iteration += 1
                else:
                    break

            curr_count = self._get_progress_count(created_clips)
            self._last_query_selection = query_meta_map.get(active_query, {})
            if self._last_query_selection:
                qs_b = self._last_query_selection.get("bucket", "")
                qs_s = self._last_query_selection.get("selection_score", "")
                logger.info(f"[QuerySelector] Selected '{active_query[:55]}' (bucket={qs_b}, score={qs_s})")
            loop_desc = f"[Goal Loop #{loop_iteration}] Hunting to upload clip {curr_count+1}/{self.target_clips} (Min Score: {self.min_virality_score}+): '{active_query[:35]}'"
            update_progress(1, "Ingest", "in_progress", loop_desc)

            try:
                candidate_streams = self.downloader.discover_streams(
                    active_query,
                    max_streams=self.max_candidate_streams
                )
            except Exception as e:
                logger.warning(f"Error discovering streams for '{active_query}': {e}")
                candidate_streams = []

            # Filter out already evaluated OR previously uploaded source stream IDs
            fresh_candidates = []
            try:
                from src.analytics.growth_db import GrowthDatabase
                _gdb_dedup = GrowthDatabase()
            except Exception:
                _gdb_dedup = None
            for c in candidate_streams:
                raw_cid = c.get("id") or c.get("url")
                if not raw_cid:
                    continue
                cid = VideoDownloader.extract_video_id(str(raw_cid))
                if cid in evaluated_stream_ids:
                    continue
                if _gdb_dedup and _gdb_dedup.is_duplicate_source_clip(cid, c.get("title", "")):
                    logger.info(f"Skipping already-posted source stream: {cid} ('{c.get('title', '')[:40]}')")
                    evaluated_stream_ids.add(cid)
                    continue
                fresh_candidates.append(c)

            if not fresh_candidates:
                if is_direct_url and loop_iteration == 1:
                    logger.info("Direct video evaluated. Continuing relentless hunt on related streams...")
                    continue
                logger.info(f"Query '{active_query}' yielded 0 new candidate streams. Expanding search...")
                continue

            update_progress(
                1, "Ingest", "completed",
                f"Discovered {len(fresh_candidates)} stream(s). Evaluating timeline action windows..."
            )

            for stream_idx, candidate in enumerate(fresh_candidates, 1):
                if is_direct_url is False and loop_iteration == 1 and stream_idx < start_stream_idx:
                    continue

                if self._is_goal_satisfied(created_clips) or stop_pipeline_reason or len(created_clips) >= max_rendered_clips:
                    break

                raw_cid = candidate.get("id") or candidate.get("url")
                cid = VideoDownloader.extract_video_id(str(raw_cid)) if raw_cid else None
                if cid:
                    evaluated_stream_ids.add(cid)

                current_stream_idx = stream_idx
                stream_title = candidate.get("title", f"Stream #{stream_idx}")
                current_stream_title = stream_title
                streams_evaluated += 1

                stream_url = candidate.get("url") or candidate.get("id")

                # Step 1: Macro Peak Hunting (YouTube Heatmap first, Audio Loudness Scanner fallback)
                update_progress(
                    1, "Peak Detection", "in_progress",
                    f"[Stream #{stream_idx}] Scanning YouTube crowd heatmap for: {stream_title[:35]}..."
                )

                candidate_peaks = HeatmapExtractor.fetch_heatmap_peaks(stream_url, max_peaks=5)
                stream_audio_path = None
                peak_source = "YouTube Heatmap (Crowd Replayed)"
                podcast_mode = is_podcast_content(self.query_or_url, stream_title)

                if not candidate_peaks and podcast_mode:
                    update_progress(
                        1, "Peak Detection", "in_progress",
                        f"[Stream #{stream_idx}] Podcast detected. Scanning YouTube captions for viral hooks..."
                    )
                    candidate_peaks = self.podcast_scanner.scan_captions(stream_url, max_peaks=5)
                    if candidate_peaks:
                        peak_source = "Podcast Caption Hooks"

                if not candidate_peaks:
                    scan_label = "vocal cadence & turn-taking" if podcast_mode else "CPU loudness"
                    update_progress(
                        1, "Peak Detection", "in_progress",
                        f"[Stream #{stream_idx}] No heatmap{'/captions' if podcast_mode else ''} found. Fetching lightweight audio for {scan_label} analysis..."
                    )
                    sample_start = 0
                    try:
                        tot_dur = candidate.get("duration", 0)
                        sample_start = int(tot_dur * 0.20) if tot_dur > 600 else 60
                        audio_info = self.downloader.download_stream_audio(stream_url, max_duration_sec=240, start_sec=sample_start)
                        stream_audio_path = audio_info["file_path"]
                        if podcast_mode:
                            raw_peaks = self.podcast_scanner.scan_vocal_cadence(stream_audio_path, max_peaks=5)
                            peak_source = "Podcast Vocal Cadence"
                        else:
                            raw_peaks = self.audio_scanner.scan_peaks(stream_audio_path, max_peaks=5)
                            peak_source = "Audio Loudness Spikes"
                        candidate_peaks = [
                            {"timestamp": sample_start + p["timestamp"], "source": peak_source}
                            for p in raw_peaks
                        ]
                    except Exception as audio_err:
                        logger.warning(f"Audio peak scan failed for {stream_title}: {audio_err}")
                        candidate_peaks = []

                if not candidate_peaks:
                    logger.info(f"No high-energy peaks found for '{stream_title}'. Using optimal midpoint...")
                    candidate_peaks = [{"timestamp": 900.0, "source": "midpoint_fallback"}]
                    peak_source = "Optimal Midpoint Window"

                update_progress(
                    1, "Peak Detection", "completed",
                    f"Located {len(candidate_peaks)} high-energy moment(s) via {peak_source}."
                )

                for peak_idx, peak_item in enumerate(candidate_peaks, 1):
                    if self._is_goal_satisfied(created_clips):
                        break

                    total_slots_tested += 1
                    window_audio_path = None
                    raw_video_slice_path = None
                    ass_path = None
                    run_id = uuid.uuid4().hex[:8]

                    peak_time = float(peak_item["timestamp"])
                    # Focused 2-minute candidate window centered on peak [peak - 60s, peak + 60s]
                    window_start = max(0.0, peak_time - 60.0)
                    window_end = peak_time + 60.0
                    peak_label = f"{int(peak_time // 60)}m{int(peak_time % 60):02d}s"

                    try:
                        curr_progress = self._get_progress_count(created_clips)
                        update_progress(
                            1, "Ingest", "in_progress",
                            f"[Progress: {curr_progress}/{self.target_clips} {target_mode_label}] Extracting 2-min peak window #{peak_idx} ({peak_label}) from {stream_title[:30]}..."
                        )

                        window_audio_path = str(TEMP_DIR / f"audio_win_{run_id}.wav")

                        # Extract 2-minute audio window as clean 16kHz mono WAV
                        extracted = False
                        if stream_audio_path and os.path.exists(stream_audio_path):
                            rel_start = max(0.0, window_start - sample_start)
                            rel_end = window_end - sample_start
                            if rel_start >= 0 and rel_end <= 245:
                                VideoDownloader.extract_audio_window(stream_audio_path, rel_start, rel_end, window_audio_path)
                                extracted = os.path.exists(window_audio_path) and os.path.getsize(window_audio_path) > 1000
                        
                        if not extracted:
                            # Fetch targeted 2-minute audio slice and convert cleanly
                            w_info = self.downloader.download_stream_audio(stream_url, max_duration_sec=120, start_sec=int(window_start))
                            VideoDownloader.extract_audio_window(w_info["file_path"], 0, 120, window_audio_path)
                        consecutive_yt_blocks = 0

                        # Local GPU Whisper Transcription (Fast fp16 on RTX 3050, takes ~3-4s)
                        update_progress(
                            2, "Transcription", "in_progress",
                            f"[Progress: {curr_progress}/{self.target_clips} {target_mode_label}] Transcribing 2-min window on RTX 3050 CUDA (fp16)..."
                        )
                        if not self.transcriber:
                            self.transcriber = Transcriber()

                        transcript_data = self.transcriber.transcribe(window_audio_path)
                        words_count = len(transcript_data.get("words", []))
                        update_progress(
                            2, "Transcription", "completed",
                            f"Transcribed {words_count} words across {len(transcript_data.get('segments', []))} segments."
                        )

                        if words_count < 12:
                            logger.warning(f"Peak #{peak_idx} ({peak_label}) has low speech ({words_count} words). Hunting next candidate peak...")
                            continue

                        # Gemini Highlight Detection (Auditing for 30-58s viral highlight around the peak)
                        update_progress(
                            3, "Highlight Detection", "in_progress",
                            f"[Progress: {curr_progress}/{self.target_clips} {target_mode_label}] Auditing for 30-58s viral highlight around {peak_label}..."
                        )
                        topic_context = f"{stream_title} | Peak: {peak_label} | Niche: {active_query}"
                        highlight = self.detector.detect_highlight(
                            transcript_data,
                            topic_context=topic_context,
                            min_virality_score=self.min_virality_score
                        )

                        if not highlight or highlight.get("virality_score", 0) < self.min_virality_score:
                            virality = highlight.get("virality_score", 0) if highlight else 0
                            reason = highlight.get("reason", "Lacks viral hook/buildup") if highlight else "Below quality threshold"
                            logger.info(f"Peak #{peak_idx} ({peak_label}) score ({virality}/100, {reason}) below bar ({self.min_virality_score}+). Seeking next peak...")
                            self._record_decision(
                                status="rejected",
                                title=highlight.get("title", f"Peak #{peak_idx} ({peak_label})") if highlight else f"Peak #{peak_idx} ({peak_label})",
                                stream_title=stream_title,
                                reason=f"Score {virality}/100 below {self.min_virality_score} threshold: {reason}",
                                score=virality,
                            )
                            update_progress(
                                3, "Highlight Detection", "needs_new_chunk",
                                f"Peak #{peak_idx} score ({virality}/100) below bar ({self.min_virality_score}+). Seeking next peak..."
                            )
                            continue

                        # Mandatory Independent Publishing Gates (Rights, Originality, Duplicate Check)
                        if not highlight.get("eligible_for_publish", True):
                            gates = ", ".join(highlight.get("gate_failures", ["Publishing gate failed"]))
                            logger.warning(f"Skipping clip '{highlight.get('title')}' — blocked by publishing gate: {gates}")
                            self._record_decision(
                                status="blocked_gate",
                                title=highlight.get("title", title if "title" in locals() else f"Peak #{peak_idx}"),
                                stream_title=stream_title,
                                reason=f"Blocked by publishing gate: {gates}",
                                score=highlight.get("virality_score"),
                            )
                            continue

                        clip_rel_start = float(highlight["clip_start"])
                        clip_rel_end = float(highlight["clip_end"])
                        title = highlight["title"]
                        description = highlight["description"]
                        hook_caption = highlight.get("hook_caption", title)
                        virality_score = highlight.get("virality_score", 80)

                        # Calculate absolute stream timestamps
                        abs_clip_start = window_start + clip_rel_start
                        abs_clip_end = window_start + clip_rel_end

                        update_progress(
                            3, "Highlight Detection", "completed",
                            f"VIRAL PEAK CONFIRMED: '{title}' [{abs_clip_start:.1f}s-{abs_clip_end:.1f}s] (Virality: {virality_score}/100)"
                        )

                        # Step 5a: Laser Video Fetching & Clean 9:16 Render (before audio mix & final-audio caption sync)
                        closing_prompt = highlight.get("closing_prompt", "")
                        emotion_tone = highlight.get("emotion_tone", "hype")
                        update_progress(5, "Video Formatting", "in_progress", f"Laser Fetch: Downloading exact {highlight['duration']:.1f}s 1080p video slice...")
                        slice_info = self.downloader.download_targeted_video_slice(
                            stream_url,
                            start_sec=abs_clip_start,
                            end_sec=abs_clip_end,
                            buffer_pad_sec=1.0
                        )
                        raw_video_slice_path = slice_info["file_path"]
                        fetch_start = slice_info["fetch_start"]

                        # Local-first visual understanding (Stages 1-3: FFmpeg scan + dHash + local Ollama VLM; zero cloud vision)
                        visual_summary = ""
                        visual_model = ""
                        visual_scene_count = 0
                        has_burned_captions = False
                        try:
                            from src.media_foundation.local_visual_analyzer import LocalVisualAnalyzer
                            update_progress(3, "Visual Capture", "in_progress", "Capturing keyframes & running local VLM visual analysis...")
                            lva = LocalVisualAnalyzer()
                            vis_source_id = f"{slice_info['id']}_{int(abs_clip_start)}_{int(abs_clip_end)}"
                            vis_res = lva.analyze_video(
                                source_id=vis_source_id,
                                media_path=raw_video_slice_path,
                                scan_interval_sec=12.0,
                                max_keyframes=4,
                            )
                            visual_model = str(vis_res.get("vlm_model") or vis_res.get("vlm_status") or "")
                            visual_scene_count = len(vis_res.get("scenes") or [])
                            descs = [
                                (kf.get("local_description") or "").strip()
                                for kf in (vis_res.get("keyframes") or [])
                                if (kf.get("local_description") or "").strip()
                            ]
                            if descs:
                                visual_summary = " | ".join(d[:140] for d in descs[:3])
                                logger.info(f"[LocalVisual] ({visual_model}, {visual_scene_count} cuts): {visual_summary[:220]}")
                            else:
                                logger.info(f"[LocalVisual] Scan complete ({visual_model or 'cpu_only'}, {visual_scene_count} scene cuts).")

                            # Always run fast deterministic CPU burned-in caption detection (never relies on flaky VLM)
                            cap_chk = lva.detect_burned_in_captions(
                                raw_video_slice_path,
                                duration_sec=float(highlight.get("duration", 0.0)),
                            )
                            has_burned_captions = bool(cap_chk.get("has_burned_captions", False))
                            if has_burned_captions:
                                logger.info(f"[LocalVisual] Burned-in captions detected ({cap_chk.get('votes_yes')}/{cap_chk.get('frames_checked')} frames via CPU edge check) — will skip duplicate subtitles.")
                            cap_msg = "captions found (dedup)" if has_burned_captions else "clean frame"
                            update_progress(3, "Visual Capture", "completed", f"Local VLM ({visual_model or 'cpu'}): {visual_scene_count} cuts • {cap_msg}")
                        except Exception as vis_err:
                            logger.warning(f"[LocalVisual] Skipped visual scan for '{title}': {vis_err}")

                        output_filename = f"clip_{run_id}_{slice_info['id']}.mp4"
                        
                        # In the downloaded slice, the exact clip begins at (abs_clip_start - fetch_start)
                        cut_in = round(abs_clip_start - fetch_start, 2)
                        cut_out = round(abs_clip_end - fetch_start, 2)

                        # Adaptive Style Engine selects versioned framing, narration, ducking, and caption profile
                        from src.media_foundation.style_engine import AdaptiveStyleEngine
                        style_profile = AdaptiveStyleEngine().select_profile(
                            query=active_query,
                            title=title,
                            emotion_tone=emotion_tone,
                            podcast_mode=podcast_mode,
                            is_news=(self._last_query_selection.get("bucket") == "urgent_news"),
                        )
                        framing_mode = style_profile["framing_mode"]
                        style_profile_id = style_profile["profile_id"]
                        logger.info(f"[StyleEngine] Selected profile '{style_profile_id}' (framing={framing_mode}, narration={style_profile['narration_preset']}, duck={style_profile['music_duck_factor']}).")

                        rendered_clip_path = self.renderer.render_vertical_short(
                            raw_video_path=raw_video_slice_path,
                            clip_start=cut_in,
                            clip_end=cut_out,
                            ass_subtitle_path=None,
                            output_filename=output_filename,
                            use_gpu=True,
                            framing_mode=framing_mode
                        )
                        update_progress(5, "Video Formatting", "completed", f"Rendered clean vertical base ({framing_mode}): {output_filename}")

                        # Step 5b: Contextual Expressive Voiceover Hook Injection (Local Kokoro-82M)
                        hook_spoken_text = highlight.get("spoken_hook") or hook_caption or highlight.get("title", "")
                        if hook_spoken_text:
                            try:
                                update_progress(5, "Voice Hook", "in_progress", f"Synthesizing {emotion_tone} narration: '{hook_spoken_text[:30]}'...")
                                from src.voice.voiceover import VoiceoverEngine
                                v_engine = VoiceoverEngine()
                                hook_audio_path = str(TEMP_DIR / f"hook_voice_{run_id}.wav")
                                if emotion_tone == "emotional":
                                    narration_preset = "Dramatic"
                                elif podcast_mode:
                                    narration_preset = "Natural"
                                else:
                                    narration_preset = style_profile.get("narration_preset", "Energetic")
                                voice_preset = narration_preset
                                v_engine.generate_hook_voiceover(
                                    text=hook_spoken_text,
                                    output_wav=hook_audio_path,
                                    voice=voice_preset,
                                    emotion_tone=emotion_tone,
                                    narration_preset=narration_preset,
                                    topic=query,
                                    category=highlight.get("title", ""),
                                )
                                voiced_clip_path = str(TEMP_DIR / f"voiced_{output_filename}")
                                blended_path = VoiceoverEngine.overlay_voiceover_with_ducking(
                                    video_path=rendered_clip_path,
                                    voiceover_wav_path=hook_audio_path,
                                    output_video_path=voiced_clip_path,
                                    duck_factor=float(style_profile.get("music_duck_factor", 0.20)),
                                )
                                if os.path.exists(blended_path) and blended_path != rendered_clip_path:
                                    import shutil
                                    shutil.move(blended_path, rendered_clip_path)
                                    logger.info(f"Overwrote rendered clip with expressive narration ({narration_preset}): {output_filename}")
                                update_progress(5, "Voice Hook", "completed", f"Expressive narration integrated ({narration_preset})")
                            except Exception as v_err:
                                logger.warning(f"Voiceover hook generation skipped: {v_err}")

                        # Step 4 (Post-Audio Sync): Align captions directly to the FINAL voiced/mixed audio
                        # Skip if local VLM detected burned-in captions in the source clip to avoid double subtitles.
                        ass_path = str(TEMP_DIR / f"sub_{run_id}.ass")
                        final_words = []
                        if has_burned_captions:
                            update_progress(4, "Animated Subtitles", "skipped", "Source already has burned-in captions — skipped duplicate overlay.")
                            logger.info(f"Skipping .ass caption burn for '{title}' (burned-in captions detected locally).")
                        else:
                            update_progress(4, "Animated Subtitles", "in_progress", "Aligning Hormozi captions to final narration & clip audio...")
                            final_dur = float(highlight.get("duration", 45.0))
                            try:
                                import subprocess as _sp
                                probe_res = _sp.run(
                                    ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", rendered_clip_path],
                                    capture_output=True, text=True, timeout=10
                                )
                                if probe_res.returncode == 0 and probe_res.stdout.strip():
                                    final_dur = float(probe_res.stdout.strip())
                            except Exception:
                                pass

                            try:
                                final_transcript = self.transcriber.transcribe(rendered_clip_path)
                                final_words = final_transcript.get("words") or []
                                logger.info(f"Final-audio caption alignment extracted {len(final_words)} word timestamps (dur={final_dur:.2f}s).")
                            except Exception as align_err:
                                logger.warning(f"Final-audio caption alignment failed ({align_err}); falling back to pre-cut timestamps.")

                            if final_words:
                                self.sub_gen.generate_ass(
                                    words=final_words,
                                    clip_start=0.0,
                                    clip_end=final_dur,
                                    output_ass_path=ass_path,
                                    hook_caption=hook_caption,
                                    closing_prompt=closing_prompt
                                )
                            else:
                                self.sub_gen.generate_ass(
                                    words=transcript_data["words"],
                                    clip_start=clip_rel_start,
                                    clip_end=clip_rel_end,
                                    output_ass_path=ass_path,
                                    hook_caption=hook_caption,
                                    closing_prompt=closing_prompt
                                )

                            subbed_tmp_name = f"subbed_{output_filename}"
                            subbed_tmp_path = self.renderer.burn_subtitles(
                                video_path=rendered_clip_path,
                                ass_subtitle_path=ass_path,
                                output_filename=subbed_tmp_name,
                                use_gpu=True,
                            )
                            if os.path.exists(subbed_tmp_path) and subbed_tmp_path != rendered_clip_path:
                                import shutil
                                shutil.move(subbed_tmp_path, rendered_clip_path)
                            update_progress(4, "Animated Subtitles", "completed", f"Final-audio synced captions burned ({len(final_words) or len(transcript_data['words'])} words)")

                        # Mandatory Automated Video QA Gate (Technical, Visual, Audio, Caption, Content)
                        qa_report: Dict[str, Any] = {"verdict": "PASS", "issues": []}
                        try:
                            from src.media_foundation.video_qa import VideoQAAgent
                            update_progress(5, "Quality Assurance", "in_progress", f"Inspecting rendered output ({style_profile_id})...")
                            qa_report = VideoQAAgent().inspect_rendered_video(
                                rendered_clip_path,
                                ass_subtitle_path=None if has_burned_captions else ass_path,
                                expect_captions=not has_burned_captions,
                                clip_key=str(highlight.get("clip_key") or ""),
                                style_profile=style_profile_id,
                            )
                            qa_verdict = qa_report.get("verdict", "PASS")
                            logger.info(f"[VideoQA] Verdict={qa_verdict} for '{title}' ({len(qa_report.get('issues') or [])} issue(s)).")
                            if qa_verdict == "REJECT":
                                qa_reasons = "; ".join(i.get("evidence", "") for i in (qa_report.get("issues") or [])[:3])
                                self._record_decision(
                                    status="qa_rejected",
                                    title=title,
                                    stream_title=stream_title,
                                    reason=f"Blocked by VideoQA REJECT: {qa_reasons}",
                                    score=virality_score,
                                    extra={"style_profile": style_profile_id, "qa_verdict": "REJECT"},
                                )
                                update_progress(5, "Quality Assurance", "error", f"QA REJECTED: {qa_reasons[:80]}")
                                try:
                                    from src.utils.safety_guard import remove_problematic_content, record_pipeline_failure
                                    remove_problematic_content(file_path=rendered_clip_path, title=title, stage="video_qa", reason=qa_reasons)
                                    record_pipeline_failure(stage="video_qa", target=title, reason=qa_reasons)
                                except Exception:
                                    pass
                                continue
                        except Exception as qa_err:
                            logger.warning(f"[VideoQA] Inspection skipped for '{title}': {qa_err}")

                        # Policy / Problematic Content Auto-Removal Guard
                        try:
                            from src.utils.safety_guard import is_problematic_content, remove_problematic_content
                            bad_reason = is_problematic_content(f"{title} {description} {stream_title}")
                            if bad_reason:
                                remove_problematic_content(file_path=rendered_clip_path, title=title, stage="policy_guard", reason=bad_reason)
                                update_progress(5, "Safety Guard", "error", f"REMOVED problematic content: {bad_reason}")
                                continue
                        except Exception:
                            pass

                        # Organ Integration: Pre-upload MultimodalBrain media integrity check & Emergency Stop guard
                        try:
                            from src.core import ResourceManager, MultimodalBrain
                            if ResourceManager().is_emergency_stopped():
                                stop_pipeline_reason = "Emergency stop activated."
                                logger.warning("[SideHustleCore] Emergency stop active; halting before upload.")
                                break
                            media_info = MultimodalBrain().inspect_media(rendered_clip_path)
                            if media_info.get("status") != "success" or float(media_info.get("duration_sec", 0)) < 5.0:
                                logger.warning(f"[MultimodalBrain] Rendered clip failed integrity check: {media_info}")
                                try:
                                    from src.utils.safety_guard import remove_problematic_content, record_pipeline_failure
                                    remove_problematic_content(file_path=rendered_clip_path, title=title, stage="media_integrity", reason=str(media_info))
                                    record_pipeline_failure(stage="media_integrity", target=title, reason=str(media_info))
                                except Exception:
                                    pass
                                continue
                        except Exception as mm_err:
                            logger.debug(f"Multimodal pre-upload check skipped: {mm_err}")

                        # Step 6: Persistent Publishing State Machine & Multi-Platform Upload
                        upload_results = {}
                        from src.upload.publishing_queue import PublishingQueue
                        pub_queue = PublishingQueue()
                        pub_job = pub_queue.create_job(
                            video_path=rendered_clip_path,
                            title=title,
                            description=description,
                            engagement_comment=closing_prompt or "",
                            source_video_id=str(cid or ""),
                            content_pillar=highlight.get("content_pillar", ""),
                            presentation_format=highlight.get("presentation_format", "short_commentary"),
                            initial_state="QUALITY_CHECKED",
                        )

                        editorial_gate_blocked = False
                        yt_video_id = ""
                        yt_status_label = ""
                        yt_error_detail = ""
                        try:
                            from src.evaluation.emotional_growth import EmotionalGrowthEngine
                            rights_gate = EmotionalGrowthEngine.evaluate_movie_and_rights_gate(
                                title=title,
                                source_title=stream_title,
                                commentary_text=f"{hook_spoken_text} {description}",
                                has_licensed_or_original_visuals=False,
                                rights_verified=bool(highlight.get("rights_verified", True)),
                            )
                            if not rights_gate.get("auto_publish_allowed", True):
                                editorial_gate_blocked = True
                                yt_status_label = "paused_approval"
                                reason_txt = "; ".join(rights_gate.get("reasons") or ["Human approval required"])
                                yt_error_detail = reason_txt
                                pub_queue.transition(pub_job["job_id"], "NEEDS_APPROVAL", last_error=reason_txt)
                                logger.warning(f"[EmotionalGrowthGate] Auto-publish held for human approval: {reason_txt}")
                                update_progress(6, "Multi-Platform Upload", "paused_approval", f"Held for human review: {reason_txt}")
                        except Exception as eg_err:
                            logger.debug(f"Emotional growth editorial gate check skipped: {eg_err}")

                        if self.upload_after_render and not editorial_gate_blocked:
                            pub_queue.transition(pub_job["job_id"], "READY_TO_UPLOAD")
                            update_progress(6, "Multi-Platform Upload", "in_progress", f"Uploading & verifying '{title}'...")
                            yt_success = False
                            from src.upload.youtube_api import YouTubeAPIScheduler, CLIENT_SECRETS_FILE, TOKEN_FILE
                            api_handled_or_queued = False
                            if TOKEN_FILE.exists() or CLIENT_SECRETS_FILE.exists():
                                try:
                                    logger.info("Using official YouTube Data API v3 state machine for upload & verification...")
                                    api_scheduler = YouTubeAPIScheduler()
                                    pq_res = pub_queue.process_job(pub_job["job_id"], uploader=api_scheduler, delete_after_verify=True)
                                    pq_status = pq_res.get("status")
                                    pq_job = pq_res.get("job") or {}
                                    api_handled_or_queued = True
                                    yt_success = (pq_status in ("published", "already_published"))
                                    yt_video_id = str(pq_job.get("youtube_video_id") or "")
                                    yt_status_label = str(pq_status or "")
                                    yt_error_detail = str(pq_job.get("last_error") or "")
                                    if pq_status == "duplicate_blocked":
                                        logger.warning(f"Skipping duplicate clip without fallback: {yt_error_detail}")
                                        continue
                                    elif pq_status == "rate_limited":
                                        stop_pipeline_reason = yt_error_detail or "Daily YouTube upload limit reached."
                                        logger.warning(f"Stopping pipeline: {stop_pipeline_reason}")
                                    elif pq_status == "youtube_processing":
                                        logger.info(f"YouTube accepted upload {yt_video_id} (processing). Kept in queue for verification.")
                                    elif pq_status == "retry_scheduled":
                                        logger.warning(f"Upload queued for backoff retry ({pq_job.get('job_id')}); skipping Playwright duplicate.")
                                    elif yt_success:
                                        logger.info(f"YouTube API verified PUBLISHED: {pq_job.get('youtube_url')}")
                                        try:
                                            if highlight.get("clip_key") and yt_video_id:
                                                from src.analytics.growth_db import GrowthDatabase
                                                GrowthDatabase().link_uploaded_video(highlight["clip_key"], yt_video_id)
                                        except Exception:
                                            pass
                                except Exception as api_err:
                                    yt_error_detail = str(api_err)
                                    logger.warning(f"YouTube Data API upload failed ({api_err}).")

                            # Only use Playwright if official API was NOT configured/handled AND clip is not a duplicate
                            if not api_handled_or_queued and not yt_success and not stop_pipeline_reason:
                                from src.analytics.growth_db import GrowthDatabase
                                if GrowthDatabase().is_duplicate_source_clip(str(cid or ""), title, PublishingQueue.compute_file_hash(rendered_clip_path)):
                                    logger.warning(f"Duplicate blocked before Playwright fallback: '{title}'")
                                    continue
                                logger.info("Executing Playwright headless browser upload for YouTube Shorts...")
                                schedule_time = self.uploader.calculate_staggered_schedule_time()
                                yt_success = self.uploader.upload_to_youtube(
                                    video_path=rendered_clip_path,
                                    title=title,
                                    description=description,
                                    schedule_time=schedule_time
                                )
                                if yt_success:
                                    try:
                                        from src.analytics.growth_db import GrowthDatabase
                                        GrowthDatabase().record_uploaded_clip(
                                            source_video_id=str(cid or ""),
                                            title=title,
                                            youtube_video_id="playwright_uploaded",
                                        )
                                    except Exception:
                                        pass
                            upload_results["youtube"] = yt_success

                            # Instagram upload skipped per user request (focusing exclusively on YouTube Shorts)
                            upload_results["instagram"] = False
                            logger.info("Instagram upload skipped (focusing exclusively on YouTube Shorts).")

                            update_progress(6, "YouTube Shorts Upload", "completed", f"YouTube Shorts scheduled: {yt_success} (Instagram skipped)")

                            # Self-cleanup of uploaded .mp4 file to save SSD space & synchronize ratings
                            if any(upload_results.values()):
                                consecutive_upload_failures = 0
                                try:
                                    if rendered_clip_path and os.path.exists(rendered_clip_path):
                                        os.remove(rendered_clip_path)
                                        prune_clip_from_ratings(os.path.basename(rendered_clip_path))
                                        logger.info(f"Self-cleanup: removed uploaded short {rendered_clip_path} and pruned ratings card.")
                                except Exception as e:
                                    logger.warning(f"Could not remove uploaded short: {e}")
                            else:
                                consecutive_upload_failures += 1
                                logger.warning(f"Upload failed for '{title}' ({consecutive_upload_failures}/2 consecutive failures).")
                                if consecutive_upload_failures >= 2:
                                    stop_pipeline_reason = "Upload failed 2 times in a row (check YouTube OAuth/login)."
                                    logger.error(f"Stopping pipeline to prevent extra clip generation: {stop_pipeline_reason}")
                        else:
                            update_progress(6, "Multi-Platform Upload", "skipped", "Saved to local output gallery.")

                        created_clips.append({
                            "title": title,
                            "stream_source": stream_title,
                            "rendered_clip": rendered_clip_path,
                            "duration": highlight["duration"],
                            "virality_score": virality_score,
                            "hook_score": highlight.get("hook_score", 8),
                            "hook_caption": hook_caption,
                            "reason": highlight.get("reason", ""),
                            "visual_summary": visual_summary,
                            "visual_model": visual_model,
                            "visual_scene_count": visual_scene_count,
                            "has_burned_captions": has_burned_captions,
                            "upload_results": upload_results
                        })
                        yt_raw = (upload_results or {}).get("youtube") if isinstance(upload_results, dict) else None
                        yt_st = yt_status_label.lower()
                        if not yt_st:
                            if isinstance(yt_raw, dict):
                                yt_st = str(yt_raw.get("status") or "").lower()
                                yt_error_detail = yt_error_detail or str(yt_raw.get("error") or "")
                                yt_video_id = yt_video_id or str(yt_raw.get("video_id") or "")
                            elif yt_raw is True:
                                yt_st = "published"
                        cap_note = " • Captions: skipped (burned-in detected)" if has_burned_captions else ""
                        vis_note = f" • Visual ({visual_model}): {visual_summary}" if visual_summary else (f" • Visual: {visual_scene_count} cuts ({visual_model})" if visual_model else "")
                        if yt_st in ("published", "already_published", "scheduled", "uploaded"):
                            dec_status = "published"
                            dec_reason = f"Selected ({virality_score}/100): {highlight.get('reason', '')} • YouTube: {yt_st}{cap_note}{vis_note}"
                        elif yt_st in ("youtube_processing", "processing", "queued"):
                            dec_status = "processing"
                            dec_reason = f"Selected ({virality_score}/100): {highlight.get('reason', '')} • YouTube processing ({yt_video_id}){cap_note}{vis_note}"
                        elif yt_st in ("paused_approval", "needs_approval") or editorial_gate_blocked:
                            dec_status = "needs_approval"
                            dec_reason = f"Selected ({virality_score}/100) • Held for review: {yt_error_detail or 'Human approval required'}{cap_note}{vis_note}"
                        elif yt_st in ("retry_scheduled", "rate_limited"):
                            dec_status = yt_st
                            dec_reason = f"Selected ({virality_score}/100) • {yt_st}: {yt_error_detail}{cap_note}{vis_note}"
                        elif not self.upload_after_render:
                            dec_status = "saved_local"
                            dec_reason = f"Selected ({virality_score}/100): {highlight.get('reason', '')} • Saved locally{cap_note}{vis_note}"
                        else:
                            dec_status = "upload_failed"
                            dec_reason = f"Selected ({virality_score}/100) but upload failed: {yt_error_detail or 'Check publishing_jobs log'}{cap_note}{vis_note}"
                        self._record_decision(
                            status=dec_status,
                            title=title,
                            stream_title=stream_title,
                            reason=dec_reason,
                            score=virality_score,
                            extra={
                                "hook_caption": hook_caption,
                                "duration_sec": highlight.get("duration"),
                                "visual_summary": visual_summary,
                                "visual_model": visual_model,
                                "visual_scene_count": visual_scene_count,
                                "has_burned_captions": has_burned_captions,
                                "query_used": active_query,
                                "query_selection_score": self._last_query_selection.get("selection_score"),
                                "query_bucket": self._last_query_selection.get("bucket"),
                                "query_model_version": self._last_query_selection.get("model_version"),
                                "youtube_video_id": yt_video_id,
                            },
                        )
                        try:
                            from src.intelligence.query_selector import AdaptiveQuerySelector
                            _sel_meta = self._last_query_selection or {"original_query": active_query, "adjusted_query": active_query, "bucket": "baseline_direct"}
                            AdaptiveQuerySelector(enabled=self.use_learning_selector).record_attribution(
                                selection_meta=_sel_meta,
                                video_id=yt_video_id,
                                source_video_id=str(cid or ""),
                                clip_key=str(highlight.get("clip_key") or ""),
                                content_pillar=str(highlight.get("content_pillar") or ""),
                                presentation_format=str(highlight.get("presentation_format") or "short_commentary"),
                                outcome_status=dec_status,
                                published_at=datetime.now().isoformat() if dec_status == "published" else "",
                            )
                        except Exception as attr_err:
                            logger.debug(f"[QuerySelector] Attribution log skipped: {attr_err}")

                        done_count = self._get_progress_count(created_clips)
                        update_progress(
                            0, "Goal Progress", "in_progress",
                            f"Secured & {target_mode_label} #{done_count}/{self.target_clips}! Continuing loop until target is 100% satisfied..."
                        )

                        # Enforce max 1 clip per source stream so we never post 2-3 clips from the same source video
                        break

                    except PipelinePausedException:
                        for p_clean in (window_audio_path, raw_video_slice_path, ass_path, stream_audio_path):
                            if p_clean and os.path.exists(p_clean):
                                try: os.remove(p_clean)
                                except Exception: pass
                        raise

                    except Exception as slot_err:
                        err_str = str(slot_err).lower()
                        if any(k in err_str for k in ("429", "confirm you", "page needs to be reloaded", "too many requests")):
                            consecutive_yt_blocks = locals().get("consecutive_yt_blocks", 0) + 1
                            logger.warning(f"YouTube rate-limit/bot-check hit ({consecutive_yt_blocks}/4): {slot_err}")
                            import time as _t
                            _t.sleep(3.0)
                            if consecutive_yt_blocks >= 4:
                                stop_pipeline_reason = "YouTube rate-limit (429/bot-check) active. Cooling down before next Autopilot cycle."
                                logger.warning(stop_pipeline_reason)
                                break
                        else:
                            logger.error(f"Error in stream #{stream_idx} Peak #{peak_idx}: {slot_err}", exc_info=True)
                        continue

                    finally:
                        for p_clean in (window_audio_path, raw_video_slice_path, ass_path):
                            if p_clean and os.path.exists(p_clean):
                                try: os.remove(p_clean)
                                except Exception: pass

                # Clean up stream 1-hour audio after all peaks evaluated
                if stream_audio_path and os.path.exists(stream_audio_path):
                    try: os.remove(stream_audio_path)
                    except Exception: pass

        if not created_clips or not self._is_goal_satisfied(created_clips):
            final_done = self._get_progress_count(created_clips)
            update_progress(6, "Pipeline", "completed_partial", f"Loop finished with {final_done}/{self.target_clips} {target_mode_label} ({streams_evaluated} streams evaluated).")
            try:
                from src.core.memory_brain import MemoryBrain
                MemoryBrain().record_task(
                    workspace_id="youtube_sidehustle",
                    task_name=f"batch:{self.query_or_url[:50]}",
                    status="partial" if final_done > 0 else "discarded",
                    summary=f"{final_done}/{self.target_clips} {target_mode_label} across {streams_evaluated} streams",
                    recovery_step=stop_pipeline_reason or "",
                )
            except Exception:
                pass
            return {
                "status": "partial" if final_done > 0 else "discarded",
                "streams_evaluated": streams_evaluated,
                "clips_count": len(created_clips),
                "uploaded_count": final_done,
                "clips": created_clips
            }

        final_done = self._get_progress_count(created_clips)
        update_progress(6, "Pipeline", "completed", f"GOAL ACHIEVED: Successfully {target_mode_label} {final_done}/{self.target_clips} viral shorts across {streams_evaluated} streams!")
        try:
            from src.core import MemoryBrain, BackupManager
            mb = MemoryBrain()
            mb.record_task(
                workspace_id="youtube_sidehustle",
                task_name=f"batch:{self.query_or_url[:50]}",
                status="success",
                summary=f"Goal met: {final_done}/{self.target_clips} {target_mode_label} across {streams_evaluated} streams",
            )
            mb.store_memory(
                workspace_id="youtube_sidehustle",
                memory_type="outcome",
                title=f"Successful Batch: {self.query_or_url[:40]}",
                content=f"Produced {final_done} shorts across {streams_evaluated} streams.",
                importance=0.65,
                embed_now=False,
            )
            BackupManager().create_backup()
        except Exception:
            pass
        return {
            "status": "success",
            "streams_evaluated": streams_evaluated,
            "clips_count": len(created_clips),
            "uploaded_count": final_done,
            "clips": created_clips
        }

    def run_longform_story_job(
        self,
        *,
        style: str = "spicy_story",
        target_minutes: float = 5.0,
        use_reddit: bool = True,
        topic_hint: str = "",
        make_shorts_parts: bool = True,
        gameplay_path: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Pipeline entrypoint for ~5-minute gameplay + curiosity-gap story monologues
        with Part 1 / Part 2 vertical Shorts teasers and local VLM gameplay verification.
        """
        from src.intelligence.story_monologue import StoryMonologueEngine

        engine = StoryMonologueEngine()
        pkg = engine.produce_story_package(
            style=style,
            target_minutes=target_minutes,
            use_reddit=use_reddit,
            topic_hint=topic_hint,
            gameplay_path=gameplay_path,
            make_shorts_parts=make_shorts_parts,
        )
        ver = ((pkg.get("gameplay") or {}).get("verification") or {})
        lf = pkg.get("longform") or {}
        self._record_decision(
            status="saved_local",
            title=str(pkg.get("title") or "Story Monologue"),
            stream_title=str((pkg.get("gameplay") or {}).get("title") or "Verified Gameplay"),
            reason=(
                f"Long-form {style} ({lf.get('duration_sec', 0)}s, QA={lf.get('qa_verdict')}) "
                f"• {len(pkg.get('shorts_parts') or [])} Shorts teasers "
                f"• Source: {pkg.get('source_type')} "
                f"• Gameplay VLM: {ver.get('reason', 'checked')}"
            ),
            score=None,
            extra={"story_id": pkg.get("story_id"), "format": "longform_gameplay_monologue"},
        )
        return pkg

if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else TARGET_SEARCH_QUERY
    agent = AutoClipperAgent(query_or_url=target)
    agent.run()
