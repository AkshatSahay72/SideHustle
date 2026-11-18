"""Aki Sidehustle - Master AutoClipper Agent Pipeline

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
import uuid
from pathlib import Path
from typing import Optional, Dict, Any

from src.utils.config import (
    TEMP_DIR,
    OUTPUT_DIR,
    TARGET_SEARCH_QUERY,
    CHUNK_DURATION_SECONDS,
    GEMINI_API_KEY
)
from src.utils.logger import logger
from src.ingest.downloader import VideoDownloader
from src.transcribe.transcriber import Transcriber
from src.highlight.detector import HighlightDetector
from src.subtitles.generator import SubtitleGenerator
from src.render.cropper import VideoRenderer
from src.upload.uploader import PlatformUploader

class AutoClipperAgent:
    def __init__(
        self,
        query_or_url: Optional[str] = None,
        chunk_seconds: int = CHUNK_DURATION_SECONDS,
        max_candidate_streams: int = 3,
        target_clips: int = 1,
        upload_after_render: bool = False
    ):
        self.query_or_url = query_or_url or TARGET_SEARCH_QUERY
        self.chunk_seconds = chunk_seconds
        self.max_candidate_streams = max(1, min(max_candidate_streams, 10))
        self.target_clips = max(1, min(target_clips, 5))
        self.upload_after_render = upload_after_render

        self.downloader = VideoDownloader(TEMP_DIR)
        self.transcriber = None  # Lazy-loaded to preserve VRAM until needed
        self.detector = HighlightDetector(GEMINI_API_KEY)
        self.sub_gen = SubtitleGenerator()
        self.renderer = VideoRenderer(OUTPUT_DIR)
        self.uploader = PlatformUploader()

    def run(self, progress_callback=None) -> Dict[str, Any]:
        """
        Executes the multi-stream attention-seeking video pipeline.
        Calls optional progress_callback(step_number, step_name, status, details).
        """
        def update_progress(step_num: int, step_name: str, status: str, details: str = ""):
            logger.info(f"[Step {step_num}/6] {step_name}: {status} - {details}")
            if progress_callback:
                progress_callback(step_num, step_name, status, details)

        # -------------------------------------------------------------
        # STEP 1: Multi-Stream Discovery
        # -------------------------------------------------------------
        update_progress(1, "Ingest", "in_progress", f"Discovering streams for: {self.query_or_url}")
        candidate_streams = self.downloader.discover_streams(
            self.query_or_url,
            max_streams=self.max_candidate_streams
        )

        if not candidate_streams:
            update_progress(1, "Ingest", "failed", "No matching streams found.")
            raise RuntimeError(f"No candidate streams found for query: {self.query_or_url}")

        update_progress(
            1, "Ingest", "completed",
            f"Found {len(candidate_streams)} candidate stream(s). Target: {self.target_clips} clip(s)."
        )

        created_clips = []
        streams_evaluated = 0

        for stream_idx, candidate in enumerate(candidate_streams, 1):
            if len(created_clips) >= self.target_clips:
                logger.info(f"Reached target clip count ({self.target_clips}). Concluding batch.")
                break

            streams_evaluated += 1
            raw_video_path = None
            ass_path = None
            run_id = uuid.uuid4().hex[:8]

            try:
                stream_title = candidate.get("title", f"Stream #{stream_idx}")
                stream_url = candidate.get("url") or candidate.get("id")

                update_progress(
                    1, "Ingest", "in_progress",
                    f"[{stream_idx}/{len(candidate_streams)}] Ingesting 10m chunk: {stream_title[:45]}..."
                )

                video_info = self.downloader.download_stream_segment(
                    stream_url,
                    max_duration_sec=self.chunk_seconds
                )
                raw_video_path = video_info["file_path"]

                # -------------------------------------------------------------
                # STEP 2: Local GPU Transcription
                # -------------------------------------------------------------
                update_progress(
                    2, "Transcription", "in_progress",
                    f"[{stream_idx}/{len(candidate_streams)}] Transcribing on RTX 3050 CUDA (float16)..."
                )
                if not self.transcriber:
                    self.transcriber = Transcriber()

                transcript_data = self.transcriber.transcribe(raw_video_path)
                words_count = len(transcript_data.get("words", []))
                update_progress(
                    2, "Transcription", "completed",
                    f"Transcribed {words_count} words across {len(transcript_data.get('segments', []))} segments."
                )

                if words_count < 10:
                    logger.warning(f"Stream '{stream_title}' has virtually no speech ({words_count} words). Trying next candidate...")
                    continue

                # -------------------------------------------------------------
                # STEP 3: Attention-Seeking Transcript Analysis
                # -------------------------------------------------------------
                update_progress(
                    3, "Highlight Detection", "in_progress",
                    f"[{stream_idx}/{len(candidate_streams)}] Analyzing transcript for 3s-Hook & Peak Energy..."
                )
                highlight = self.detector.detect_highlight(transcript_data)

                if not highlight or highlight.get("virality_score", 0) < 60:
                    virality = highlight.get("virality_score", 0) if highlight else 0
                    reason = highlight.get("reason", "No high-retention hook") if highlight else "Low attention score"
                    logger.info(f"Stream {stream_idx} lacks viral retention (Score: {virality}/100, {reason}). Advancing to next stream...")
                    update_progress(
                        3, "Highlight Detection", "needs_new_chunk",
                        f"Stream {stream_idx} lacks viral hook ({virality}/100). Advancing to next candidate..."
                    )
                    continue

                clip_start = highlight["clip_start"]
                clip_end = highlight["clip_end"]
                title = highlight["title"]
                description = highlight["description"]
                hook_caption = highlight.get("hook_caption", title)
                virality_score = highlight.get("virality_score", 85)

                update_progress(
                    3, "Highlight Detection", "completed",
                    f"🔥 Viral Moment Found: '{title}' [{clip_start}s-{clip_end}s] (Virality: {virality_score}/100)"
                )

                # -------------------------------------------------------------
                # STEP 4: Animated Hormozi Subtitles with Hook Banner
                # -------------------------------------------------------------
                update_progress(4, "Animated Subtitles", "in_progress", "Generating ASS subtitles with visual hook banner...")
                ass_path = str(TEMP_DIR / f"sub_{run_id}.ass")
                self.sub_gen.generate_ass(
                    words=transcript_data["words"],
                    clip_start=clip_start,
                    clip_end=clip_end,
                    output_ass_path=ass_path,
                    hook_caption=hook_caption
                )
                update_progress(4, "Animated Subtitles", "completed", f"Subtitles generated with hook: '{hook_caption}'")

                # -------------------------------------------------------------
                # STEP 5: Video Formatting (9:16 Vertical Crop & libx264)
                # -------------------------------------------------------------
                update_progress(5, "Video Formatting", "in_progress", "Cropping 9:16 vertical and burning animated subtitles...")
                output_filename = f"clip_{run_id}_{video_info['id']}.mp4"
                rendered_clip_path = self.renderer.render_vertical_short(
                    raw_video_path=raw_video_path,
                    clip_start=clip_start,
                    clip_end=clip_end,
                    ass_subtitle_path=ass_path,
                    output_filename=output_filename,
                    use_gpu=True
                )
                update_progress(5, "Video Formatting", "completed", f"Rendered output: {output_filename}")

                # -------------------------------------------------------------
                # STEP 6: Multi-Platform Upload & Scheduling
                # -------------------------------------------------------------
                upload_results = {}
                if self.upload_after_render:
                    update_progress(6, "Multi-Platform Upload", "in_progress", f"Uploading & scheduling '{title}'...")

                    yt_success = False
                    # 1. Try Official YouTube Data API v3 first if credentials exist
                    from src.upload.youtube_api import YouTubeAPIScheduler, CLIENT_SECRETS_FILE, TOKEN_FILE
                    if TOKEN_FILE.exists() or CLIENT_SECRETS_FILE.exists():
                        try:
                            logger.info("Using official YouTube Data API v3 for upload & scheduling...")
                            api_scheduler = YouTubeAPIScheduler()
                            api_res = api_scheduler.upload_and_schedule(
                                video_path=rendered_clip_path,
                                title=title,
                                description=description
                            )
                            yt_success = api_res.get("status") == "success"
                            if yt_success:
                                logger.info(f"YouTube API upload success: {api_res.get('url')} (Scheduled: {api_res.get('publish_at')})")
                        except Exception as api_err:
                            logger.warning(f"YouTube Data API upload failed ({api_err}). Falling back to Playwright...")

                    # 2. Fallback to Playwright if API was not used or failed
                    if not yt_success:
                        logger.info("Executing Playwright headless browser upload for YouTube Shorts...")
                        schedule_time = self.uploader.calculate_staggered_schedule_time()
                        yt_success = self.uploader.upload_to_youtube(
                            video_path=rendered_clip_path,
                            title=title,
                            description=description,
                            schedule_time=schedule_time
                        )
                    upload_results["youtube"] = yt_success

                    # 3. Instagram Reels upload via Playwright
                    insta_success = self.uploader.upload_to_instagram(
                        video_path=rendered_clip_path,
                        caption=f"{title}\n\n{description}"
                    )
                    upload_results["instagram"] = insta_success

                    update_progress(6, "Multi-Platform Upload", "completed", f"YouTube: {yt_success}, Instagram: {insta_success}")

                    # Self-cleanup of uploaded .mp4 file to save SSD space
                    if any(upload_results.values()):
                        try:
                            if rendered_clip_path and os.path.exists(rendered_clip_path):
                                os.remove(rendered_clip_path)
                                logger.info(f"Self-cleanup: removed uploaded short {rendered_clip_path} to conserve SSD space.")
                        except Exception as e:
                            logger.warning(f"Could not remove uploaded short: {e}")
                else:
                    update_progress(6, "Multi-Platform Upload", "skipped", "Auto-upload disabled in settings.")

                created_clips.append({
                    "title": title,
                    "stream_source": stream_title,
                    "rendered_clip": rendered_clip_path,
                    "duration": highlight["duration"],
                    "virality_score": virality_score,
                    "hook_score": highlight.get("hook_score", 8),
                    "hook_caption": hook_caption,
                    "reason": highlight.get("reason", ""),
                    "upload_results": upload_results
                })

            except Exception as stream_err:
                logger.error(f"Error processing stream #{stream_idx} ({candidate.get('title')}): {stream_err}", exc_info=True)
                continue

            finally:
                # Immediate Self-Cleanup of temporary raw chunk to prevent disk fill-up
                if raw_video_path and os.path.exists(raw_video_path):
                    try:
                        os.remove(raw_video_path)
                        logger.info(f"Cleaned up raw video chunk: {raw_video_path}")
                    except Exception as e:
                        logger.warning(f"Could not remove raw chunk: {e}")

                if ass_path and os.path.exists(ass_path):
                    try:
                        os.remove(ass_path)
                        logger.info(f"Cleaned up temporary subtitle file: {ass_path}")
                    except Exception as e:
                        logger.warning(f"Could not remove ASS file: {e}")

        if not created_clips:
            update_progress(0, "Pipeline", "completed_no_clips", "Evaluated all candidate streams, but none met viral attention threshold.")
            return {
                "status": "discarded",
                "streams_evaluated": streams_evaluated,
                "reason": "No high-retention highlights detected across candidate streams."
            }

        update_progress(0, "Pipeline", "completed", f"Successfully generated {len(created_clips)} viral short(s) from {streams_evaluated} streams.")
        return {
            "status": "success",
            "streams_evaluated": streams_evaluated,
            "clips_count": len(created_clips),
            "clips": created_clips
        }

if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else TARGET_SEARCH_QUERY
    agent = AutoClipperAgent(query_or_url=target)
    agent.run()
