"""SideHustle - Web Dashboard & Control Center Backend

FastAPI server providing a live management UI for monitoring, configuring,
and launching clipping jobs across any niche (GTA 6, podcasts, streams, etc.).
"""

import os
import sys
import json
import shutil
import threading
import time
from pathlib import Path
from typing import Dict, Any, List, Optional
from datetime import datetime

from fastapi import FastAPI, BackgroundTasks, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

# Add project root to sys.path
ROOT_DIR = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT_DIR))

from src.utils.config import (
    TEMP_DIR,
    OUTPUT_DIR,
    TARGET_SEARCH_QUERY,
    CHUNK_DURATION_SECONDS,
    GEMINI_API_KEY,
    LOGS_DIR,
    CHROME_PROFILE_DIR
)
from contextlib import asynccontextmanager
from src.utils.logger import logger
from agent import AutoClipperAgent, PipelinePausedException
from src.evaluation.viral_classifier import ViralClassifier
from src.evaluation.benchmark_collector import BenchmarkCollector
from src.utils.file_cleanup import prune_clip_from_ratings, purge_zero_byte_mp4s
from src.analytics.channel_insights import ChannelStrategist, load_autopilot_state, save_autopilot_state

@asynccontextmanager
async def lifespan(app_instance: FastAPI):
    threading.Thread(target=_autopilot_startup_worker, daemon=True).start()
    yield

app = FastAPI(
    title="SideHustle Control Center",
    description="Local-First Autonomous Video Clipping & Multi-Platform Engine",
    version="1.0.0",
    lifespan=lifespan
)

# Mount output directory for video playback
STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

DASHBOARD_CHECKPOINT_FILE = OUTPUT_DIR / "dashboard_checkpoint.json"
SESSION_STATE_FILE = OUTPUT_DIR / "session_state.json"

# In-memory execution state
pipeline_state = {
    "is_running": False,
    "current_step": 0,
    "step_name": "Idle",
    "status": "ready",
    "details": "Ready to launch",
    "last_result": None,
    "start_time": None,
    "history": [],
    "should_cancel": False,
    "should_pause": False,
    "checkpoint": None,
}

def save_session_state(data: dict):
    """Persists active session state to disk so progress is never lost."""
    try:
        with open(SESSION_STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
    except Exception as e:
        logger.warning(f"Could not save session state: {e}")

def load_session_state() -> Optional[dict]:
    """Loads saved session state from disk."""
    if not SESSION_STATE_FILE.exists():
        if DASHBOARD_CHECKPOINT_FILE.exists():
            try:
                with open(DASHBOARD_CHECKPOINT_FILE, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
        return None
    try:
        with open(SESSION_STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None

def save_dashboard_checkpoint(data: dict):
    save_session_state(data)
    try:
        with open(DASHBOARD_CHECKPOINT_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
    except Exception as e:
        logger.warning(f"Could not save dashboard checkpoint: {e}")

def load_dashboard_checkpoint() -> Optional[dict]:
    return load_session_state()

# Load any existing checkpoint or session on startup
initial_sess = load_session_state()
if initial_sess:
    pipeline_state["checkpoint"] = initial_sess
    pipeline_state["status"] = "paused"
    pipeline_state["step_name"] = initial_sess.get("step_name", "Paused")
    s_idx = initial_sess.get("start_stream_idx", initial_sess.get("stream_idx", 1))
    s_title = initial_sess.get("stream_title", initial_sess.get("next_stream_title", "Candidate Stream"))
    pipeline_state["details"] = f"Resumable task ready: '{initial_sess.get('query_or_url', 'Task')}' (Stream #{s_idx}: {s_title[:35]}...)"

class RunRequest(BaseModel):
    query_or_url: str
    chunk_seconds: int = 600
    max_streams: int = 5
    target_clips: int = 1
    auto_upload: bool = True
    active_color: str = "&H00FFFF&"  # Yellow in BGR
    relentless_goal_mode: bool = True
    min_virality_score: int = 60

class RateRequest(BaseModel):
    filename: str
    number: Optional[int] = None
    rating: int  # 1 to 10
    feedback: Optional[str] = ""

def run_pipeline_thread(req: RunRequest, start_stream_idx: int = 1):
    global pipeline_state
    pipeline_state["is_running"] = True
    pipeline_state["should_cancel"] = False
    pipeline_state["should_pause"] = False
    pipeline_state["current_step"] = 1
    pipeline_state["step_name"] = "Starting"
    pipeline_state["status"] = "in_progress"
    goal_label = "uploaded" if req.auto_upload else "rendered"
    pipeline_state["details"] = f"Target: {req.query_or_url} (Goal: {req.target_clips} {goal_label} short(s), Min Score: {req.min_virality_score}+)"
    pipeline_state["start_time"] = time.time()

    def progress_callback(step_num: int, step_name: str, status: str, details: str, stream_idx: int = 1, stream_title: str = ""):
        if pipeline_state.get("should_cancel"):
            raise InterruptedError("Pipeline run was manually stopped by user.")
        if pipeline_state.get("should_pause"):
            raise PipelinePausedException(step_num, step_name, stream_idx, stream_title)
        pipeline_state["current_step"] = step_num
        pipeline_state["step_name"] = step_name
        pipeline_state["status"] = status
        pipeline_state["details"] = details
        # Persist session state so sudden stop or closing laptop never loses task context
        save_session_state({
            "has_session": True,
            "query_or_url": req.query_or_url,
            "chunk_seconds": req.chunk_seconds,
            "max_streams": req.max_streams,
            "target_clips": req.target_clips,
            "relentless_goal_mode": req.relentless_goal_mode,
            "min_virality_score": req.min_virality_score,
            "current_step": step_num,
            "step_name": step_name,
            "start_stream_idx": stream_idx,
            "stream_idx": stream_idx,
            "stream_title": stream_title,
            "last_step": step_name,
            "status": "in_progress",
            "details": details,
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        })

    try:
        agent = AutoClipperAgent(
            query_or_url=req.query_or_url,
            chunk_seconds=req.chunk_seconds,
            max_candidate_streams=req.max_streams,
            target_clips=req.target_clips,
            upload_after_render=req.auto_upload,
            relentless_goal_mode=req.relentless_goal_mode,
            min_virality_score=req.min_virality_score
        )
        if hasattr(agent, 'sub_gen'):
            agent.sub_gen.active_color = req.active_color

        result = agent.run(progress_callback=progress_callback, start_stream_idx=start_stream_idx)
        pipeline_state["last_result"] = result
        pipeline_state["current_step"] = 6
        pipeline_state["step_name"] = "Pipeline Complete"
        pipeline_state["status"] = "completed"
        if pipeline_state.get("start_time"):
            pipeline_state["last_elapsed_seconds"] = round(time.time() - pipeline_state["start_time"], 1)
        pipeline_state["checkpoint"] = None
        if DASHBOARD_CHECKPOINT_FILE.exists():
            try: DASHBOARD_CHECKPOINT_FILE.unlink()
            except Exception: pass
        if SESSION_STATE_FILE.exists():
            try: SESSION_STATE_FILE.unlink()
            except Exception: pass

        pipeline_state["history"].append({
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "target": req.query_or_url,
            "status": "success",
            "result": result
        })
    except PipelinePausedException as p_err:
        logger.info(f"Pipeline paused cleanly by user: {p_err}")
        pipeline_state["status"] = "paused"
        pipeline_state["step_name"] = "Paused"
        next_idx = p_err.stream_idx + 1
        chk_data = {
            "has_session": True,
            "query_or_url": req.query_or_url,
            "chunk_seconds": req.chunk_seconds,
            "max_streams": req.max_streams,
            "target_clips": req.target_clips,
            "start_stream_idx": next_idx,
            "last_step": p_err.step_name,
            "paused_stream": p_err.stream_title,
            "next_stream_title": f"Stream #{next_idx} or Next Batch Query",
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        }
        pipeline_state["checkpoint"] = chk_data
        save_dashboard_checkpoint(chk_data)
        pipeline_state["details"] = f"Job paused at {p_err.step_name}. Next up: Stream #{next_idx}. Click Resume anytime."
    except InterruptedError:
        logger.warning("Pipeline run cancelled by user request.")
        pipeline_state["status"] = "cancelled"
        pipeline_state["details"] = "Job cancelled by user."
        if SESSION_STATE_FILE.exists():
            try: SESSION_STATE_FILE.unlink()
            except Exception: pass
        if DASHBOARD_CHECKPOINT_FILE.exists():
            try: DASHBOARD_CHECKPOINT_FILE.unlink()
            except Exception: pass
    except Exception as e:
        logger.error(f"Error in pipeline run thread: {e}", exc_info=True)
        pipeline_state["status"] = "error"
        pipeline_state["details"] = str(e)
        pipeline_state["history"].append({
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "target": req.query_or_url,
            "status": "error",
            "error": str(e)
        })
    finally:
        pipeline_state["is_running"] = False
        pipeline_state["should_pause"] = False


# Favicon generator
FAVICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">
  <rect width="32" height="32" rx="8" fill="#0B0F17"/>
  <path d="M9 7L23 25M9 25L23 7" stroke="#F59E0B" stroke-width="3.5" stroke-linecap="round"/>
  <circle cx="10" cy="10" r="2.5" fill="#8B5CF6"/>
  <circle cx="22" cy="22" r="2.5" fill="#06B6D4"/>
</svg>"""

@app.get("/favicon.ico")
def serve_favicon():
    return Response(content=FAVICON_SVG, media_type="image/svg+xml")

@app.get("/api/health")
def health_check():
    return {
        "status": "healthy",
        "timestamp": datetime.now().isoformat(),
        "app": "SideHustle Control Center"
    }

@app.get("/")
def serve_dashboard():
    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=404, detail="Dashboard UI not found")
    return FileResponse(index_file)

@app.get("/api/status")
def get_status():
    elapsed = 0
    if pipeline_state["is_running"] and pipeline_state["start_time"]:
        elapsed = round(time.time() - pipeline_state["start_time"], 1)
    elif pipeline_state.get("last_elapsed_seconds"):
        elapsed = pipeline_state["last_elapsed_seconds"]

    return {
        **pipeline_state,
        "elapsed_seconds": elapsed,
        "last_elapsed_seconds": pipeline_state.get("last_elapsed_seconds", 0),
    }

@app.post("/api/run")
def trigger_run(req: RunRequest):
    global pipeline_state
    if pipeline_state["is_running"]:
        raise HTTPException(status_code=400, detail="A clipping job is already running.")

    if not req.query_or_url or not req.query_or_url.strip():
        raise HTTPException(status_code=422, detail="Search query or video URL cannot be empty.")

    thread = threading.Thread(target=run_pipeline_thread, args=(req,), daemon=True)
    thread.start()
    return {"status": "started", "target": req.query_or_url}

@app.post("/api/pause")
def pause_run():
    global pipeline_state
    if not pipeline_state["is_running"]:
        return {"status": "idle", "message": "No job currently running."}

    pipeline_state["should_pause"] = True
    pipeline_state["details"] = "Pausing job cleanly after current step..."
    return {"status": "pausing", "message": "Pause request registered."}

@app.post("/api/cancel")
def cancel_run():
    global pipeline_state
    if not pipeline_state["is_running"]:
        return {"status": "idle", "message": "No job currently running."}

    pipeline_state["should_cancel"] = True
    pipeline_state["details"] = "Cancelling job..."
    return {"status": "cancelling", "message": "Cancellation request sent."}

@app.get("/api/session")
def get_session():
    """Returns the persistent session state for the UI."""
    sess = load_session_state()
    if not sess:
        return {"has_session": False}
    return sess

@app.post("/api/session/reset")
def reset_session():
    """Clears the active session and checkpoint so user can start fresh."""
    global pipeline_state
    if SESSION_STATE_FILE.exists():
        try: SESSION_STATE_FILE.unlink()
        except Exception: pass
    if DASHBOARD_CHECKPOINT_FILE.exists():
        try: DASHBOARD_CHECKPOINT_FILE.unlink()
        except Exception: pass
    pipeline_state["checkpoint"] = None
    pipeline_state["status"] = "ready"
    pipeline_state["step_name"] = "Idle"
    pipeline_state["details"] = "Session reset. Ready for a new job."
    return {"status": "reset", "message": "Session reset successfully."}

@app.post("/api/resume")
def resume_pipeline():
    global pipeline_state
    if pipeline_state["is_running"]:
        raise HTTPException(status_code=400, detail="A job is already running.")

    sess = load_session_state() or pipeline_state.get("checkpoint") or load_dashboard_checkpoint()
    if not sess:
        raise HTTPException(status_code=404, detail="No active or paused session found to resume.")

    target_query = sess.get("query_or_url", TARGET_SEARCH_QUERY)
    start_stream = sess.get("start_stream_idx", sess.get("stream_idx", 1))

    req = RunRequest(
        query_or_url=target_query,
        chunk_seconds=sess.get("chunk_seconds", 600),
        max_streams=sess.get("max_streams", 3),
        target_clips=sess.get("target_clips", 1)
    )

    thread = threading.Thread(target=run_pipeline_thread, args=(req, start_stream), daemon=True)
    thread.start()
    return {"status": "resumed", "start_stream_idx": start_stream, "target": target_query}

@app.get("/api/logs")
def get_logs(limit: int = 150):
    log_file = LOGS_DIR / "pipeline.log"
    if not log_file.exists():
        return {"logs": ["Log file empty or not initialized yet."]}

    try:
        with open(log_file, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
            return {"logs": [line.strip() for line in lines[-limit:]]}
    except Exception as e:
        return {"logs": [f"Error reading logs: {e}"]}

@app.delete("/api/logs")
def clear_logs():
    log_file = LOGS_DIR / "pipeline.log"
    try:
        if log_file.exists():
            with open(log_file, "w", encoding="utf-8") as f:
                f.write(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] Logs cleared by user.\n")
        return {"status": "cleared"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to clear logs: {e}")

@app.get("/api/checkpoint")
def get_checkpoint():
    sess = load_session_state()
    chk_file = OUTPUT_DIR / "review_batch" / "checkpoint.json"
    batch_data = {}
    if chk_file.exists():
        try:
            with open(chk_file, "r", encoding="utf-8") as f:
                batch_data = json.load(f)
        except Exception: pass

    has_sess = sess is not None and sess.get("has_session", True)
    clips = batch_data.get("successful_clips", []) if batch_data else []
    valid_clips = [c for c in clips if Path(c.get("file_path", "")).exists()]

    return {
        "exists": has_sess or len(valid_clips) > 0,
        "has_session": has_sess,
        "session": sess,
        "completed": len(valid_clips),
        "target": batch_data.get("target_count", 5) if batch_data else 5,
        "active_target": sess.get("query_or_url") if sess else batch_data.get("active_target", "")
    }

class BatchRequest(BaseModel):
    count: int = 20
    query: Optional[str] = None
    clean_previous: bool = False

@app.post("/api/batch/run")
def trigger_batch_run(req: BatchRequest = BatchRequest()):
    global pipeline_state
    if pipeline_state["is_running"]:
        raise HTTPException(status_code=400, detail="A job is already running.")

    from scripts.generate_review_batch import generate_batch

    def run_batch_thread():
        global pipeline_state
        pipeline_state["is_running"] = True
        pipeline_state["should_cancel"] = False
        pipeline_state["current_step"] = 1
        pipeline_state["step_name"] = "Running 20-Clip Review Batch"
        pipeline_state["status"] = "in_progress"
        pipeline_state["details"] = f"Harvesting {req.count} clips across 5 live streams..."
        pipeline_state["start_time"] = time.time()

        def batch_callback(step: int, step_name: str, details: str, status: str = "in_progress"):
            global pipeline_state
            pipeline_state["current_step"] = step
            pipeline_state["step_name"] = step_name
            pipeline_state["details"] = details
            pipeline_state["status"] = status

        try:
            generate_batch(
                target_count=req.count,
                custom_query_or_urls=req.query,
                clean_previous=req.clean_previous,
                progress_callback=batch_callback
            )
            pipeline_state["status"] = "completed"
            pipeline_state["details"] = f"Batch of {req.count} shorts generated successfully!"
        except Exception as err:
            logger.error(f"Error running batch: {err}")
            pipeline_state["status"] = "error"
            pipeline_state["details"] = str(err)
        finally:
            pipeline_state["is_running"] = False

    t = threading.Thread(target=run_batch_thread, daemon=True)
    t.start()
    return {"status": "started", "target_count": req.count}

@app.post("/api/batch/resume")
def resume_batch_job(count: int = 20):
    global pipeline_state
    if pipeline_state["is_running"]:
        raise HTTPException(status_code=400, detail="A job is already running.")

    from scripts.generate_review_batch import generate_batch

    def run_batch_thread():
        global pipeline_state
        pipeline_state["is_running"] = True
        pipeline_state["should_cancel"] = False
        pipeline_state["current_step"] = 1
        pipeline_state["step_name"] = "Resuming Batch"
        pipeline_state["status"] = "in_progress"
        pipeline_state["details"] = f"Resuming {count}-clip batch from saved checkpoint..."
        pipeline_state["start_time"] = time.time()

        def batch_callback(step: int, step_name: str, details: str, status: str = "in_progress"):
            global pipeline_state
            pipeline_state["current_step"] = step
            pipeline_state["step_name"] = step_name
            pipeline_state["details"] = details
            pipeline_state["status"] = status

        try:
            generate_batch(target_count=count, clean_previous=False, progress_callback=batch_callback)
            pipeline_state["status"] = "completed"
            pipeline_state["details"] = f"Batch of {count} clips completed successfully!"
        except Exception as err:
            logger.error(f"Error resuming batch: {err}")
            pipeline_state["status"] = "error"
            pipeline_state["details"] = str(err)
        finally:
            pipeline_state["is_running"] = False

    t = threading.Thread(target=run_batch_thread, daemon=True)
    t.start()
    return {"status": "resumed", "target_count": count}

@app.get("/api/upload/eligible")
def get_eligible_uploads(min_rating: int = 7):
    from src.upload.daily_publisher import DailyPublisher
    pub = DailyPublisher()
    eligible = pub.get_eligible_clips(min_rating=min_rating)
    return {"eligible": eligible, "count": len(eligible)}

@app.post("/api/upload/daily")
def trigger_daily_upload(limit: int = 5, min_rating: int = 7):
    global pipeline_state
    if pipeline_state["is_running"]:
        raise HTTPException(status_code=400, detail="Another job is currently running.")

    from src.upload.daily_publisher import DailyPublisher

    def run_upload_thread():
        global pipeline_state
        pipeline_state["is_running"] = True
        pipeline_state["current_step"] = 6
        pipeline_state["step_name"] = "YouTube Scheduling"
        pipeline_state["status"] = "in_progress"
        pipeline_state["details"] = "Publishing top-rated shorts to YouTube Studio..."
        pipeline_state["start_time"] = time.time()
        try:
            pub = DailyPublisher()
            results = pub.publish_today_batch(limit=limit, min_rating=min_rating)
            pipeline_state["status"] = "completed"
            pipeline_state["details"] = f"Scheduled {len(results)} viral short(s) for tonight's US Peak Hours!"
        except Exception as err:
            logger.error(f"Error publishing daily batch: {err}")
            pipeline_state["status"] = "error"
            pipeline_state["details"] = str(err)
        finally:
            pipeline_state["is_running"] = False

    t = threading.Thread(target=run_upload_thread, daemon=True)
    t.start()
    return {"status": "started", "message": f"Daily upload job initiated (limit: {limit})."}

REVIEW_DIR = OUTPUT_DIR / "review_batch"

def prune_clip_from_ratings(filename: str, clip_number: Optional[int] = None):
    """Helper to remove a deleted clip from ratings.json, checkpoint.json and RATING_SHEET.md."""
    clean_name = Path(filename).name
    ratings_file = REVIEW_DIR / "ratings.json"
    chk_file = REVIEW_DIR / "checkpoint.json"

    if ratings_file.exists():
        try:
            with open(ratings_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            new_data = [
                c for c in data 
                if c.get("filename") != clean_name and (clip_number is None or c.get("number") != clip_number)
            ]
            if len(new_data) != len(data):
                with open(ratings_file, "w", encoding="utf-8") as f:
                    json.dump(new_data, f, indent=2, ensure_ascii=False)
                try:
                    from scripts.generate_review_batch import update_rating_files
                    update_rating_files(new_data)
                except Exception:
                    pass
        except Exception as e:
            logger.warning(f"Could not prune from ratings.json: {e}")

    if chk_file.exists():
        try:
            with open(chk_file, "r", encoding="utf-8") as f:
                chk = json.load(f)
            if "successful_clips" in chk:
                chk["successful_clips"] = [
                    c for c in chk["successful_clips"]
                    if c.get("filename") != clean_name and (clip_number is None or c.get("number") != clip_number)
                ]
                with open(chk_file, "w", encoding="utf-8") as f:
                    json.dump(chk, f, indent=2, ensure_ascii=False)
        except Exception as e:
            logger.warning(f"Could not prune from checkpoint.json: {e}")

@app.get("/api/reviews")
def get_review_clips():
    """Returns all review batch clips and their ratings. Prunes missing/deleted files automatically."""
    purge_zero_byte_mp4s()
    ratings_file = REVIEW_DIR / "ratings.json"
    clips = []
    valid_data = []
    file_pruned = False

    if ratings_file.exists():
        try:
            with open(ratings_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            for item in data:
                fn = item.get("filename")
                fpath_str = item.get("file_path")
                p = Path(fpath_str) if fpath_str else (REVIEW_DIR / fn if fn else None)
                if not p or not p.exists():
                    p = REVIEW_DIR / fn if fn else None
                if not p or not p.exists():
                    p = OUTPUT_DIR / fn if fn else None

                # Only include clips where the actual video file exists on disk and is non-empty
                if p and p.exists() and p.is_file() and p.stat().st_size > 1024:
                    stat = p.stat()
                    item["size_mb"] = round(stat.st_size / (1024 * 1024), 2)
                    item["url"] = f"/api/review-video/{fn}"
                    clips.append(item)
                    valid_data.append(item)
                else:
                    # File was manually deleted by user or auto-cleaned up post-upload
                    file_pruned = True

            # If user deleted files manually from disk, keep ratings.json & sheet in sync
            if file_pruned:
                logger.info(f"Auto-pruning {len(data) - len(valid_data)} manually deleted video(s) from ratings.json")
                with open(ratings_file, "w", encoding="utf-8") as f:
                    json.dump(valid_data, f, indent=2, ensure_ascii=False)
                try:
                    from scripts.generate_review_batch import update_rating_files
                    update_rating_files(valid_data)
                except Exception:
                    pass
        except Exception as e:
            logger.warning(f"Error reading ratings.json: {e}")

    # Also discover any MP4 in review_batch that might not be in ratings.json
    if REVIEW_DIR.exists():
        existing_filenames = {c.get("filename") for c in clips}
        for f in sorted(REVIEW_DIR.glob("*.mp4")):
            if f.name not in existing_filenames and f.is_file() and f.stat().st_size > 1024:
                stat = f.stat()
                clips.append({
                    "number": len(clips) + 1,
                    "filename": f.name,
                    "title": f.name.replace(".mp4", "").replace("_", " "),
                    "duration_sec": 55.0,
                    "size_mb": round(stat.st_size / (1024 * 1024), 2),
                    "url": f"/api/review-video/{f.name}",
                    "user_rating": None,
                    "user_feedback": "",
                    "hook_caption": "Viral Moment",
                    "reason": "Test clip generated for quality review."
                })
    return {"reviews": clips}

@app.get("/api/review-video/{filename}")
def stream_review_video(filename: str):
    clean_name = Path(filename).name
    file_path = REVIEW_DIR / clean_name
    if not file_path.exists():
        file_path = OUTPUT_DIR / clean_name
    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(status_code=404, detail="Review video not found")
    return FileResponse(file_path, media_type="video/mp4", content_disposition_type="inline")

@app.delete("/api/reviews")
def clear_all_reviews():
    """Deletes all test clips, clears ratings.json, checkpoint.json and RATING_SHEET.md."""
    deleted_count = 0
    if REVIEW_DIR.exists():
        for f in list(REVIEW_DIR.glob("*.mp4")):
            try:
                f.unlink()
                deleted_count += 1
            except Exception as e:
                logger.warning(f"Could not delete {f}: {e}")

    ratings_file = REVIEW_DIR / "ratings.json"
    chk_file = REVIEW_DIR / "checkpoint.json"
    sheet_file = REVIEW_DIR / "RATING_SHEET.md"

    try:
        with open(ratings_file, "w", encoding="utf-8") as f:
            json.dump([], f)
    except Exception:
        pass

    try:
        with open(chk_file, "w", encoding="utf-8") as f:
            json.dump({"successful_clips": [], "current_stream_idx": 0}, f)
    except Exception:
        pass

    try:
        with open(sheet_file, "w", encoding="utf-8") as f:
            f.write("# SideHustle — Quality Rating & Evaluation Sheet\n\n**Total Clips:** 0 | **Rated:** 0\n\n*No test clips currently in review batch.*")
    except Exception:
        pass

    logger.info(f"Cleared all {deleted_count} test clips and reset rating sheets.")
    return {"status": "cleared", "deleted_count": deleted_count}

@app.delete("/api/review/{identifier}")
def delete_review_clip(identifier: str):
    """Deletes a review clip by number or filename and purges rating card permanently."""
    clip_num = int(identifier) if identifier.isdigit() else None
    clean_name = Path(identifier).name
    target_filename = clean_name
    ratings_file = REVIEW_DIR / "ratings.json"

    if ratings_file.exists():
        try:
            with open(ratings_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            for c in data:
                if (clip_num and c.get("number") == clip_num) or c.get("filename") == clean_name:
                    target_filename = c.get("filename", clean_name)
                    clip_num = c.get("number", clip_num)
                    break
        except Exception:
            pass

    deleted = False
    for target_dir in [REVIEW_DIR, OUTPUT_DIR]:
        candidate_file = target_dir / target_filename
        if candidate_file.exists() and candidate_file.is_file():
            try:
                candidate_file.unlink()
                deleted = True
            except Exception as e:
                logger.error(f"Error removing {candidate_file}: {e}")

    prune_clip_from_ratings(target_filename, clip_number=clip_num)
    logger.info(f"User deleted review clip #{clip_num} ({target_filename})")
    return {"status": "deleted", "filename": target_filename, "number": clip_num}

@app.post("/api/rate")
def submit_rating(req: RateRequest):
    ratings_file = REVIEW_DIR / "ratings.json"
    chk_file = REVIEW_DIR / "checkpoint.json"

    if req.rating < 1 or req.rating > 10:
        raise HTTPException(status_code=400, detail="Rating must be between 1 and 10.")

    clean_name = Path(req.filename).name

    # 1. Update ratings.json
    if ratings_file.exists():
        try:
            with open(ratings_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            for item in data:
                if item.get("filename") == clean_name or (req.number and item.get("number") == req.number):
                    item["user_rating"] = req.rating
                    if req.feedback:
                        item["user_feedback"] = req.feedback
                    break
            with open(ratings_file, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
        except Exception as e:
            logger.error(f"Error updating ratings.json: {e}")

    # 2. Update checkpoint.json if exists
    if chk_file.exists():
        try:
            with open(chk_file, "r", encoding="utf-8") as f:
                chk = json.load(f)
            for item in chk.get("successful_clips", []):
                if item.get("filename") == clean_name or (req.number and item.get("number") == req.number):
                    item["user_rating"] = req.rating
                    if req.feedback:
                        item["user_feedback"] = req.feedback
                    break
            with open(chk_file, "w", encoding="utf-8") as f:
                json.dump(chk, f, indent=2, ensure_ascii=False)
        except Exception as e:
            logger.error(f"Error updating checkpoint.json: {e}")

    # 3. Regenerate RATING_SHEET.md
    try:
        from scripts.generate_review_batch import update_rating_files
        if ratings_file.exists():
            with open(ratings_file, "r", encoding="utf-8") as f:
                clips = json.load(f)
            update_rating_files(clips)
    except Exception as e:
        logger.warning(f"Could not update RATING_SHEET.md: {e}")

    return {"status": "success", "filename": clean_name, "rating": req.rating, "feedback": req.feedback}

def get_total_shorts_stats() -> dict:
    """Calculates total shorts produced (stored locally + scheduled/uploaded to YouTube)."""
    local_count = 0
    if OUTPUT_DIR.exists():
        local_count += len([f for f in OUTPUT_DIR.glob("*.mp4") if f.is_file()])
    if (OUTPUT_DIR / "review_batch").exists():
        local_count += len([f for f in (OUTPUT_DIR / "review_batch").glob("*.mp4") if f.is_file()])

    daily_tracker = ROOT_DIR / "logs" / "daily_uploads.json"
    uploaded_today = 0
    uploaded_lifetime = 0
    if daily_tracker.exists():
        try:
            with open(daily_tracker, "r", encoding="utf-8") as f:
                d = json.load(f)
                today_str = datetime.now().strftime("%Y-%m-%d")
                uploaded_today = int(d.get(today_str, 0))
                uploaded_lifetime = int(sum(d.values()))
        except Exception:
            pass

    # Prefer live YouTube channel total (if cached/available) over raw tracker sum so deleted videos don't inflate count
    yt_total = None
    insights_cache = OUTPUT_DIR / "channel_insights_cache.json"
    if insights_cache.exists():
        try:
            with open(insights_cache, "r", encoding="utf-8") as f:
                c_data = json.load(f)
            if c_data.get("connected"):
                yt_total = c_data.get("channel", {}).get("total_on_channel") or len(c_data.get("videos", []))
        except Exception:
            pass

    total_yt = yt_total if yt_total is not None else uploaded_lifetime
    return {
        "local_count": local_count,
        "uploaded_today": uploaded_today,
        "uploaded_lifetime": total_yt,
        "total_generated": local_count + total_yt
    }

@app.get("/api/videos")
def list_videos():
    videos = []
    if OUTPUT_DIR.exists():
        for f in sorted(OUTPUT_DIR.glob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True):
            stat = f.stat()
            videos.append({
                "filename": f.name,
                "size_mb": round(stat.st_size / (1024 * 1024), 2),
                "modified": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                "url": f"/api/video/{f.name}"
            })
    stats = get_total_shorts_stats()
    return {
        "videos": videos,
        "total_shorts_count": stats["total_generated"],
        "uploaded_today": stats["uploaded_today"],
        "uploaded_lifetime": stats["uploaded_lifetime"],
        "local_count": stats["local_count"]
    }

@app.get("/api/video/{filename}")
def stream_video(filename: str):
    clean_name = Path(filename).name
    file_path = OUTPUT_DIR / clean_name
    if not file_path.exists():
        file_path = REVIEW_DIR / clean_name
    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(status_code=404, detail="Video not found")
    return FileResponse(file_path, media_type="video/mp4", content_disposition_type="inline")

@app.delete("/api/video/{filename}")
def delete_video(filename: str):
    clean_name = Path(filename).name
    deleted = False

    # Check and remove from OUTPUT_DIR / REVIEW_DIR (retry briefly if Windows file handle is closing)
    lock_error = None
    for target_p in (OUTPUT_DIR / clean_name, REVIEW_DIR / clean_name):
        if target_p.exists() and target_p.is_file():
            for attempt in range(4):
                try:
                    target_p.unlink()
                    deleted = True
                    break
                except PermissionError as pe:
                    lock_error = pe
                    time.sleep(0.25)
                except Exception as e:
                    logger.error(f"Error removing {target_p}: {e}")
                    lock_error = e
                    break

    # Remove from ratings.json, checkpoint.json and RATING_SHEET.md
    prune_clip_from_ratings(clean_name)

    if not deleted:
        if lock_error:
            raise HTTPException(status_code=409, detail=f"File is locked by another process: {lock_error}")
        raise HTTPException(status_code=404, detail="Video file not found")

    logger.info(f"User deleted video file: {clean_name}")
    return {"status": "deleted", "filename": clean_name}


class DirectUploadRequest(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None


@app.post("/api/video/{filename}/upload")
def upload_local_video_direct(filename: str, req: Optional[DirectUploadRequest] = None):
    """Directly uploads a local Output Gallery .mp4 to YouTube via PublishingQueue & YouTube Data API v3."""
    clean_name = Path(filename).name
    target_p = OUTPUT_DIR / clean_name
    if not target_p.exists() or not target_p.is_file():
        raise HTTPException(status_code=404, detail=f"Video file not found: {clean_name}")

    from src.upload.publishing_queue import PublishingQueue
    from src.upload.youtube_api import YouTubeAPIScheduler, CLIENT_SECRETS_FILE, TOKEN_FILE

    if not TOKEN_FILE.exists() and not CLIENT_SECRETS_FILE.exists():
        raise HTTPException(status_code=400, detail="YouTube API not configured (missing token.json / client_secrets.json).")

    body = req or DirectUploadRequest()
    title = (body.title or "").strip()
    description = (body.description or "").strip()
    if not title:
        # Derive a clean readable title from filename when user clicks one-click upload
        stem = target_p.stem.replace("_", " ").replace("-", " ").strip()
        title = f"{stem[:80]} #Shorts"
    if not description:
        description = "Uploaded directly from SideHustle Studio.\n\n#Shorts #Trending"

    pub_queue = PublishingQueue()
    job = pub_queue.create_job(
        video_path=str(target_p.resolve()),
        title=title,
        description=description,
        engagement_comment="",
        source_video_id=target_p.stem,
        content_pillar="",
        presentation_format="short_commentary",
        initial_state="READY_TO_UPLOAD",
    )
    api_scheduler = YouTubeAPIScheduler()
    res = pub_queue.process_job(job["job_id"], uploader=api_scheduler, delete_after_verify=True)
    status = res.get("status", "unknown")
    j_out = res.get("job") or {}
    return {
        "status": status,
        "filename": clean_name,
        "job_id": job["job_id"],
        "youtube_video_id": j_out.get("youtube_video_id", ""),
        "youtube_url": j_out.get("youtube_url", ""),
        "message": j_out.get("last_error") or f"Upload status: {status}",
    }

@app.get("/api/system")
def get_system_metrics():
    """Returns dynamic disk usage, real hardware telemetry, and active engine config."""
    from src.core.resource_manager import ResourceManager
    from src.utils.config import (
        WHISPER_MODEL_SIZE,
        WHISPER_DEVICE,
        WHISPER_COMPUTE_TYPE,
        TTS_ENGINE,
        CHATTERBOX_MODEL_VARIANT,
    )

    def get_folder_size_mb(path: Path) -> float:
        if not path.exists():
            return 0.0
        total = sum(f.stat().st_size for f in path.glob('**/*') if f.is_file())
        return round(total / (1024 * 1024), 2)

    disk_info = shutil.disk_usage(ROOT_DIR)
    free_gb = round(disk_info.free / (1024 ** 3), 1)
    total_gb = round(disk_info.total / (1024 ** 3), 1)

    gpu = ResourceManager.get_gpu_status()
    ram = ResourceManager.get_ram_status()
    if gpu and gpu.get("name"):
        gpu_model = gpu["name"]
        gpu_short = (
            gpu_model
            .replace("NVIDIA GeForce ", "")
            .replace("NVIDIA ", "")
            .replace(" Laptop GPU", "")
            .replace(" GPU", "")
            .strip()
        )
        vram_gb = round(float(gpu.get("vram_total_mb") or 0) / 1024.0)
        has_cuda = True
    else:
        gpu_model = "CPU Only (No NVIDIA GPU detected)"
        gpu_short = "CPU Only"
        vram_gb = 0
        has_cuda = False

    tts_label = f"{TTS_ENGINE.title()} ({CHATTERBOX_MODEL_VARIANT})" if TTS_ENGINE.lower() == "chatterbox" else TTS_ENGINE.title()

    return {
        "temp_size_mb": get_folder_size_mb(TEMP_DIR),
        "output_size_mb": get_folder_size_mb(OUTPUT_DIR),
        "disk_free_gb": free_gb,
        "disk_total_gb": total_gb,
        "gpu_model": gpu_model,
        "gpu_short": gpu_short,
        "gpu_vram_gb": vram_gb,
        "vram_total_mb": gpu.get("vram_total_mb") if gpu else None,
        "vram_used_mb": gpu.get("vram_used_mb") if gpu else None,
        "vram_free_mb": gpu.get("vram_free_mb") if gpu else None,
        "gpu_temp_c": gpu.get("temp_c") if gpu else None,
        "has_cuda": has_cuda,
        "ram_total_gb": ram.get("total_gb") if ram else None,
        "ram_available_gb": ram.get("available_gb") if ram else None,
        "whisper_model": WHISPER_MODEL_SIZE,
        "whisper_device": WHISPER_DEVICE if has_cuda else "cpu",
        "whisper_compute_type": WHISPER_COMPUTE_TYPE if has_cuda else "int8",
        "tts_engine": TTS_ENGINE,
        "tts_label": tts_label,
        "profile_dir": str(CHROME_PROFILE_DIR),
        "chrome_profile_exists": CHROME_PROFILE_DIR.exists(),
    }


@app.get("/api/pipeline/decisions")
def get_pipeline_decisions(limit: int = 25):
    """Returns recent content decision records explaining why clips were chosen, skipped, or blocked."""
    dec_file = LOGS_DIR / "pipeline_decisions.json"
    if not dec_file.exists():
        return {"decisions": [], "total": 0}
    try:
        items = json.loads(dec_file.read_text(encoding="utf-8"))
        if not isinstance(items, list):
            items = []
    except Exception:
        items = []
    lim = max(1, min(100, int(limit)))
    return {"decisions": list(reversed(items[-lim:])), "total": len(items)}


@app.get("/api/intelligence/query-selector")
def get_query_selector_validation(format_filter: Optional[str] = None):
    """Returns live query-to-upload attribution, bucket performance, window counts, and rollback status."""
    from src.intelligence.query_selector import AdaptiveQuerySelector, QUERY_SELECTION_HISTORY_FILE, SHADOW_TEST_RESULTS_FILE
    qs = AdaptiveQuerySelector()
    report = qs.generate_attribution_report(format_filter=format_filter)
    recent_sel: List[Dict[str, Any]] = []
    if QUERY_SELECTION_HISTORY_FILE.exists():
        try:
            loaded = json.loads(QUERY_SELECTION_HISTORY_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                recent_sel = list(reversed(loaded[-15:]))
        except Exception:
            pass
    shadow: Optional[Dict[str, Any]] = None
    if SHADOW_TEST_RESULTS_FILE.exists():
        try:
            shadow = json.loads(SHADOW_TEST_RESULTS_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    report["recent_selections"] = recent_sel
    report["last_shadow_test"] = shadow
    return report


@app.get("/api/production/qa")
def get_production_qa_status():
    """Returns live automated VideoQA reports and available versioned editing style profiles."""
    from src.media_foundation.video_qa import VideoQAAgent
    from src.media_foundation.style_engine import AdaptiveStyleEngine
    return {
        "qa": VideoQAAgent().get_summary(limit=15),
        "style_profiles": AdaptiveStyleEngine().list_profiles(),
    }


@app.get("/api/longform/dossiers")
def get_longform_dossiers(limit: int = 10):
    """Returns persisted long-form research dossiers with traceable sources and claims."""
    from src.intelligence.longform_research import LongFormResearchAgent
    return {"dossiers": LongFormResearchAgent().list_dossiers(limit=limit)}


@app.post("/api/longform/research")
def trigger_longform_research(payload: Optional[Dict[str, Any]] = None):
    """Builds a research dossier for a provided topic or the current weekly long-form topic."""
    from src.intelligence.longform_research import LongFormResearchAgent
    from src.intelligence.weekly_longform import WeeklyLongFormScheduler
    body = payload or {}
    topic = str(body.get("topic") or "").strip()
    opp_id = str(body.get("opportunity_id") or "")
    if not topic:
        plan = WeeklyLongFormScheduler().get_weekly_status().get("plan") or {}
        topic = str(plan.get("topic") or "").strip()
        opp_id = str(plan.get("opportunity_id") or "")
    if not topic:
        raise HTTPException(status_code=400, detail="No topic provided and no weekly long-form topic planned.")
    return LongFormResearchAgent().build_research_dossier(topic=topic, opportunity_id=opp_id, fetch_external=True)


@app.get("/api/experiments/report")
def get_experiments_monitor_report():
    """Unified live report of all experimental queries, urgent news, content experiments, and long-form progress."""
    from src.upload.youtube_api import MAX_DAILY_UPLOADS
    from src.intelligence.query_selector import QUERY_SELECTION_HISTORY_FILE, URGENT_NEWS_QUEUE_FILE
    from src.intelligence.longform_research import LongFormResearchAgent
    from src.intelligence.weekly_longform import WeeklyLongFormScheduler
    from src.analytics.growth_db import GrowthDatabase

    ap_state = load_autopilot_state()
    base_target = int(ap_state.get("daily_target", 8))

    buckets: Dict[str, int] = {}
    recent_exp_queries: List[Dict[str, Any]] = []
    if QUERY_SELECTION_HISTORY_FILE.exists():
        try:
            qhist = json.loads(QUERY_SELECTION_HISTORY_FILE.read_text(encoding="utf-8"))
            if isinstance(qhist, list):
                for item in qhist:
                    b = str(item.get("bucket") or "unknown")
                    buckets[b] = buckets.get(b, 0) + 1
                recent_exp_queries = [
                    x for x in reversed(qhist)
                    if x.get("bucket") in ("experimental", "urgent_news")
                ][:8]
        except Exception:
            pass

    urgent_count = 0
    if URGENT_NEWS_QUEUE_FILE.exists():
        try:
            uq = json.loads(URGENT_NEWS_QUEUE_FILE.read_text(encoding="utf-8"))
            urgent_count = len(uq) if isinstance(uq, list) else 0
        except Exception:
            pass

    gdb = GrowthDatabase()
    conn = gdb._connect()
    try:
        ce_cnt = int(conn.execute("SELECT COUNT(*) FROM content_experiments").fetchone()[0])
        pe_cnt = int(conn.execute("SELECT COUNT(*) FROM published_experiments").fetchone()[0])
        lf_vids = int(conn.execute("SELECT COUNT(*) FROM longform_videos").fetchone()[0])
    except Exception:
        ce_cnt, pe_cnt, lf_vids = 0, 0, 0
    finally:
        conn.close()

    lf_status = WeeklyLongFormScheduler().get_weekly_status()
    dossiers = LongFormResearchAgent().list_dossiers(limit=3)

    return {
        "daily_base_target": base_target,
        "daily_upload_cap_with_experiments": MAX_DAILY_UPLOADS,
        "experiment_headroom": max(0, MAX_DAILY_UPLOADS - base_target),
        "query_selection_buckets": buckets,
        "recent_experimental_queries": recent_exp_queries,
        "urgent_news_queue_count": urgent_count,
        "content_experiments_count": ce_cnt,
        "published_experiments_count": pe_cnt,
        "longform": {
            "published_videos": lf_vids,
            "current_week": lf_status.get("current_week"),
            "plan": lf_status.get("plan"),
            "dossiers_count": len(dossiers),
            "latest_dossier": {
                "topic": dossiers[0]["topic"],
                "completion_status": dossiers[0]["completion_status"],
                "adaptive_duration_min": dossiers[0]["adaptive_duration_min"],
                "selected_angle": dossiers[0]["selected_angle"],
                "sources_count": len(dossiers[0]["sources"]),
            } if dossiers else None,
        },
        "honest_note": "Base clips = 8/day; experiments/urgent news/long-form run on top up to cap (12/day). Long-form video assembly is not automated yet (research dossier only).",
    }

class CalibrateRequest(BaseModel):
    query: str = "viral podcast debate and reaction shorts"
    viral_count: int = 3
    non_viral_count: int = 3

calibration_state = {
    "is_calibrating": False,
    "status": "idle",
    "details": "Empirical benchmark model loaded",
    "last_result": None
}

_cached_viral_classifier = None

def get_cached_classifier():
    global _cached_viral_classifier
    if _cached_viral_classifier is None:
        _cached_viral_classifier = ViralClassifier()
    return _cached_viral_classifier

@app.get("/api/benchmark/stats")
def get_benchmark_stats():
    """Returns real-world YouTube Shorts benchmark metrics and contrastive calibration data."""
    try:
        classifier = get_cached_classifier()
        corpus = classifier.corpus
        viral_items = [c for c in corpus if c.get("classification") == "VIRAL"]
        non_viral_items = [c for c in corpus if c.get("classification") == "NON_VIRAL"]

        return {
            "status": "calibrated",
            "total_corpus": len(corpus),
            "viral_count": len(viral_items),
            "non_viral_count": len(non_viral_items),
            "viral_wpm_target": round(classifier.viral_wpm_target, 1),
            "viral_max_latency": round(classifier.viral_max_latency, 2),
            "viral_min_3s_words": round(classifier.viral_min_3s_words, 1),
            "viral_max_pause": round(classifier.viral_max_pause, 2),
            "non_viral_wpm_mean": round(classifier.non_viral_wpm_mean, 1),
            "non_viral_latency_mean": round(classifier.non_viral_latency_mean, 2),
            "samples": corpus[:8],
            "calibration_state": calibration_state
        }
    except Exception as e:
        logger.error(f"Error fetching benchmark stats: {e}")
        return {
            "status": "error",
            "error": str(e),
            "total_corpus": 0,
            "calibration_state": calibration_state
        }

@app.post("/api/benchmark/calibrate")
def run_benchmark_calibration(req: CalibrateRequest):
    """Triggers background harvesting of YouTube Shorts to update the empirical benchmark model."""
    global calibration_state
    if calibration_state["is_calibrating"]:
        raise HTTPException(status_code=400, detail="Empirical calibration is already in progress.")

    def calibrate_worker():
        global calibration_state
        calibration_state["is_calibrating"] = True
        calibration_state["status"] = "in_progress"
        calibration_state["details"] = f"Harvesting & transcribing sample shorts for: '{req.query}'..."
        try:
            collector = BenchmarkCollector()
            corpus = collector.harvest_shorts(
                query=req.query,
                viral_count=req.viral_count,
                non_viral_count=req.non_viral_count
            )
            calibration_state["status"] = "completed"
            calibration_state["details"] = f"Empirical calibration complete! Corpus updated to {len(corpus)} shorts."
        except Exception as e:
            logger.error(f"Error during benchmark calibration: {e}")
            calibration_state["status"] = "error"
            calibration_state["details"] = str(e)
        finally:
            calibration_state["is_calibrating"] = False

    t = threading.Thread(target=calibrate_worker, daemon=True)
    t.start()
    return {"status": "started", "query": req.query}

class AutopilotConfigRequest(BaseModel):
    enabled: Optional[bool] = None
    daily_target: Optional[int] = None
    min_virality_score: Optional[int] = None
    auto_upload: Optional[bool] = None

_AUTOPILOT_LOCK = threading.Lock()


def trigger_autopilot_job(force: bool = False) -> Dict[str, Any]:
    """Checks YouTube channel insights + today's uploads and launches an all-rounder batch if needed."""
    global pipeline_state
    with _AUTOPILOT_LOCK:
        state = load_autopilot_state()
        if not force and not state.get("enabled", True):
            return {"status": "disabled", "message": "Autopilot is turned off."}
        if pipeline_state["is_running"]:
            return {"status": "busy", "message": "A clipping job is already running."}

        try:
            from src.core import ResourceManager
            rm = ResourceManager()
            if rm.is_emergency_stopped():
                msg = "Autopilot paused: Emergency stop is active."
                logger.info(f"[Autopilot] {msg}")
                return {"status": "paused_emergency_stop", "message": msg}
            lock_owner = rm.get_heavy_lock_owner()
            if lock_owner:
                return {"status": "busy", "message": f"Sequential heavy workload active ({lock_owner})."}
        except Exception:
            pass

        daily_target = int(state.get("daily_target", 3))
        try:
            from src.core.mission_controller import DailyMissionController
            mc = DailyMissionController()
            cycle = mc.run_cycle(daily_target=daily_target)
            report = cycle.get("report", {})
            if cycle.get("action") == "processed_pending_upload":
                pipeline_state["details"] = f"Processed pending upload job ({report.get('published_today', 0)}/{daily_target} verified)."
            if not force and report.get("recommended_action") == "goal_met_standby":
                msg = report.get("reason", f"Daily Goal Met ({report.get('published_today')}/{daily_target}).")
                pipeline_state["details"] = msg
                return {"status": "goal_met", "today_done": report.get("published_today", 0), "daily_target": daily_target, "message": msg}
            if not force and report.get("recommended_action") in ("wait_for_resources", "wait_for_network", "run_light_research_only"):
                pipeline_state["details"] = report.get("reason", "Waiting for resources.")
                return {"status": report["recommended_action"], "message": report.get("reason"), "report": report}
        except Exception as mc_err:
            logger.debug(f"[MissionController] Pre-flight skipped: {mc_err}")

        from src.upload.youtube_api import YouTubeAPIScheduler
        local_today = int(YouTubeAPIScheduler().get_today_upload_count() or 0)
        daily_target = int(state.get("daily_target", 3))
        if not force and local_today >= daily_target:
            msg = f"Daily Goal Met ({local_today}/{daily_target} scheduled). Autopilot standing by."
            pipeline_state["details"] = msg
            return {"status": "goal_met", "today_done": local_today, "daily_target": daily_target, "message": msg}

        strategist = ChannelStrategist()
        insights = strategist.fetch_channel_insights(force_refresh=force)
        today_done = max(
            int(insights.get("today_youtube_count", 0) or 0),
            local_today,
        )
        remaining = max(0, daily_target - today_done)

        if remaining <= 0 and not force:
            msg = f"Daily Goal Met ({today_done}/{daily_target} scheduled). Autopilot standing by."
            logger.info(f"[Autopilot] {msg}")
            pipeline_state["details"] = msg
            return {"status": "goal_met", "today_done": today_done, "daily_target": daily_target, "message": msg}

        clips_to_run = remaining if remaining > 0 else 1
        chosen = strategist.pick_next_autopilot_target(insights)
        req = RunRequest(
            query_or_url=chosen["query"],
            chunk_seconds=CHUNK_DURATION_SECONDS,
            max_streams=5,
            target_clips=clips_to_run,
            auto_upload=bool(state.get("auto_upload", True)),
            relentless_goal_mode=True,
            min_virality_score=int(state.get("min_virality_score", 60)),
        )
        pipeline_state["is_running"] = True
        pipeline_state["stop_requested"] = False
        logger.info(
            f"[Autopilot] Launching all-rounder batch ({clips_to_run} short(s)) | "
            f"Niche: {chosen['niche']} | Query: '{chosen['query']}'"
        )
        t = threading.Thread(target=run_pipeline_thread, args=(req,), daemon=True)
        t.start()
        return {
            "status": "started",
            "niche": chosen["niche"],
            "query": chosen["query"],
            "reason": chosen.get("reason", ""),
            "target_clips": clips_to_run,
            "today_done": today_done,
            "daily_target": daily_target,
        }


def _autopilot_startup_worker():
    """Runs after dashboard boot and periodically (every 15 min) auto-fills remaining daily upload quota."""
    time.sleep(3.5)
    try:
        from src.core import CoreIdleWorker
        CoreIdleWorker(interval_sec=60.0).start()
    except Exception as cw_err:
        logger.debug(f"[SideHustleCore] Idle worker init skipped: {cw_err}")

    first_pass = True
    while True:
        try:
            if first_pass and load_session_state():
                logger.info("[Autopilot] Existing paused session found; skipping initial auto-launch so user can Resume.")
            else:
                trigger_autopilot_job(force=False)
        except Exception as e:
            logger.warning(f"[Autopilot] Periodic check failed: {e}")
        first_pass = False
        time.sleep(900)  # Re-check every 15 minutes for remaining daily slots or new day rollover

@app.get("/api/insights")
def get_channel_insights():
    strategist = ChannelStrategist()
    insights = strategist.fetch_channel_insights(force_refresh=False)
    from src.analytics.growth_db import GrowthDatabase
    growth = GrowthDatabase().get_dashboard_growth_metrics(insights.get("videos"))
    return {**insights, "autopilot": load_autopilot_state(), "growth_intelligence": growth}

@app.post("/api/insights/refresh")
def refresh_channel_insights():
    strategist = ChannelStrategist()
    ChannelStrategist._auth_backoff_until = 0.0
    insights = strategist.fetch_channel_insights(force_refresh=True)
    from src.analytics.growth_db import GrowthDatabase
    growth = GrowthDatabase().get_dashboard_growth_metrics(insights.get("videos"))
    return {**insights, "autopilot": load_autopilot_state(), "growth_intelligence": growth}

@app.get("/api/growth/intelligence")
def get_growth_intelligence():
    from src.analytics.growth_db import GrowthDatabase
    strategist = ChannelStrategist()
    insights = strategist.fetch_channel_insights(force_refresh=False)
    return GrowthDatabase().get_dashboard_growth_metrics(insights.get("videos"))

class WeightsUpdateRequest(BaseModel):
    viral: Optional[float] = None
    retention: Optional[float] = None
    audience_fit: Optional[float] = None
    audience_identity: Optional[float] = None
    subscriber: Optional[float] = None
    originality: Optional[float] = None
    engagement: Optional[float] = None
    series: Optional[float] = None

@app.get("/api/growth/weights")
def get_growth_weights():
    from src.analytics.growth_db import GrowthDatabase
    return GrowthDatabase().get_weights()

@app.post("/api/growth/weights")
def update_growth_weights(req: WeightsUpdateRequest):
    from src.analytics.growth_db import GrowthDatabase
    payload = {k: v for k, v in req.model_dump().items() if v is not None}
    return GrowthDatabase().update_weights(payload, note="Updated via dashboard API")

@app.get("/api/growth/pillars")
def get_pillar_allocations():
    from src.analytics.growth_db import GrowthDatabase
    return GrowthDatabase().get_pillar_allocations()

@app.post("/api/growth/pillars")
def update_pillar_allocations(allocations: Dict[str, float]):
    from src.analytics.growth_db import GrowthDatabase
    return GrowthDatabase().update_pillar_allocations(allocations)

class CoreModeRequest(BaseModel):
    mode: str

@app.get("/api/core/status")
def get_core_status():
    from src.core import ResourceManager, ModelRouter, BackupManager
    rm = ResourceManager()
    mr = ModelRouter(rm)
    can_local, local_reason = rm.can_run_local_llm()
    return {
        "resources": rm.get_snapshot(),
        "ollama": mr.get_ollama_status(),
        "can_run_local_llm": can_local,
        "local_llm_reason": local_reason,
        "last_backup": BackupManager().get_last_backup(),
    }

@app.post("/api/core/mode")
def set_core_mode(req: CoreModeRequest):
    from src.core import ResourceManager
    rm = ResourceManager()
    mode = rm.set_mode(req.mode)
    return {"mode": mode.value, "resources": rm.get_snapshot()}

@app.post("/api/core/emergency-stop")
def toggle_core_emergency_stop(stopped: bool = True):
    from src.core import ResourceManager
    rm = ResourceManager()
    state = rm.set_emergency_stop(stopped)
    return {"emergency_stop": state, "mode": rm.get_mode().value}


@app.get("/api/core/profile")
def get_core_profile():
    from src.core import ResourceManager
    snap = ResourceManager().get_snapshot()
    return {
        "schedule_profile": snap.get("schedule_profile"),
        "is_overnight": snap.get("is_overnight"),
        "overnight_window": snap.get("overnight_window"),
        "heavy_lock_owner": snap.get("heavy_lock_owner"),
    }


@app.post("/api/core/profile")
def set_core_profile(payload: Dict[str, Any]):
    from src.core import ResourceManager
    return ResourceManager().set_schedule_profile(
        profile=str(payload.get("schedule_profile") or "college_schedule"),
        overnight_start_hour=payload.get("overnight_start_hour"),
        overnight_end_hour=payload.get("overnight_end_hour"),
    )


@app.get("/api/core/report")
def get_core_daily_report():
    from src.core.daily_report import DailyAutonomousReport
    state = load_autopilot_state()
    return DailyAutonomousReport().generate(daily_target=int(state.get("daily_target", 3)))


@app.post("/api/core/overnight")
def run_core_overnight(payload: Optional[Dict[str, Any]] = None):
    from src.core.daily_report import OvernightRunner
    body = payload or {}
    return OvernightRunner().run_overnight_pass(
        max_tasks=int(body.get("max_tasks", 3)),
        force_overnight=bool(body.get("force_overnight", False)),
    )


@app.post("/api/core/improvement")
def run_core_improvement(payload: Optional[Dict[str, Any]] = None):
    from src.core.improvement_engine import CoreImprovementEngine
    body = payload or {}
    return CoreImprovementEngine().run_controlled_check(
        hypothesis=str(body.get("hypothesis") or "Verify core regression suite passes cleanly"),
        target_component=str(body.get("target_component") or "core_scheduler"),
    )

class MemoryStoreRequest(BaseModel):
    workspace_id: str = "youtube_sidehustle"
    memory_type: str = "preference"
    title: str
    content: str
    importance: float = 0.7

@app.get("/api/core/memory")
def get_core_memory(workspace_id: str = "youtube_sidehustle", q: Optional[str] = None, limit: int = 5):
    from src.core import MemoryBrain
    mb = MemoryBrain()
    summary = mb.get_workspace_summary(workspace_id)
    results = mb.retrieve_memories(workspace_id, q, limit=limit) if q else {"mode": "summary", "items": []}
    return {"summary": summary, "retrieval": results}

@app.post("/api/core/memory")
def post_core_memory(req: MemoryStoreRequest):
    from src.core import MemoryBrain
    mb = MemoryBrain()
    mem_id = mb.store_memory(
        workspace_id=req.workspace_id,
        memory_type=req.memory_type,
        title=req.title,
        content=req.content,
        importance=req.importance,
    )
    return {"status": "stored", "id": mem_id, "workspace_id": req.workspace_id}

class TaskEnqueueRequest(BaseModel):
    workspace_id: str = "youtube_sidehustle"
    skill_name: str
    payload: Dict[str, Any] = {}
    priority: int = 5
    depends_on_task_id: Optional[int] = None
    dedup_key: Optional[str] = None
    approved: bool = False

@app.get("/api/core/skills")
def list_core_skills():
    from src.core import SkillBrain
    sb = SkillBrain()
    return {"skills": sb.list_skills()}

@app.get("/api/core/tasks")
def list_core_tasks(workspace_id: Optional[str] = None, limit: int = 25):
    from src.core import TaskScheduler
    ts = TaskScheduler()
    return {
        "tasks": ts.list_tasks(workspace_id=workspace_id, limit=limit),
        "daily_summary": ts.get_daily_summary(workspace_id=workspace_id),
    }

@app.post("/api/core/tasks")
def enqueue_core_task(req: TaskEnqueueRequest):
    from src.core import TaskScheduler
    ts = TaskScheduler()
    return ts.enqueue(
        workspace_id=req.workspace_id,
        skill_name=req.skill_name,
        payload=req.payload,
        priority=req.priority,
        depends_on_task_id=req.depends_on_task_id,
        dedup_key=req.dedup_key,
        approved=req.approved,
    )

@app.post("/api/core/tasks/run-next")
def run_next_core_task(workspace_id: Optional[str] = None):
    from src.core import SkillBrain, TaskScheduler
    sb = SkillBrain()
    ts = TaskScheduler()
    return ts.run_next_due_task(sb, workspace_id=workspace_id)

class GoalRequest(BaseModel):
    goal: str
    workspace_id: str = "youtube_sidehustle"
    run_immediately: bool = True
    max_steps: int = 4

@app.post("/api/core/goal")
def execute_core_goal(req: GoalRequest):
    from src.core import ExecutiveBrain
    eb = ExecutiveBrain()
    return eb.execute_goal(
        goal=req.goal,
        workspace_id=req.workspace_id,
        run_immediately=req.run_immediately,
        max_steps=req.max_steps,
    )

class WorkspaceRegisterRequest(BaseModel):
    workspace_id: str
    display_name: str
    description: str = ""
    status: str = "active"
    allowed_skills: Optional[List[str]] = None
    config: Optional[Dict[str, Any]] = None

@app.get("/api/core/workspaces")
def list_core_workspaces():
    from src.core import WorkspaceManager
    wm = WorkspaceManager()
    return {"workspaces": wm.list_workspaces()}

@app.post("/api/core/workspaces")
def register_core_workspace(req: WorkspaceRegisterRequest):
    from src.core import WorkspaceManager
    wm = WorkspaceManager()
    return wm.register_workspace(
        workspace_id=req.workspace_id,
        display_name=req.display_name,
        description=req.description,
        status=req.status,
        allowed_skills=req.allowed_skills,
        config=req.config,
    )

@app.get("/api/core/learning")
def get_core_learning():
    from src.core import LearningBrain
    return LearningBrain().get_status()

@app.post("/api/core/learning/run")
def run_core_learning(experiment_name: str = "stage2_ridge_views_v1"):
    from src.core import LearningBrain
    return LearningBrain().run_controlled_experiment(experiment_name=experiment_name)

@app.post("/api/core/backup")
def create_core_backup():
    from src.core import BackupManager
    return BackupManager().create_backup()

_reauth_in_progress = False
_reauth_last_url = ""
_reauth_last_error = ""

@app.post("/api/youtube/reauth")
def reauth_youtube():
    """Triggers interactive browser OAuth flow in SideHustle (Profile 2) to refresh token.json."""
    global _reauth_in_progress, _reauth_last_url, _reauth_last_error
    from src.upload.youtube_api import YouTubeAPIScheduler, CLIENT_SECRETS_FILE, TOKEN_FILE, SCOPES
    from google_auth_oauthlib.flow import InstalledAppFlow
    import socket, webbrowser, subprocess

    if _reauth_in_progress and _reauth_last_url:
        # Re-open the active auth URL in Profile 2 instead of blocking
        try:
            chrome_exe = next(
                (str(p) for p in (
                    Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google/Chrome/Application/chrome.exe",
                    Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
                ) if p.exists()),
                None,
            )
            if chrome_exe:
                subprocess.Popen([chrome_exe, "--profile-directory=Profile 2", _reauth_last_url])
        except Exception:
            pass
        return {
            "status": "already_running",
            "auth_url": _reauth_last_url,
            "message": "Re-opened Google OAuth in your SideHustle Chrome profile. Approve access to finish."
        }

    if not CLIENT_SECRETS_FILE.exists():
        raise HTTPException(status_code=400, detail="Missing client_secrets.json in project root.")

    _reauth_last_error = ""
    def _reauth_worker():
        global _reauth_in_progress, _reauth_last_url, _reauth_last_error
        _reauth_in_progress = True
        try:
            flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRETS_FILE), SCOPES)
            # Pick free port on localhost
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind(("127.0.0.1", 0))
                port = s.getsockname()[1]

            chrome_exe = next(
                (str(p) for p in (
                    Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google/Chrome/Application/chrome.exe",
                    Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Google/Chrome/Application/chrome.exe",
                    Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
                ) if p.exists()),
                None,
            )

            class _SideHustleCaptureBrowser(webbrowser.BaseBrowser):
                def open(self, url, new=0, autoraise=True):
                    global _reauth_last_url
                    _reauth_last_url = url
                    logger.info(f"[OAuth] Authorization URL ready: {url}")
                    if chrome_exe:
                        subprocess.Popen([chrome_exe, "--profile-directory=Profile 2", url])
                    return True

            webbrowser.register("sidehustle-capture", None, _SideHustleCaptureBrowser())
            creds = flow.run_local_server(
                host="localhost",
                bind_addr="127.0.0.1",
                port=port,
                browser="sidehustle-capture",
                access_type="offline",
                prompt="consent",
                timeout_seconds=180,
            )
            with open(TOKEN_FILE, "w", encoding="utf-8") as f:
                f.write(creds.to_json())
            logger.info("Saved refreshed YouTube API credentials to token.json.")
            ChannelStrategist._auth_backoff_until = 0.0
            ChannelStrategist().fetch_channel_insights(force_refresh=True)
        except Exception as e:
            _reauth_last_error = str(e)
            logger.error(f"YouTube re-authentication failed: {e}")
        finally:
            _reauth_in_progress = False
            _reauth_last_url = ""

    threading.Thread(target=_reauth_worker, daemon=True).start()
    time.sleep(0.5)
    return {
        "status": "started",
        "auth_url": _reauth_last_url,
        "message": "Opening OAuth in SideHustle Chrome profile. Approve access for akisidehustle@gmail.com."
    }

@app.get("/api/autopilot")
def get_autopilot_status():
    return load_autopilot_state()

@app.post("/api/autopilot")
def update_autopilot_config(req: AutopilotConfigRequest):
    state = load_autopilot_state()
    if req.enabled is not None:
        state["enabled"] = req.enabled
    if req.daily_target is not None:
        state["daily_target"] = max(1, min(10, req.daily_target))
    if req.min_virality_score is not None:
        state["min_virality_score"] = max(40, min(95, req.min_virality_score))
    if req.auto_upload is not None:
        state["auto_upload"] = req.auto_upload
    save_autopilot_state(state)
    return state

@app.post("/api/autopilot/run")
def run_autopilot_now():
    return trigger_autopilot_job(force=True)

@app.get("/api/settings")
def get_settings():
    from src.upload.youtube_api import TOKEN_FILE, YouTubeAPIScheduler, MAX_DAILY_UPLOADS
    scheduler = YouTubeAPIScheduler()
    return {
        "target_search_query": TARGET_SEARCH_QUERY,
        "chunk_duration_seconds": CHUNK_DURATION_SECONDS,
        "has_gemini_key": bool(GEMINI_API_KEY and len(GEMINI_API_KEY) > 10),
        "has_youtube_api": TOKEN_FILE.exists(),
        "channel_name": "SideHustle" if TOKEN_FILE.exists() else None,
        "today_uploads": scheduler.get_today_upload_count(),
        "max_daily_uploads": MAX_DAILY_UPLOADS,
    }


@app.get("/api/learning/report")
def get_learning_report():
    from src.analytics.learning_repo import PersistentLearningRepository
    return PersistentLearningRepository().generate_learning_report()


@app.post("/api/learning/export")
def export_learning_dataset():
    from src.analytics.learning_repo import PersistentLearningRepository
    return PersistentLearningRepository().export_learning_dataset()


@app.get("/api/core/mission")
def get_mission_insight():
    from src.core.mission_controller import DailyMissionController
    state = load_autopilot_state()
    return DailyMissionController().generate_operational_insight_report(
        daily_target=int(state.get("daily_target", 3))
    )


@app.get("/api/growth/analyzer")
def get_growth_analyzer():
    from src.analytics.growth_analyzer import ChannelGrowthAnalyzer
    insights = ChannelStrategist().fetch_channel_insights(force_refresh=False)
    ch = insights.get("channel_summary") or {}
    return ChannelGrowthAnalyzer().get_growth_dashboard_payload(
        channel_subscribers=int(ch.get("subscribers") or 0),
        shorts_views_90d=int(ch.get("total_views") or 0),
    )


# --- Vyro Autonomous Pipeline Endpoints ---

@app.get("/api/vyro/status")
def get_vyro_status():
    from src.discovery.source_store import SharedDiscoveryDB
    from src.vyro.feasibility import get_capability_matrix
    from src.vyro.pipeline import VyroPipelineOrchestrator

    orch = VyroPipelineOrchestrator()
    return {
        "snapshot": orch.get_status_snapshot(),
        "campaigns": orch.db.list_campaigns(limit=50),
        "ranked": orch.intelligence.rank_campaigns(status="active"),
        "jobs": orch.db.list_jobs(limit=50),
        "feasibility": get_capability_matrix(),
        "shared_discovery": SharedDiscoveryDB().get_engine_summary(),
    }


@app.get("/api/discovery/status")
def get_shared_discovery_status():
    from src.discovery.source_store import SharedDiscoveryDB

    store = SharedDiscoveryDB()
    return {
        "summary": store.get_engine_summary(),
        "candidates": store.list_candidates(limit=15),
    }


@app.get("/api/publishing/coordinator")
def get_publishing_coordinator_status():
    from src.core.publishing_coordinator import UnifiedPublishingCoordinator

    return UnifiedPublishingCoordinator().get_dashboard_summary()


# --- Adaptive Intelligence, Long-Form & Multi-Channel Telemetry ---

@app.get("/api/intelligence/dashboard")
def get_intelligence_dashboard():
    from src.intelligence import (
        AdaptiveLearningEngine,
        DynamicIdentityEngine,
        HookContextAnalyzer,
        AudienceLoyaltyEngine,
        LongFormWorkflowEngine,
        MultiChannelTelemetryService,
    )
    from src.vyro.discovery import VyroCampaignDiscovery

    return {
        "learning": AdaptiveLearningEngine().get_prediction_accuracy_report(),
        "identities": DynamicIdentityEngine().list_identities(),
        "hooks": HookContextAnalyzer().refresh_hook_stats(),
        "loyalty": AudienceLoyaltyEngine().analyze_loyalty(),
        "longform_opportunities": LongFormWorkflowEngine().list_opportunities(limit=10),
        "telemetry": MultiChannelTelemetryService().get_settings(),
        "vyro_state": VyroCampaignDiscovery().get_monitor_state(),
    }


@app.post("/api/intelligence/sync")
def sync_intelligence_engine():
    from src.intelligence import (
        AdaptiveLearningEngine,
        DynamicIdentityEngine,
        HookContextAnalyzer,
        LongFormWorkflowEngine,
    )

    return {
        "learning": AdaptiveLearningEngine().sync_and_evaluate_historical(),
        "identities": DynamicIdentityEngine().discover_identities(),
        "hooks_count": len(HookContextAnalyzer().refresh_hook_stats()),
        "longform_created": len(LongFormWorkflowEngine().evaluate_shorts_for_longform(min_views=15, limit=5)),
    }


@app.post("/api/intelligence/calibrate")
def calibrate_intelligence_model():
    from src.intelligence import AdaptiveLearningEngine
    return AdaptiveLearningEngine().calibrate_model()


@app.get("/api/intelligence/channel-history")
def get_channel_history():
    from src.analytics.channel_history import ChannelHistoryExporter
    return ChannelHistoryExporter().build_channel_history()


@app.post("/api/intelligence/channel-history/export")
def export_channel_history():
    from src.analytics.channel_history import ChannelHistoryExporter
    return ChannelHistoryExporter().export_channel_history()


# --- Autonomous Media Production Foundation ---

@app.get("/api/foundation/status")
def get_foundation_status():
    from src.media_foundation import CapabilitiesRegistry
    reg = CapabilitiesRegistry()
    return {
        "capabilities": reg.list_capabilities(),
        "count": len(reg.list_capabilities()),
        "execution_policy": "sequential_heavy_only",
    }


@app.post("/api/foundation/plan")
def create_foundation_plan(payload: Dict[str, Any]):
    from src.media_foundation import AdaptiveProductionPlanner
    return AdaptiveProductionPlanner().build_plan(
        content_objective=str(payload.get("content_objective") or "Create high-retention video"),
        content_format=str(payload.get("content_format") or "shorts"),
        source_media_path=str(payload.get("source_media_path") or ""),
        needs_voiceover=bool(payload.get("needs_voiceover", True)),
        requires_rights_approval=bool(payload.get("requires_rights_approval", False)),
        target_platform=str(payload.get("target_platform") or "youtube"),
    )


@app.get("/api/visual/status")
def get_local_visual_status():
    from src.media_foundation.local_visual_analyzer import LocalVisualAnalyzer
    return LocalVisualAnalyzer().get_summary()


@app.post("/api/visual/analyze")
def run_local_visual_analysis(payload: Dict[str, Any]):
    from src.media_foundation.local_visual_analyzer import LocalVisualAnalyzer
    media_path = str(payload.get("media_path") or "")
    source_id = str(payload.get("source_id") or "")
    if not media_path or not source_id:
        raise HTTPException(status_code=400, detail="source_id and media_path are required.")
    return LocalVisualAnalyzer().analyze_video(
        source_id=source_id,
        media_path=media_path,
        audio_event_timestamps=payload.get("audio_event_timestamps"),
        scan_interval_sec=float(payload.get("scan_interval_sec", 6.0)),
    )


@app.get("/api/longform/weekly")
def get_weekly_longform_status():
    from src.intelligence.weekly_longform import WeeklyLongFormScheduler
    return WeeklyLongFormScheduler().get_weekly_status()


@app.post("/api/longform/weekly/plan")
def plan_weekly_longform():
    from src.intelligence.weekly_longform import WeeklyLongFormScheduler
    return WeeklyLongFormScheduler().plan_current_week()


@app.get("/api/longform/stories")
def list_story_monologues(limit: int = 20):
    """Lists generated ~5-min gameplay + story monologue packages and their Part 1 / Part 2 Shorts."""
    from src.intelligence.story_monologue import StoryMonologueEngine
    return {"stories": StoryMonologueEngine.list_packages(limit=limit)}


@app.post("/api/longform/story-demo")
def generate_story_monologue_demo(payload: Optional[Dict[str, Any]] = None):
    """Runs the local-first StoryMonologueEngine (Reddit/LLM/verified multi-source news + VLM-verified muted gameplay + Part 1/2 Shorts)."""
    from src.intelligence.story_monologue import StoryMonologueEngine
    body = payload or {}
    style = str(body.get("style") or "spicy_story").strip()
    if style not in ("spicy_story", "motivation", "verified_news_story"):
        style = "spicy_story"
    target_minutes = float(body.get("target_minutes") or 5.0)
    target_minutes = max(2.0, min(8.0, target_minutes))
    use_reddit = bool(body.get("use_reddit", True))
    topic_hint = str(body.get("topic_hint") or "").strip()
    make_shorts_parts = bool(body.get("make_shorts_parts", True))
    pkg = StoryMonologueEngine().produce_story_package(
        style=style,
        target_minutes=target_minutes,
        use_reddit=use_reddit,
        topic_hint=topic_hint,
        make_shorts_parts=make_shorts_parts,
    )
    return {"status": "ok", "package": pkg}


@app.get("/api/longform/story-tuning")
def get_story_tuning_profile():
    """Observes story-video performance against analytics_snapshots and returns adaptive tuning & verified-news readiness."""
    from src.intelligence.story_tuner import StoryResponseTuner
    tuner = StoryResponseTuner()
    profile = tuner.observe_and_tune()
    return {
        "profile": profile,
        "verified_news_candidates": tuner.list_verified_news_candidates(limit=5),
    }


@app.post("/api/longform/story-tuning/note")
def add_story_tuning_note(payload: Dict[str, Any]):
    """Adds a fine-tuning directive fed into future story monologue prompts."""
    from src.intelligence.story_tuner import StoryResponseTuner
    note = str((payload or {}).get("note") or "").strip()
    if not note:
        raise HTTPException(status_code=400, detail="note is required")
    return {"status": "ok", "profile": StoryResponseTuner().add_user_note(note)}


@app.get("/api/pipeline/failures")
def get_pipeline_failures_and_removals(limit: int = 50):
    """Returns un-ignored pipeline failures, auto-removed problematic content, and reconciled daily counts."""
    from src.utils.safety_guard import list_failures, list_removed_content
    from src.upload.publishing_queue import PublishingQueue
    pq = PublishingQueue()
    reconciled = pq.reconcile_daily_uploads_counter()
    return {
        "reconciled_daily_uploads": reconciled,
        "queue_summary": pq.get_queue_summary(),
        "failures": list_failures(limit=limit),
        "removed_content": list_removed_content(limit=limit),
    }


# --- Trend Intelligence & Content Exploration ---

@app.get("/api/trends/dashboard")
def get_trends_dashboard():
    from src.intelligence.trend_agent import TrendIntelligenceAgent
    ag = TrendIntelligenceAgent()
    return {
        "trends": ag.list_trends(limit=20),
        "daily_report": ag.generate_daily_report(),
        "weekly_report": ag.generate_weekly_report(),
    }


@app.post("/api/trends/refresh")
def refresh_trends():
    from src.intelligence.trend_agent import TrendIntelligenceAgent
    ag = TrendIntelligenceAgent()
    res = ag.refresh_from_public_feeds()
    return {"refresh": res, "daily_report": ag.generate_daily_report()}


@app.get("/api/exploration/status")
def get_exploration_status():
    from src.intelligence.exploration_engine import ExplorationEngine
    return ExplorationEngine().get_status()


@app.post("/api/exploration/propose")
def propose_exploration_experiment(payload: Dict[str, Any]):
    from src.intelligence.exploration_engine import ExplorationEngine
    return ExplorationEngine().propose_experiment(
        hypothesis=str(payload.get("hypothesis") or "Test new opening style"),
        variable_tested=str(payload.get("variable_tested") or "hook_style"),
        control_approach=str(payload.get("control_approach") or "standard_clip"),
        test_approach=str(payload.get("test_approach") or "curiosity_story_hook"),
        target_audience_hypothesis=str(payload.get("target_audience_hypothesis") or ""),
        primary_metric=str(payload.get("primary_metric") or "avg_pct_viewed"),
    )


@app.get("/api/intelligence/telemetry")
def get_telemetry_settings():
    from src.intelligence import MultiChannelTelemetryService
    return MultiChannelTelemetryService().get_settings()


@app.post("/api/intelligence/telemetry")
def update_telemetry_settings(payload: Dict[str, Any]):
    from src.intelligence import MultiChannelTelemetryService
    try:
        return MultiChannelTelemetryService().update_settings(
            telemetry_mode=payload.get("telemetry_mode"),
            local_retention=payload.get("local_retention"),
            keep_local_metrics=payload.get("keep_local_metrics"),
            auto_apply_validated_improvements=payload.get("auto_apply_validated_improvements"),
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/vyro/dormant")
def archive_vyro_dormant():
    from src.vyro.discovery import VyroCampaignDiscovery
    return VyroCampaignDiscovery().set_dormant()


@app.post("/api/vyro/reactivate")
def reactivate_vyro():
    from src.vyro.discovery import VyroCampaignDiscovery
    return VyroCampaignDiscovery().reactivate()


@app.post("/api/vyro/campaigns/import")
def import_vyro_campaigns(payload: Dict[str, Any]):
    from src.vyro.discovery import VyroCampaignDiscovery
    from src.vyro.intelligence import VyroOpportunityIntelligence

    items = payload.get("campaigns") if isinstance(payload, dict) else None
    if items is None and isinstance(payload, dict) and payload.get("title"):
        items = [payload]
    if items is None and isinstance(payload, dict) and payload.get("raw_text"):
        raw_text = str(payload["raw_text"]).strip()
        import re
        urls = re.findall(r"https?://[^\s,\]\)\"']+", raw_text)
        cpm_m = re.search(r"\$?\s*(\d+(?:\.\d+)?)\s*(?:cpm|per\s*1k|/\s*1k)", raw_text, re.I)
        bud_m = re.search(r"(?:budget|pool|remaining)\s*[:\-]?\s*\$?\s*(\d+(?:,\d{3})*(?:\.\d+)?)", raw_text, re.I)
        first_line = next((ln.strip() for ln in raw_text.splitlines() if ln.strip()), "Imported Vyro Campaign")
        items = [{
            "title": first_line[:80],
            "brand_name": str(payload.get("brand_name") or ""),
            "campaign_type": "collab" if "collab" in raw_text.lower() else "standard",
            "brief_text": raw_text,
            "cpm_usd": float(cpm_m.group(1)) if cpm_m else float(payload.get("cpm_usd") or 0.0),
            "total_budget_usd": float(bud_m.group(1).replace(",", "")) if bud_m else float(payload.get("remaining_budget_usd") or 0.0),
            "remaining_budget_usd": float(bud_m.group(1).replace(",", "")) if bud_m else float(payload.get("remaining_budget_usd") or 0.0),
            "platforms": ["youtube_shorts"],
            "source_urls": urls,
            "disclosures_required": ["#ad"],
        }]
    if not items:
        raise HTTPException(status_code=400, detail="Provide 'campaigns', a campaign 'title', or 'raw_text'.")
    disc = VyroCampaignDiscovery()
    res = disc.ingest_campaigns(items, source="assisted_import")
    ranked = VyroOpportunityIntelligence(db=disc.db).rank_campaigns(status="active")
    return {"ingest": res, "ranked": ranked}


@app.post("/api/vyro/campaigns/{campaign_id}/authorize")
def authorize_vyro_campaign(campaign_id: str, payload: Dict[str, Any]):
    from src.vyro.db import VyroDatabase

    db = VyroDatabase()
    authorized = bool(payload.get("authorized", True))
    notes = str(payload.get("notes", ""))
    camp = db.authorize_campaign(campaign_id, authorized=authorized, notes=notes)
    if not camp:
        raise HTTPException(status_code=404, detail="Campaign not found.")
    return camp


@app.post("/api/vyro/accounts")
def register_vyro_account(payload: Dict[str, Any]):
    from src.vyro.db import VyroDatabase

    platform = str(payload.get("platform") or "").strip().lower()
    handle = str(payload.get("handle") or "").strip()
    if not platform or not handle:
        raise HTTPException(status_code=400, detail="platform and handle are required.")
    return VyroDatabase().register_account(
        platform=platform,
        handle=handle,
        region=str(payload.get("region") or "IN"),
        is_business_account=bool(payload.get("is_business_account", True)),
        authorized=bool(payload.get("authorized", False)),
        token_path=str(payload.get("token_path") or ""),
    )


@app.post("/api/vyro/run")
def run_vyro_cycle(payload: Optional[Dict[str, Any]] = None):
    from src.vyro.pipeline import VyroPipelineOrchestrator

    body = payload or {}
    return VyroPipelineOrchestrator().run_autonomous_cycle(
        allow_heavy_production=bool(body.get("allow_heavy", True)),
        max_jobs_per_cycle=int(body.get("max_jobs", 1)),
    )


@app.post("/api/vyro/jobs/{job_id}/confirm-publish")
def confirm_vyro_publish(job_id: str, payload: Dict[str, Any]):
    from src.vyro.publisher import VyroPublishingManager

    try:
        return VyroPublishingManager().confirm_live_post(
            job_id=job_id,
            published_url=str(payload.get("published_url") or ""),
            platform_post_id=str(payload.get("platform_post_id") or ""),
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/vyro/jobs/{job_id}/confirm-submission")
def confirm_vyro_submission(job_id: str, payload: Dict[str, Any]):
    from src.vyro.publisher import VyroPublishingManager

    try:
        return VyroPublishingManager().confirm_vyro_submission(
            job_id=job_id,
            submission_id=str(payload.get("submission_id") or ""),
            status=str(payload.get("status") or "UNDER_REVIEW"),
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/vyro/jobs/{job_id}/performance")
def update_vyro_performance(job_id: str, payload: Dict[str, Any]):
    from src.vyro.publisher import VyroPublishingManager

    try:
        return VyroPublishingManager().update_performance_and_earnings(
            job_id=job_id,
            verified_views=int(payload.get("verified_views", 0)),
            approval_status=str(payload.get("approval_status") or "approved"),
            approved_earnings_usd=payload.get("approved_earnings_usd"),
            actual_payout_usd=float(payload.get("actual_payout_usd", 0.0)),
            payment_date=str(payload.get("payment_date") or ""),
            rejection_reason=str(payload.get("rejection_reason") or ""),
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/vyro/payouts")
def request_vyro_payout(payload: Dict[str, Any]):
    from src.vyro.db import VyroDatabase

    try:
        return VyroDatabase().record_payout(
            amount_usd=float(payload.get("amount_usd", 0.0)),
            provider=str(payload.get("provider") or "whop"),
            authorized_by_user=bool(payload.get("authorized_by_user", False)),
            notes=str(payload.get("notes") or ""),
        )
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))

# Custom 404 Exception Handler
@app.exception_handler(404)
async def custom_404_handler(request: Request, exc: HTTPException):
    if request.url.path.startswith("/api/"):
        return JSONResponse(
            status_code=404,
            content={"error": "Not Found", "detail": str(exc.detail or "Resource not found")}
        )
    # Return styled HTML 404
    html_content = f"""
    <!DOCTYPE html>
    <html lang="en" class="dark">
    <head>
      <meta charset="UTF-8">
      <meta name="viewport" content="width=device-width, initial-scale=1.0">
      <title>404 - Page Not Found | SideHustle</title>
      <script src="https://cdn.tailwindcss.com"></script>
      <style>body {{ background-color: #0A0A0A; color: #EDEDED; font-family: Inter, system-ui, sans-serif; }}</style>
    </head>
    <body class="min-h-screen flex items-center justify-center p-6 text-center">
      <div class="max-w-md bg-[#111111] border border-[#262626] p-8 rounded-[8px]">
        <div class="text-4xl font-semibold font-mono text-[#2563EB] mb-3">404</div>
        <h1 class="text-lg font-semibold mb-2 text-[#EDEDED]">Page Not Found</h1>
        <p class="text-xs text-[#A1A1AA] mb-6">The requested path <code class="text-[#2563EB] font-mono">{request.url.path}</code> does not exist on this server.</p>
        <a href="/" class="inline-flex items-center justify-center bg-[#2563EB] hover:bg-[#1D4ED8] text-[#FFFFFF] font-medium text-xs px-4 py-2 rounded-[6px] transition-colors duration-150 ease-out">Return to Dashboard</a>
      </div>
    </body>
    </html>
    """
    return HTMLResponse(content=html_content, status_code=404)

if __name__ == "__main__":
    import uvicorn
    print("\n" + "=" * 60)
    print(" SideHustle Dashboard launching at: http://127.0.0.1:8000")
    print("=" * 60 + "\n")
    uvicorn.run("src.dashboard.app:app", host="127.0.0.1", port=8000, reload=False)
