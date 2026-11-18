"""Aki Sidehustle - Web Dashboard & Control Center Backend

FastAPI server providing a live management UI for monitoring, configuring,
and launching clipping jobs across any niche (GTA 6, podcasts, streams, etc.).
"""

import os
import sys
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
from src.utils.logger import logger
from agent import AutoClipperAgent

app = FastAPI(
    title="Aki Sidehustle Control Center",
    description="Local-First Autonomous Video Clipping & Multi-Platform Engine",
    version="1.0.0"
)

# Mount output directory for video playback
STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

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
}

class RunRequest(BaseModel):
    query_or_url: str
    chunk_seconds: int = 600
    max_streams: int = 3
    target_clips: int = 1
    auto_upload: bool = False
    active_color: str = "&H00FFFF&"  # Yellow in BGR

def run_pipeline_thread(req: RunRequest):
    global pipeline_state
    pipeline_state["is_running"] = True
    pipeline_state["should_cancel"] = False
    pipeline_state["current_step"] = 1
    pipeline_state["step_name"] = "Starting"
    pipeline_state["status"] = "in_progress"
    pipeline_state["details"] = f"Target: {req.query_or_url}"
    pipeline_state["start_time"] = time.time()

    def progress_callback(step_num: int, step_name: str, status: str, details: str):
        if pipeline_state.get("should_cancel"):
            raise InterruptedError("Pipeline run was manually stopped by user.")
        pipeline_state["current_step"] = step_num
        pipeline_state["step_name"] = step_name
        pipeline_state["status"] = status
        pipeline_state["details"] = details

    try:
        agent = AutoClipperAgent(
            query_or_url=req.query_or_url,
            chunk_seconds=req.chunk_seconds,
            max_candidate_streams=req.max_streams,
            target_clips=req.target_clips,
            upload_after_render=req.auto_upload
        )
        if hasattr(agent, 'sub_gen'):
            agent.sub_gen.active_color = req.active_color

        result = agent.run(progress_callback=progress_callback)
        pipeline_state["last_result"] = result
        pipeline_state["status"] = "completed"
        pipeline_state["history"].append({
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "target": req.query_or_url,
            "status": "success",
            "result": result
        })
    except InterruptedError:
        logger.warning("Pipeline run cancelled by user request.")
        pipeline_state["status"] = "cancelled"
        pipeline_state["details"] = "Job cancelled by user."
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
        "app": "Aki Sidehustle Control Center"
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

    return {
        **pipeline_state,
        "elapsed_seconds": elapsed,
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

@app.post("/api/cancel")
def cancel_run():
    global pipeline_state
    if not pipeline_state["is_running"]:
        return {"status": "idle", "message": "No job currently running."}

    pipeline_state["should_cancel"] = True
    pipeline_state["details"] = "Cancelling job..."
    return {"status": "cancelling", "message": "Cancellation request sent."}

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
    return {"videos": videos}

@app.get("/api/video/{filename}")
def stream_video(filename: str):
    # Sanitize filename against directory traversal
    clean_name = Path(filename).name
    file_path = OUTPUT_DIR / clean_name
    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(status_code=404, detail="Video not found")
    return FileResponse(file_path, media_type="video/mp4", filename=clean_name)

@app.delete("/api/video/{filename}")
def delete_video(filename: str):
    clean_name = Path(filename).name
    file_path = OUTPUT_DIR / clean_name
    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(status_code=404, detail="Video file not found")

    try:
        file_path.unlink()
        logger.info(f"User deleted video file: {clean_name}")
        return {"status": "deleted", "filename": clean_name}
    except Exception as e:
        logger.error(f"Failed to delete video {clean_name}: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to delete video: {e}")

@app.get("/api/system")
def get_system_metrics():
    """Returns disk usage and environment stats for the control center."""
    def get_folder_size_mb(path: Path) -> float:
        if not path.exists():
            return 0.0
        total = sum(f.stat().st_size for f in path.glob('**/*') if f.is_file())
        return round(total / (1024 * 1024), 2)

    disk_info = shutil.disk_usage(ROOT_DIR)
    free_gb = round(disk_info.free / (1024 ** 3), 1)
    total_gb = round(disk_info.total / (1024 ** 3), 1)

    return {
        "temp_size_mb": get_folder_size_mb(TEMP_DIR),
        "output_size_mb": get_folder_size_mb(OUTPUT_DIR),
        "disk_free_gb": free_gb,
        "disk_total_gb": total_gb,
        "gpu_model": "NVIDIA GeForce RTX 3050 6GB Laptop GPU",
        "has_cuda": True,
        "profile_dir": str(CHROME_PROFILE_DIR),
        "chrome_profile_exists": CHROME_PROFILE_DIR.exists()
    }

@app.get("/api/settings")
def get_settings():
    from src.upload.youtube_api import TOKEN_FILE, YouTubeAPIScheduler
    scheduler = YouTubeAPIScheduler()
    return {
        "target_search_query": TARGET_SEARCH_QUERY,
        "chunk_duration_seconds": CHUNK_DURATION_SECONDS,
        "has_gemini_key": bool(GEMINI_API_KEY and len(GEMINI_API_KEY) > 10),
        "has_youtube_api": TOKEN_FILE.exists(),
        "channel_name": "Aki SideHustle" if TOKEN_FILE.exists() else None,
        "today_uploads": scheduler.get_today_upload_count(),
        "max_daily_uploads": 5,
    }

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
    <html lang="en">
    <head>
      <meta charset="UTF-8">
      <meta name="viewport" content="width=device-width, initial-scale=1.0">
      <title>404 - Page Not Found | Aki Sidehustle</title>
      <link rel="stylesheet" href="https://cdn.tailwindcss.com">
      <style>body {{ background-color: #0B0F17; color: #F3F4F6; font-family: sans-serif; }}</style>
    </head>
    <body class="min-h-screen flex items-center justify-center p-6 text-center">
      <div class="max-w-md bg-[#111827] border border-[#1F2937] p-8 rounded-2xl shadow-2xl">
        <div class="text-5xl font-extrabold text-[#F59E0B] mb-4">404</div>
        <h1 class="text-xl font-bold mb-2">Page Not Found</h1>
        <p class="text-sm text-gray-400 mb-6">The requested path <code class="text-amber-400 font-mono">{request.url.path}</code> does not exist on this server.</p>
        <a href="/" class="inline-block bg-[#F59E0B] hover:bg-amber-400 text-gray-900 font-bold px-6 py-2.5 rounded-xl transition">Return to Dashboard</a>
      </div>
    </body>
    </html>
    """
    return HTMLResponse(content=html_content, status_code=404)

if __name__ == "__main__":
    import uvicorn
    print("\n" + "=" * 60)
    print(" Aki Sidehustle Dashboard launching at: http://127.0.0.1:8000")
    print("=" * 60 + "\n")
    uvicorn.run("src.dashboard.app:app", host="127.0.0.1", port=8000, reload=False)
