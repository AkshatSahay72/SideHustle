"""SideHustle - Dashboard Launcher

Run this script to start the Web Control Center:
    python run_dashboard.py
"""

import sys
import time
import webbrowser
import threading
import uvicorn
from pathlib import Path

# Add project root to sys.path
ROOT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT_DIR))

def open_browser():
    time.sleep(1.2)
    try:
        webbrowser.open("http://127.0.0.1:8000")
    except Exception:
        pass

if __name__ == "__main__":
    from cli import launch_dashboard
    launch_dashboard(open_tab=True)
