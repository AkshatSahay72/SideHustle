"""Aki Sidehustle - Autonomous 10-Clip Review Batch Generator

Generates at least 10 high-quality vertical 9:16 shorts from top gaming streams.
Samples pure gameplay from the middle of streams (bypassing intro chatter),
uses GPU Whisper float16, performs Attention-Seeking Transcript Analysis,
transliterates Hindi into Roman Hinglish, and renders with Hormozi animated subtitles.

Outputs to: output/review_batch/
Files named for user rating: Short_01_RATE_[_]_10_<title>.mp4
Generates RATING_SHEET.md and ratings.json for user feedback.
"""

import os
import re
import sys
import json
import time
import uuid
import shutil
from pathlib import Path
from typing import List, Dict, Any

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

TARGET_QUERIES = [
    "GTA 6 gameplay stream funny moments",
    "Gamerfleet GTA 6 livestream gameplay",
    "GTA VI crazy police chase gameplay stream",
    "GTA 6 funny moments stream stunts",
    "GTA 6 map exploration stream moments",
    "GTA 6 graphics physics stream gameplay",
    "GTA VI impossible jump stunt fail stream",
    "GTA 6 Hindi livestream funny gameplay"
]

def clean_filename(text: str) -> str:
    """Removes special characters to produce a clean filename."""
    cleaned = re.sub(r'[^\w\s-]', '', text)
    cleaned = re.sub(r'[-\s]+', '_', cleaned).strip('-_')
    return cleaned[:40]

def main():
    logger.info("=" * 70)
    logger.info("STARTING AUTONOMOUS 10-CLIP GTA 6 REVIEW BATCH GENERATION (50-58s TARGET)")
    logger.info(f"Target Directory: {REVIEW_DIR}")
    logger.info("Auto-upload is DISABLED. All clips will be prepared for user rating.")
    logger.info("=" * 70)

    # Clean previous batch
    for old_f in REVIEW_DIR.glob("*.mp4"):
        try: old_f.unlink()
        except Exception: pass
    for old_f in OUTPUT_DIR.glob("Short_*.mp4"):
        try: old_f.unlink()
        except Exception: pass

    downloader = VideoDownloader(TEMP_DIR)
    transcriber = Transcriber()
    detector = HighlightDetector(GEMINI_API_KEY)
    sub_gen = SubtitleGenerator(api_key=GEMINI_API_KEY)
    renderer = VideoRenderer(REVIEW_DIR)

    successful_clips: List[Dict[str, Any]] = []
    seen_video_ids = set()
    target_count = 10
    query_idx = 0

    while len(successful_clips) < target_count:
        current_query = TARGET_QUERIES[query_idx % len(TARGET_QUERIES)]
        query_idx += 1
        logger.info(f"\n--- [Batch Progress: {len(successful_clips)}/{target_count}] Querying: '{current_query}' ---")

        try:
            candidates = downloader.discover_streams(current_query, max_streams=5, min_duration_sec=1800)
        except Exception as e:
            logger.warning(f"Failed to discover streams for '{current_query}': {e}")
            continue

        for cand in candidates:
            if len(successful_clips) >= target_count:
                break

            video_id = cand.get("id")
            if not video_id or video_id in seen_video_ids:
                continue
            seen_video_ids.add(video_id)

            stream_title = cand.get("title", "Unknown Stream")
            stream_url = cand.get("url") or video_id
            stream_views = cand.get("view_count", 0)
            logger.info(f"\nEvaluating GTA 6 Candidate: '{stream_title}' (Views: {stream_views:,})")

            raw_path = None
            ass_path = None
            run_id = uuid.uuid4().hex[:6]

            # Try sampling middle ranges (30%, 45%, and 60% for long streams)
            for offset_ratio in [0.30, 0.45, 0.60]:
                if len(successful_clips) >= target_count:
                    break

                try:
                    # Ingest a 10-minute segment (600s) from the middle of gameplay (fast stream copy)
                    video_info = downloader.download_stream_segment(
                        stream_url_or_id=stream_url,
                        max_duration_sec=600,
                        custom_offset_ratio=offset_ratio
                    )
                    raw_path = video_info["file_path"]

                    # Transcribe with GPU Whisper float16
                    transcript_data = transcriber.transcribe(raw_path)
                    words = transcript_data.get("words", [])
                    if len(words) < 35:
                        logger.info(f"Insufficient dialogue ({len(words)} words) at offset {offset_ratio*100:.0f}%. Trying next offset...")
                        if raw_path and os.path.exists(raw_path):
                            os.remove(raw_path)
                        continue

                    # Attention-Seeking Transcript Analysis with Strict 50-58s Context & Buildup
                    highlight = detector.detect_highlight(transcript_data)
                    if not highlight or highlight.get("virality_score", 0) < 60 or highlight.get("duration", 0) < 48.0:
                        score = highlight.get("virality_score", 0) if highlight else 0
                        dur = highlight.get("duration", 0) if highlight else 0
                        logger.info(f"Clip not meeting 50s buildup/duration standards (Duration: {dur:.1f}s, Score: {score}/100). Advancing...")
                        if raw_path and os.path.exists(raw_path):
                            os.remove(raw_path)
                        continue

                    # We found a viral 50-58s highlight with full buildup!
                    clip_start = highlight["clip_start"]
                    clip_end = highlight["clip_end"]
                    title = highlight["title"]
                    category = highlight.get("category", "GTA6_ACTION")
                    hook_caption = highlight.get("hook_caption", title)
                    virality_score = highlight.get("virality_score", 85)
                    hook_score = highlight.get("hook_score", 8)
                    reason = highlight.get("reason", "")

                    clip_idx = len(successful_clips) + 1
                    safe_title = clean_filename(title)
                    final_filename = f"Short_{clip_idx:02d}_RATE_[_]_10_{safe_title}.mp4"

                    # Generate Hormozi ASS subtitles with Roman Hinglish transliteration
                    ass_path = str(TEMP_DIR / f"sub_{run_id}.ass")
                    sub_gen.generate_ass(
                        words=words,
                        clip_start=clip_start,
                        clip_end=clip_end,
                        output_ass_path=ass_path,
                        hook_caption=hook_caption
                    )

                    # Render vertical 9:16 video
                    logger.info(f"Rendering Short #{clip_idx} (50-58s): {final_filename} [{highlight['duration']}s]...")
                    rendered_path = renderer.render_vertical_short(
                        raw_video_path=raw_path,
                        clip_start=clip_start,
                        clip_end=clip_end,
                        ass_subtitle_path=ass_path,
                        output_filename=final_filename,
                        use_gpu=True
                    )

                    # Also copy into output/ root so dashboard can preview it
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
                        "duration_sec": highlight["duration"],
                        "hook_caption": hook_caption,
                        "virality_score": virality_score,
                        "hook_score": hook_score,
                        "reason": reason,
                        "user_rating": None,
                        "user_feedback": ""
                    }
                    successful_clips.append(clip_entry)
                    logger.info(f"SUCCESS! Created Short #{clip_idx}/{target_count}: {final_filename} ({highlight['duration']}s | Virality: {virality_score}/100)")
                    break  # Got a clip from this stream, move to next stream

                except Exception as inner_err:
                    logger.warning(f"Error processing stream offset: {inner_err}")
                finally:
                    if raw_path and os.path.exists(raw_path):
                        try:
                            os.remove(raw_path)
                        except Exception:
                            pass
                    if ass_path and os.path.exists(ass_path):
                        try:
                            os.remove(ass_path)
                        except Exception:
                            pass

    # Save Rating Sheet & JSON Feedback File
    rating_sheet_path = REVIEW_DIR / "RATING_SHEET.md"
    rating_json_path = REVIEW_DIR / "ratings.json"

    with open(rating_json_path, "w", encoding="utf-8") as f:
        json.dump(successful_clips, f, indent=2, ensure_ascii=False)

    md_lines = [
        "# Aki Sidehustle - GTA 6 High-Retention 50-60s Review & Rating Sheet",
        "",
        "Rate each 50-60s clip from 1 to 10. Your feedback calibrates the AI director for buildup, excitement pacing, and virality.",
        "",
        "| # | Video File | Category | Streamer | Duration | Hook Banner | Premise, Buildup & Payoff | Your Rating (/10) |",
        "|---|---|---|---|---|---|---|:---:|"
    ]

    for c in successful_clips:
        file_link = f"[{c['filename']}](file:///{Path(c['file_path']).as_posix()})"
        cat = c.get("category", "GTA6_ACTION")
        md_lines.append(
            f"| {c['number']} | {file_link} | `{cat}` | {c['streamer']} | **{c['duration_sec']}s** | {c['hook_caption']} | {c['reason']} | [  ] / 10 |"
        )

    md_lines.extend([
        "",
        "## How to Rate:",
        "1. Open the video directly using the links above, or view them with the video player on your Web Dashboard: [http://127.0.0.1:8000](http://127.0.0.1:8000).",
        "2. Check:",
        "   - **Gameplay Presence:** Is the game clearly visible and active?",
        "   - **Hinglish Subtitles:** Are the words clean, stylish, and Romanized?",
        "   - **Hook & Energy:** Did the first 3 seconds grab your attention?",
        "3. Write your score (e.g. `8/10`) in the table or tell me your favorite numbers!"
    ])

    rating_sheet_path.write_text("\n".join(md_lines), encoding="utf-8")
    logger.info("=" * 70)
    logger.info(f"ALL 10 REVIEW SHORTS SUCCESSFULLY GENERATED IN: {REVIEW_DIR}")
    logger.info(f"Rating Sheet written to: {rating_sheet_path}")
    logger.info("=" * 70)

if __name__ == "__main__":
    main()
