"""Aki Sidehustle - Dashboard Launcher

Run this script to start the Web Control Center:
    python run_dashboard.py
"""

import sys
import uvicorn
from pathlib import Path

# Add project root to sys.path
ROOT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT_DIR))

if __name__ == "__main__":
    print("\n" + "=" * 65)
    print("   AKI SIDEHUSTLE - AUTOCLIPPER CONTROL CENTER")
    print("=" * 65)
    print(" > Open your browser at: http://127.0.0.1:8000")
    print(" > GPU: NVIDIA RTX 3050 6GB Laptop GPU (CUDA Float16)")
    print(" > Profile: ./chrome_profile/ (Isolated)")
    print("=" * 65 + "\n")

    uvicorn.run("src.dashboard.app:app", host="127.0.0.1", port=8000, reload=False)
