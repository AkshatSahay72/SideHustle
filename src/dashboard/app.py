"""Aki Sidehustle - Web Dashboard & Control Center

FastAPI server providing a live management UI for monitoring, configuring,
and launching clipping jobs across any niche (GTA 6, podcasts, streams, etc.).
"""

import os
import sys
import threading
import time
from pathlib import Path
from typing import Dict, Any, List, Optional
from datetime import datetime

from fastapi import FastAPI, BackgroundTasks, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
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
    LOGS_DIR
)
from src.utils.logger import logger
from agent import AutoClipperAgent

app = FastAPI(title="Aki Sidehustle Control Center")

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
    "history": []
}

class RunRequest(BaseModel):
    query_or_url: str
    chunk_seconds: int = 600
    auto_upload: bool = False
    active_color: str = "&H00FFFF&"  # Yellow in BGR

def run_pipeline_thread(req: RunRequest):
    global pipeline_state
    pipeline_state["is_running"] = True
    pipeline_state["current_step"] = 1
    pipeline_state["step_name"] = "Starting"
    pipeline_state["status"] = "in_progress"
    pipeline_state["details"] = f"Target: {req.query_or_url}"
    pipeline_state["start_time"] = time.time()

    def progress_callback(step_num: int, step_name: str, status: str, details: str):
        pipeline_state["current_step"] = step_num
        pipeline_state["step_name"] = step_name
        pipeline_state["status"] = status
        pipeline_state["details"] = details

    try:
        agent = AutoClipperAgent(
            query_or_url=req.query_or_url,
            chunk_seconds=req.chunk_seconds,
            upload_after_render=req.auto_upload
        )
        # Apply custom color if requested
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

    thread = threading.Thread(target=run_pipeline_thread, args=(req,), daemon=True)
    thread.start()
    return {"status": "started", "target": req.query_or_url}

@app.get("/api/logs")
def get_logs(limit: int = 100):
    log_file = LOGS_DIR / "pipeline.log"
    if not log_file.exists():
        return {"logs": ["Log file empty or not initialized yet."]}

    try:
        with open(log_file, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
            return {"logs": [line.strip() for line in lines[-limit:]]}
    except Exception as e:
        return {"logs": [f"Error reading logs: {e}"]}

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
    file_path = OUTPUT_DIR / filename
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="Video not found")
    return FileResponse(file_path, media_type="video/mp4")

@app.get("/api/settings")
def get_settings():
    return {
        "target_search_query": TARGET_SEARCH_QUERY,
        "chunk_duration_seconds": CHUNK_DURATION_SECONDS,
        "has_gemini_key": bool(GEMINI_API_KEY and len(GEMINI_API_KEY) > 10),
    }

if __name__ == "__main__":
    import uvicorn
    print("\n" + "=" * 60)
    print(" Aki Sidehustle Dashboard launching at: http://127.0.0.1:8000")
    print("=" * 60 + "\n")
    uvicorn.run("src.dashboard.app:app", host="127.0.0.1", port=8000, reload=False)
