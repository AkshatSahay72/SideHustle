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
        upload_after_render: bool = True
    ):
        self.query_or_url = query_or_url or TARGET_SEARCH_QUERY
        self.chunk_seconds = chunk_seconds
        self.upload_after_render = upload_after_render

        self.downloader = VideoDownloader(TEMP_DIR)
        self.transcriber = None  # Lazy-loaded to preserve VRAM until needed
        self.detector = HighlightDetector(GEMINI_API_KEY)
        self.sub_gen = SubtitleGenerator()
        self.renderer = VideoRenderer(OUTPUT_DIR)
        self.uploader = PlatformUploader()

    def run(self, progress_callback=None) -> Dict[str, Any]:
        """
        Executes the complete end-to-end pipeline.
        Calls optional progress_callback(step_number, step_name, status, details).
        """
        def update_progress(step_num: int, step_name: str, status: str, details: str = ""):
            logger.info(f"[Step {step_num}/6] {step_name}: {status} - {details}")
            if progress_callback:
                progress_callback(step_num, step_name, status, details)

        raw_video_path = None
        ass_path = None
        rendered_clip_path = None
        run_id = uuid.uuid4().hex[:8]

        try:
            # -------------------------------------------------------------
            # STEP 1: Bulk Ingest
            # -------------------------------------------------------------
            update_progress(1, "Ingest", "in_progress", f"Searching/Downloading: {self.query_or_url}")
            video_info = self.downloader.search_and_download(
                self.query_or_url,
                max_duration_sec=self.chunk_seconds
            )
            raw_video_path = video_info["file_path"]
            update_progress(1, "Ingest", "completed", f"Downloaded: {video_info['title']}")

            # -------------------------------------------------------------
            # STEP 2: Local GPU Transcription
            # -------------------------------------------------------------
            update_progress(2, "Transcription", "in_progress", "Running CUDA float16 Whisper transcription...")
            if not self.transcriber:
                self.transcriber = Transcriber()
            
            transcript_data = self.transcriber.transcribe(raw_video_path)
            update_progress(2, "Transcription", "completed", f"Transcribed {len(transcript_data['words'])} words.")

            # -------------------------------------------------------------
            # STEP 3: Highlight Detection
            # -------------------------------------------------------------
            update_progress(3, "Highlight Detection", "in_progress", "Consulting Gemini for viral 30-59s segment...")
            highlight = self.detector.detect_highlight(transcript_data)

            if not highlight:
                update_progress(3, "Highlight Detection", "failed_needs_new_chunk", "Chunk not viral/engaging. Discarding without forcing clip.")
                return {"status": "discarded", "reason": "No engaging highlight found in chunk."}

            clip_start = highlight["clip_start"]
            clip_end = highlight["clip_end"]
            title = highlight["title"]
            description = highlight["description"]
            update_progress(3, "Highlight Detection", "completed", f"Found: '{title}' ({clip_start}s - {clip_end}s)")

            # -------------------------------------------------------------
            # STEP 4: Animated Subtitles (.ass)
            # -------------------------------------------------------------
            update_progress(4, "Animated Subtitles", "in_progress", "Generating Hormozi-style ASS subtitles...")
            ass_path = str(TEMP_DIR / f"sub_{run_id}.ass")
            self.sub_gen.generate_ass(
                words=transcript_data["words"],
                clip_start=clip_start,
                clip_end=clip_end,
                output_ass_path=ass_path
            )
            update_progress(4, "Animated Subtitles", "completed", "Subtitles generated.")

            # -------------------------------------------------------------
            # STEP 5: Video Formatting (FFmpeg)
            # -------------------------------------------------------------
            update_progress(5, "Video Formatting", "in_progress", "Cropping 9:16 vertical and burning subtitles...")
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
                update_progress(6, "Multi-Platform Upload", "in_progress", "Uploading & scheduling short...")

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
                            logger.info(f"YouTube API upload success: {api_res.get('url')} (Scheduled for: {api_res.get('publish_at')})")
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

            return {
                "status": "success",
                "title": title,
                "description": description,
                "rendered_clip": rendered_clip_path,
                "duration": highlight["duration"],
                "upload_results": upload_results
            }

        except Exception as e:
            logger.error(f"Pipeline failure: {e}", exc_info=True)
            update_progress(0, "Pipeline", "error", str(e))
            raise

        finally:
            # Self-Cleanup of temporary raw chunk and subtitle files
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

if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else TARGET_SEARCH_QUERY
    agent = AutoClipperAgent(query_or_url=target)
    agent.run()
