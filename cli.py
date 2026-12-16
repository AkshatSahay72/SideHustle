"""SideHustle - Unified CLI Entrypoint

Allows running dashboard, batch generation, and resume from ANY terminal:
    sidehustle                 -> Launches dashboard and opens browser automatically
    sidehustle dashboard       -> Launches dashboard
    sidehustle resume          -> Resumes batch clipping from checkpoint
    sidehustle batch           -> Generates batch clips (default: 5 clips)
    sidehustle clean           -> Cleans past batch & starts fresh
"""

import os
import sys
import time
import argparse
import webbrowser
import threading
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT_DIR))

def is_port_in_use(port: int = 8000) -> bool:
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(('127.0.0.1', port)) == 0

def is_dashboard_responding(url: str = "http://127.0.0.1:8000/api/status") -> bool:
    import urllib.request
    try:
        with urllib.request.urlopen(url, timeout=1.5) as resp:
            return resp.status == 200
    except Exception:
        return False

def open_in_default_profile(url: str):
    """
    Opens the URL specifically in the user's primary/default Chrome profile (Akshat - 'Default')
    so that SideHustle never hijacks or switches the user's default Chrome profile.
    """
    import subprocess
    chrome_candidates = [
        Path(os.environ.get("PROGRAMFILES", "C:\\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", "C:\\Program Files (x86)")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
    ]

    chrome_exe = None
    for cand in chrome_candidates:
        if cand.exists():
            chrome_exe = str(cand)
            break

    if chrome_exe:
        try:
            # Force opening in the user's main personal 'Default' profile (Akshat)
            subprocess.Popen([chrome_exe, '--profile-directory=Default', url])
            return
        except Exception:
            pass

    try:
        webbrowser.open(url)
    except Exception:
        pass

def free_port(port: int = 8000):
    """Frees up port 8000 if an orphaned or stale process is holding it on Windows."""
    import subprocess
    try:
        cmd = f"powershell -NoProfile -Command \"Get-NetTCPConnection -LocalPort {port} -State Listen -ErrorAction SilentlyContinue | ForEach-Object {{ Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }}\""
        subprocess.run(cmd, shell=True, timeout=5)
        time.sleep(0.5)
    except Exception:
        pass

def ensure_local_ollama_running():
    """Ensures project-local Ollama (tools/ollama + models/ollama) is running on 127.0.0.1:11434."""
    import subprocess
    if is_port_in_use(11434):
        return True

    ollama_exe = ROOT_DIR / "tools" / "ollama" / "ollama.exe"
    if not ollama_exe.exists():
        return False

    models_dir = ROOT_DIR / "models" / "ollama"
    models_dir.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["OLLAMA_MODELS"] = str(models_dir)
    env["OLLAMA_MAX_LOADED_MODELS"] = "1"
    env["OLLAMA_NUM_PARALLEL"] = "1"
    env["OLLAMA_MAX_QUEUE"] = "32"

    try:
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen(
            [str(ollama_exe), "serve"],
            env=env,
            cwd=str(ROOT_DIR),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creation_flags,
        )
        for _ in range(16):
            if is_port_in_use(11434):
                print(" > Ollama Runtime : Started project-local server (127.0.0.1:11434)")
                return True
            time.sleep(0.25)
    except Exception as e:
        print(f" > Ollama Warning : Could not auto-start local Ollama ({e})")
    return False


def launch_dashboard(open_tab: bool = True):
    import uvicorn

    ensure_local_ollama_running()

    # Check if dashboard is ALREADY running and responding
    if is_dashboard_responding():
        print("\n" + "=" * 65)
        print("   SIDEHUSTLE - AUTOCLIPPER DASHBOARD IS ALREADY ACTIVE!")
        print("=" * 65)
        print(" > Server Address : http://127.0.0.1:8000")
        print(" > Status         : Running & Ready")
        print(" > Action         : Opening Dashboard in your Akshat Chrome profile...")
        print("=" * 65 + "\n")
        if open_tab:
            open_in_default_profile("http://127.0.0.1:8000")
        return

    # If port 8000 is occupied by a stale zombie process that is not responding, free it
    if is_port_in_use(8000):
        print(" > Port 8000 occupied by stale process. Clearing port...")
        free_port(8000)
        time.sleep(0.8)

    # Determine best port (fallback to 8001 if 8000 still locked)
    target_port = 8000
    if is_port_in_use(8000):
        target_port = 8001
        print(f" > Port 8000 still in TIME_WAIT. Using clean alternate port {target_port}...")

    server_url = f"http://127.0.0.1:{target_port}"

    print("\n" + "=" * 65)
    print("   SIDEHUSTLE - AUTOCLIPPER DASHBOARD & CONTROL CENTER")
    print("=" * 65)
    print(f" > Server Address : {server_url}")
    print(" > Hardware       : NVIDIA RTX 3050 CUDA (Float16)")
    print(" > Project Root   : " + str(ROOT_DIR))
    print(" > Browser Target : Akshat Default Profile (akshatsahay19@gmail.com)")
    print(" > Press Ctrl+C anytime to stop.")
    print("=" * 65 + "\n")

    if open_tab:
        def _open():
            time.sleep(1.2)
            open_in_default_profile(server_url)
        threading.Thread(target=_open, daemon=True).start()

    uvicorn.run("src.dashboard.app:app", host="127.0.0.1", port=target_port, reload=False)

def run_batch(count: int = 20, query: str = None, clean: bool = False):
    from scripts.generate_review_batch import generate_batch
    generate_batch(target_count=count, custom_query_or_urls=query, clean_previous=clean)

def run_clipper(query: str = None, count: int = 1, min_score: int = 70):
    ensure_local_ollama_running()
    from agent import AutoClipperAgent
    print("\n" + "=" * 65)
    print("   SIDEHUSTLE - RELENTLESS AUTOCLIPPER ENGINE")
    print("=" * 65)
    print(f" > Target Topic   : {query or 'All-Rounder Viral Shorts'}")
    print(f" > Target Clips   : {count} viral short(s)")
    print(f" > Quality Floor  : Virality Score >= {min_score}/100")
    print(f" > Hardware       : RTX 3050 CUDA fp16 (Zero Cloud Ingestion Cost)")
    print("=" * 65 + "\n")
    agent = AutoClipperAgent(
        query_or_url=query,
        target_clips=count,
        relentless_goal_mode=True,
        min_virality_score=min_score
    )
    return agent.run()

def run_upload(limit: int = 5, min_rating: int = 7):
    from src.upload.daily_publisher import DailyPublisher
    pub = DailyPublisher()
    print("\n" + "=" * 65)
    print("   SIDEHUSTLE - DAILY PUBLISHING PIPELINE")
    print("=" * 65)
    print(f" > Mode           : Upload Top-Rated Shorts to YouTube Shorts")
    print(f" > Daily Limit    : Up to {limit} clips/day (Anti-Spam Constraint)")
    print(f" > Quality Floor  : Rating >= {min_rating}/10")
    print(f" > Scheduling     : US Peak Hours (2:30 AM - 6:30 AM IST)")
    print("=" * 65 + "\n")
    results = pub.publish_today_batch(limit=limit, min_rating=min_rating)
    if results:
        print("\n" + "=" * 65)
        print("   SUCCESSFULLY SCHEDULED SHORTS FOR TONIGHT:")
        print("=" * 65)
        for r in results:
            print(f" > Short #{r['number']} (Rated {r['user_rating']}/10): {r['title']}")
            print(f"   Link      : {r['youtube_url']}")
            print(f"   Publish At: {r['scheduled_for']}\n")
    else:
        print("\n> No videos were scheduled. Check logs or verify eligible clips with high ratings.")

def run_calibrate(query: str = "GTA 6 shorts funny moments", count: int = 3):
    from src.evaluation.benchmark_collector import BenchmarkCollector
    print("\n" + "=" * 65)
    print("   SIDEHUSTLE - EMPIRICAL BENCHMARK CALIBRATOR")
    print("=" * 65)
    print(f" > Target Query    : {query}")
    print(f" > Harvest Sample  : {count} viral + {count} non-viral shorts")
    print(" > Analysis        : GPU Whisper float16 -> Speech velocity & Hook latency")
    print("=" * 65 + "\n")
    collector = BenchmarkCollector()
    collector.harvest_shorts(query=query, viral_count=count, non_viral_count=count)
    print("\nCalibration complete! Empirical model updated.")

def main():
    parser = argparse.ArgumentParser(description="Sidehustle CLI", add_help=False)
    parser.add_argument("command", nargs="?", default="dashboard", help="Command: dashboard, resume, batch, upload, clean")
    parser.add_argument("--count", type=int, default=20, help="Target clips count (default: 20)")
    parser.add_argument("--limit", type=int, default=5, help="Upload limit count (default: 5)")
    parser.add_argument("--min-rating", type=int, default=7, help="Minimum rating to upload (default: 7)")
    parser.add_argument("--score", type=int, default=70, help="Minimum virality score for perfect clips (default: 70)")
    parser.add_argument("--query", type=str, default=None, help="Custom search query or YouTube URLs")
    parser.add_argument("--no-browser", action="store_true", help="Don't open browser automatically")
    parser.add_argument("-h", "--help", action="store_true", help="Show help message")

    args, extra = parser.parse_known_args()

    cmd = args.command.lower() if args.command else "dashboard"

    if args.help or cmd in ["help", "-h", "--help"]:
        print("\nSidehustle CLI - Quick Commands:")
        print("  sidehustle                           Launch Web Dashboard & open browser")
        print("  sidehustle dashboard                 Launch Web Dashboard")
        print("  sidehustle clip [--query Q]          Relentless clipper (loops until target clips are found)")
        print("  sidehustle upload                    Publish top-rated clips to YouTube (staggered US Peak Hours)")
        print("  sidehustle calibrate                 Harvest & calibrate empirical YouTube Shorts benchmarks")
        print("  sidehustle resume                    Resume clipping job from saved checkpoint")
        print("  sidehustle batch [--count N]         Run autonomous clipping batch (default: 20 clips)")
        print("  sidehustle clean                     Wipe previous review batch and start fresh\n")
        return

    if cmd in ["dashboard", "web", "gui", "ui", "serve"]:
        launch_dashboard(open_tab=not args.no_browser)
    elif cmd in ["clip", "hunt"]:
        run_clipper(query=args.query, count=args.count if args.count != 20 else 1, min_score=args.score)
    elif cmd in ["upload", "publish", "post", "schedule"]:
        run_upload(limit=args.limit, min_rating=args.min_rating)
    elif cmd in ["calibrate", "benchmark"]:
        run_calibrate(query=args.query or "GTA 6 shorts funny moments", count=args.count if args.count != 20 else 3)
    elif cmd in ["resume", "continue"]:
        print("\n>>> Resuming clipping job from checkpoint...\n")
        run_batch(count=args.count, query=args.query, clean=False)
    elif cmd in ["batch", "run", "start"]:
        run_batch(count=args.count, query=args.query, clean=False)
    elif cmd in ["clean", "reset"]:
        run_batch(count=args.count, query=args.query, clean=True)
    else:
        print(f"Unknown command: '{cmd}'. Defaulting to launching dashboard...")
        launch_dashboard(open_tab=not args.no_browser)

if __name__ == "__main__":
    main()
