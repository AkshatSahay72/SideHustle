"""SideHustle - Autonomous Multi-Niche Review Batch Generator with Pause & Resume

Features:
- Instant Checkpoint Persistence: Saves state after every single clip to `output/review_batch/checkpoint.json`.
- Pause & Resume Support: You can close your laptop or stop anytime (Ctrl+C). When re-run, it automatically resumes from the exact next clip without re-downloading or repeating work.
- Topic-Agnostic: Discovers English (Speed, Kai, Sidemen, GTA, Valorant) and Hindi/Hinglish gaming streams, or accepts direct video URLs.
- 50-58s Duration with 20-25s Buildup before peak excitement/climax.
- Local zero-cost rendering with Hormozi animated subtitles.
"""

import os
import re
import sys
import json
import time
import uuid
import signal
import shutil
import argparse
from pathlib import Path
from typing import List, Dict, Any, Optional, Callable

# Ensure project root is in sys.path
ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from src.utils.config import TEMP_DIR, OUTPUT_DIR, GEMINI_API_KEY
from src.utils.logger import logger
from src.ingest.downloader import VideoDownloader
from src.transcribe.transcriber import Transcriber
from src.highlight.detector import HighlightDetector
from src.subtitles.generator import SubtitleGenerator
from src.render.cropper import VideoRenderer

REVIEW_DIR = OUTPUT_DIR / "review_batch"
REVIEW_DIR.mkdir(parents=True, exist_ok=True)
CHECKPOINT_FILE = REVIEW_DIR / "checkpoint.json"

DEFAULT_QUERY_POOL = [
    "IShowSpeed live stream gaming funny moments",
    "Kai Cenat live stream gaming funniest moments",
    "Gamerfleet GTA live stream funny highlights",
    "Welcome to Vice City GTA 6 live stream Mythpat",
    "Sidemen GTA live stream funniest moments"
]

def clean_filename(text: str) -> str:
    """Removes special characters to produce a clean filename."""
    cleaned = re.sub(r'[^\w\s-]', '', text)
    cleaned = re.sub(r'[-\s]+', '_', cleaned).strip('-_')
    return cleaned[:40]

def load_checkpoint() -> Optional[Dict[str, Any]]:
    """Loads checkpoint state if it exists."""
    if not CHECKPOINT_FILE.exists():
        return None
    try:
        with open(CHECKPOINT_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            # Verify existing files still exist on disk
            verified_clips = []
            for c in data.get("successful_clips", []):
                if c.get("file_path") and Path(c["file_path"]).exists():
                    verified_clips.append(c)
            data["successful_clips"] = verified_clips
            return data
    except Exception as e:
        logger.warning(f"Could not read checkpoint file: {e}")
        return None

def save_checkpoint(
    successful_clips: List[Dict[str, Any]],
    seen_video_ids: set,
    query_idx: int,
    target_count: int,
    active_target: Optional[str] = None
):
    """Saves checkpoint state and updates rating files."""
    data = {
        "target_count": target_count,
        "successful_clips": successful_clips,
        "seen_video_ids": list(seen_video_ids),
        "query_idx": query_idx,
        "active_target": active_target,
        "last_updated": time.strftime("%Y-%m-%d %H:%M:%S")
    }
    try:
        with open(CHECKPOINT_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        update_rating_files(successful_clips)
    except Exception as e:
        logger.warning(f"Could not save checkpoint: {e}")

def update_rating_files(clips: List[Dict[str, Any]]):
    """Updates ratings.json and RATING_SHEET.md with clickable links, preserving user ratings."""
    rating_sheet_path = REVIEW_DIR / "RATING_SHEET.md"
    rating_json_path = REVIEW_DIR / "ratings.json"

    # Preserve existing user ratings & upload state
    existing_map = {}
    if rating_json_path.exists():
        try:
            with open(rating_json_path, "r", encoding="utf-8") as f:
                old_data = json.load(f)
                for item in old_data:
                    existing_map[item.get("number")] = item
        except Exception:
            pass

    for c in clips:
        old_item = existing_map.get(c.get("number"))
        if old_item:
            if old_item.get("user_rating") is not None:
                c["user_rating"] = old_item["user_rating"]
            if old_item.get("user_feedback"):
                c["user_feedback"] = old_item["user_feedback"]
            if old_item.get("uploaded"):
                c["uploaded"] = old_item["uploaded"]
                c["youtube_id"] = old_item.get("youtube_id")
                c["youtube_url"] = old_item.get("youtube_url")
                c["scheduled_for"] = old_item.get("scheduled_for")

    with open(rating_json_path, "w", encoding="utf-8") as f:
        json.dump(clips, f, indent=2, ensure_ascii=False)

    md_lines = [
        "# SideHustle - Multi-Niche High-Retention Review & Rating Sheet",
        "",
        "Rate each 50-58s clip from 1 to 10. Your ratings calibrate the AI director for hook strength, buildup tension, and excitement payoff.",
        "",
        "| # | Video Short | Category | Source / Creator | Duration | Hook Header | Premise, Buildup & Climax | Your Rating (/10) |",
        "|---|---|---|---|---|---|---|:---:|"
    ]

    for c in clips:
        file_link = f"[{c['filename']}](file:///{Path(c['file_path']).as_posix()})"
        cat = c.get("category", "VIRAL_ACTION")
        rating_display = f"**{c['user_rating']} / 10**" if c.get("user_rating") is not None else "[  ] / 10"
        md_lines.append(
            f"| {c['number']} | {file_link} | `{cat}` | {c['streamer']} | **{c['duration_sec']}s** | {c['hook_caption']} | {c['reason']} | {rating_display} |"
        )

    md_lines.extend([
        "",
        "## Review Guidelines:",
        "1. **Buildup & Stakes:** Does the first 25 seconds set up curiosity and tension before the crazy moment?",
        "2. **Pacing & Duration:** Are all clips solid 50-58s continuous stories (not cut off abruptly)?",
        "3. **Captions:** Clean Roman Hinglish (if Hindi) or clean English, with bold styling and colored active words?",
        "4. **Rating:** Rate them in the table or reply with your feedback (e.g. `Short 1: 9/10, Short 2: 8/10`)!"
    ])

    rating_sheet_path.write_text("\n".join(md_lines), encoding="utf-8")

def generate_batch(
    target_count: int = 5,
    custom_query_or_urls: Optional[str] = None,
    clean_previous: bool = False,
    progress_callback: Optional[Callable] = None
):
    global current_raw_path, is_shutting_down

    logger.info("=" * 70)
    logger.info(f"AUTONOMOUS BATCH GENERATOR (TARGET: {target_count} CLIPS)")
    logger.info(f"Target Directory: {REVIEW_DIR}")
    logger.info("Features: Auto-Resume & Graceful Pause Enabled | 50-58s Continuous Buildup")
    logger.info("=" * 70)

    successful_clips: List[Dict[str, Any]] = []
    seen_video_ids = set()
    query_idx = 0

    if clean_previous:
        logger.info("Resetting previous batch and clearing checkpoint...")
        if CHECKPOINT_FILE.exists():
            try: CHECKPOINT_FILE.unlink()
            except Exception: pass
        for old_f in REVIEW_DIR.glob("*.mp4"):
            try: old_f.unlink()
            except Exception: pass
    else:
        # Check for existing checkpoint to resume
        checkpoint = load_checkpoint()
        if checkpoint:
            successful_clips = checkpoint.get("successful_clips", [])
            seen_video_ids = set(checkpoint.get("seen_video_ids", []))
            query_idx = checkpoint.get("query_idx", 0)
            logger.info(f"RESUMING FROM CHECKPOINT: Found {len(successful_clips)}/{target_count} completed clip(s).")
            if len(successful_clips) >= target_count:
                logger.info(f"Target count of {target_count} clips is already satisfied!")
                return successful_clips
            logger.info(f"Continuing from Clip #{len(successful_clips) + 1}...")

    downloader = VideoDownloader(TEMP_DIR)
    transcriber = Transcriber()
    detector = HighlightDetector(GEMINI_API_KEY)
    sub_gen = SubtitleGenerator(api_key=GEMINI_API_KEY)
    renderer = VideoRenderer(REVIEW_DIR)

    # Determine query pool
    if custom_query_or_urls and custom_query_or_urls.strip():
        query_pool = [custom_query_or_urls.strip()]
    else:
        query_pool = DEFAULT_QUERY_POOL

    total_evaluated = 0
    active_raw_file = None

    # Graceful Pause / Interruption Handler
    def handle_pause(sig, frame):
        logger.info("\n" + "=" * 70)
        logger.info("[PAUSE / SHUTDOWN DETECTED] Saving checkpoint cleanly...")
        save_checkpoint(successful_clips, seen_video_ids, query_idx, target_count)
        if active_raw_file and os.path.exists(active_raw_file):
            try: os.remove(active_raw_file)
            except Exception: pass
        logger.info(f"Checkpoint saved: {len(successful_clips)}/{target_count} clips ready in {REVIEW_DIR}.")
        logger.info("You can close your laptop or exit anytime. To resume, just run this script again!")
        logger.info("=" * 70)
        sys.exit(0)

    import threading
    if threading.current_thread() is threading.main_thread():
        try:
            signal.signal(signal.SIGINT, handle_pause)
            if hasattr(signal, 'SIGTERM'):
                signal.signal(signal.SIGTERM, handle_pause)
        except Exception:
            pass

    while len(successful_clips) < target_count:
        current_target = query_pool[query_idx % len(query_pool)]
        query_idx += 1
        save_checkpoint(successful_clips, seen_video_ids, query_idx, target_count, current_target)

        logger.info(f"\n>>> [Progress: {len(successful_clips)}/{target_count} clips] Querying: '{current_target}' <<<")

        try:
            candidates = downloader.discover_streams(current_target, max_streams=6, min_duration_sec=600)
        except Exception as e:
            logger.warning(f"Failed to discover candidates for '{current_target}': {e}")
            time.sleep(2)
            continue

        if not candidates:
            logger.info(f"No candidate streams found for '{current_target}'. Trying next query...")
            continue

        for cand in candidates:
            if len(successful_clips) >= target_count:
                break

            video_id = cand.get("id")
            if not video_id or video_id in seen_video_ids:
                continue
            seen_video_ids.add(video_id)
            total_evaluated += 1

            stream_title = cand.get("title", "Unknown Stream")
            stream_url = cand.get("url") or video_id
            stream_views = cand.get("view_count", 0)
            logger.info(f"\n[{total_evaluated}] Evaluating Candidate: '{stream_title}' (Views: {stream_views:,})")

            raw_path = None
            ass_path = None
            run_id = uuid.uuid4().hex[:6]

            # Sample diverse action ranges (25%, 40%, 55%, 70%) to extract up to 4 distinct clips per stream
            clips_from_this_stream = 0
            for offset_ratio in [0.25, 0.40, 0.55, 0.70]:
                if len(successful_clips) >= target_count or clips_from_this_stream >= 4:
                    break

                try:
                    logger.info(f"Testing stream segment at {offset_ratio*100:.0f}% offset (clip #{clips_from_this_stream+1} from '{stream_title[:30]}')...")
                    if progress_callback:
                        progress_callback(1, f"Ingest: Clip #{len(successful_clips)+1}/{target_count}", f"Downloading {offset_ratio*100:.0f}% segment: {stream_title[:35]}...")
                    video_info = downloader.download_stream_segment(
                        stream_url_or_id=stream_url,
                        max_duration_sec=600,
                        custom_offset_ratio=offset_ratio
                    )
                    raw_path = video_info["file_path"]
                    active_raw_file = raw_path

                    # Transcribe with GPU Whisper float16
                    if progress_callback:
                        progress_callback(2, f"Transcribing Clip #{len(successful_clips)+1}/{target_count}", f"Running GPU Whisper (float16) on audio...")
                    transcript_data = transcriber.transcribe(raw_path)
                    words = transcript_data.get("words", [])
                    if len(words) < 30:
                        logger.info(f"Minimal speech detected ({len(words)} words) at {offset_ratio*100:.0f}%. Trying next offset...")
                        if raw_path and os.path.exists(raw_path):
                            try: os.remove(raw_path)
                            except Exception: pass
                        continue

                    # Dynamic Highlight Detection with 20-25s buildup & 50-58s duration
                    topic_context = f"{stream_title} | Niche: {current_target}"
                    if progress_callback:
                        progress_callback(3, f"AI Highlight #{len(successful_clips)+1}/{target_count}", f"Gemini analyzing narrative buildup & hook...")
                    highlight = detector.detect_highlight(transcript_data, topic_context=topic_context)
                    
                    if highlight and 0 < highlight.get("virality_score", 0) <= 10:
                        highlight["virality_score"] *= 10

                    if not highlight or highlight.get("virality_score", 0) < 60 or highlight.get("duration", 0) < 46.0:
                        score = highlight.get("virality_score", 0) if highlight else 0
                        dur = highlight.get("duration", 0) if highlight else 0
                        reason = highlight.get("reason", "Lacks continuous 50s buildup") if highlight else "Rejected by AI director"
                        logger.info(f"Segment rejected: {reason} (Duration: {dur:.1f}s, Score: {score}/100). Advancing...")
                        if raw_path and os.path.exists(raw_path):
                            try: os.remove(raw_path)
                            except Exception: pass
                        continue

                    # High-retention highlight confirmed!
                    clip_start = highlight["clip_start"]
                    clip_end = highlight["clip_end"]
                    title = highlight["title"]
                    category = highlight.get("category", "VIRAL_ACTION")
                    hook_caption = highlight.get("hook_caption", title)
                    virality_score = highlight.get("virality_score", 85)
                    hook_score = highlight.get("hook_score", 8)
                    reason = highlight.get("reason", "")
                    duration = highlight["duration"]

                    clip_idx = len(successful_clips) + 1
                    safe_title = clean_filename(title)
                    final_filename = f"Short_{clip_idx:02d}_RATE_[_]_10_{safe_title}.mp4"

                    # Generate Hormozi ASS Subtitles (Roman Hinglish or English)
                    if progress_callback:
                        progress_callback(4, f"Subtitles #{clip_idx}/{target_count}", f"Generating animated subtitles for '{title[:25]}...'")
                    ass_path = str(TEMP_DIR / f"sub_{run_id}.ass")
                    sub_gen.generate_ass(
                        words=words,
                        clip_start=clip_start,
                        clip_end=clip_end,
                        output_ass_path=ass_path,
                        hook_caption=hook_caption
                    )

                    # Render vertical 9:16 short
                    logger.info(f"Rendering Short #{clip_idx}/{target_count}: {final_filename} [{duration:.1f}s]...")
                    if progress_callback:
                        progress_callback(5, f"Rendering #{clip_idx}/{target_count}", f"FFmpeg 9:16 vertical render with CUDA & ASS...")
                    rendered_path = renderer.render_vertical_short(
                        raw_video_path=raw_path,
                        clip_start=clip_start,
                        clip_end=clip_end,
                        ass_subtitle_path=ass_path,
                        output_filename=final_filename,
                        use_gpu=True
                    )

                    # Copy to output/ root for dashboard preview
                    dashboard_copy = OUTPUT_DIR / final_filename
                    try:
                        shutil.copy2(rendered_path, dashboard_copy)
                    except Exception:
                        pass

                    clip_entry = {
                        "number": clip_idx,
                        "filename": final_filename,
                        "file_path": rendered_path,
                        "title": title,
                        "category": category,
                        "stream_title": stream_title,
                        "streamer": cand.get("uploader", "Unknown"),
                        "duration_sec": duration,
                        "hook_caption": hook_caption,
                        "virality_score": virality_score,
                        "hook_score": hook_score,
                        "empirical_score": highlight.get("empirical_score", virality_score),
                        "empirical_classification": highlight.get("empirical_classification", "VIRAL_MATCH"),
                        "wpm": highlight.get("wpm", 0),
                        "first_word_latency": highlight.get("first_word_latency", 0),
                        "reason": reason,
                        "user_rating": None,
                        "user_feedback": ""
                    }
                    successful_clips.append(clip_entry)
                    clips_from_this_stream += 1
                    logger.info(f"SUCCESS! Rendered Short #{clip_idx}/{target_count}: {final_filename} ({duration:.1f}s | Virality: {virality_score}/100)")
                    
                    # SAVE CHECKPOINT IMMEDIATELY (Never lose rendered clips!)
                    save_checkpoint(successful_clips, seen_video_ids, query_idx, target_count, current_target)

                    # Update live session state for the Web UI
                    try:
                        from src.dashboard.app import save_session_state
                        save_session_state({
                            "has_session": True,
                            "query_or_url": f"Batch Generation: {len(successful_clips)}/{target_count} Shorts (5 Streams)",
                            "chunk_seconds": 600,
                            "max_streams": 5,
                            "target_clips": target_count,
                            "current_step": 3,
                            "step_name": f"Short {clip_idx}/{target_count}",
                            "start_stream_idx": query_idx,
                            "stream_idx": total_evaluated,
                            "stream_title": stream_title,
                            "last_step": f"Short #{clip_idx} Rendered",
                            "status": "in_progress",
                            "details": f"Rendered {len(successful_clips)}/{target_count} shorts. Currently on: {stream_title[:35]}...",
                            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S")
                        })
                    except Exception:
                        pass

                except Exception as inner_err:
                    logger.warning(f"Error processing candidate offset: {inner_err}")
                finally:
                    if raw_path and os.path.exists(raw_path):
                        try: os.remove(raw_path)
                        except Exception: pass
                    if ass_path and os.path.exists(ass_path):
                        try: os.remove(ass_path)
                        except Exception: pass
                    active_raw_file = None

        time.sleep(1.5)

    logger.info("=" * 70)
    logger.info(f"COMPLETED! {len(successful_clips)}/{target_count} SHORTS READY IN: {REVIEW_DIR}")
    logger.info("=" * 70)
    return successful_clips

def main():
    parser = argparse.ArgumentParser(description="Autonomous Review Batch Generator with Pause/Resume")
    parser.add_argument("--count", type=int, default=5, help="Number of high-retention clips to generate (default: 5)")
    parser.add_argument("--query", type=str, default=None, help="Target search query or YouTube URL(s)")
    parser.add_argument("--clean", action="store_true", help="Start fresh and delete previous checkpoint")
    args = parser.parse_args()

    generate_batch(
        target_count=args.count,
        custom_query_or_urls=args.query,
        clean_previous=args.clean
    )

if __name__ == "__main__":
    main()
