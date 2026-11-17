"""Helper script to launch an interactive, visible Chrome browser session

using the isolated 'Aki Sidehustle' profile.

Run this ONCE to log into:
1. YouTube Studio (https://studio.youtube.com)
2. Instagram (https://www.instagram.com)

Once logged in, cookies and sessions will persist in `./chrome_profile/`,
allowing the automated pipeline to upload headlessly at night.
"""

import sys
import time
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from src.utils.config import CHROME_PROFILE_DIR
from src.utils.logger import logger

def launch_auth_browser():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        logger.error("Playwright is not installed. Please install requirements first.")
        return

    logger.info(f"Launching isolated Chrome session at: {CHROME_PROFILE_DIR}")
    print("\n" + "=" * 60)
    print(" Aki Sidehustle - Isolated Browser Authentication")
    print("=" * 60)
    print(f"Profile Directory: {CHROME_PROFILE_DIR}")
    print("\nInstructions:")
    print("1. In the browser window that opens, sign in with: akisidehustle@gmail.com")
    print("2. Navigate to https://studio.youtube.com and verify your channel access.")
    print("3. Navigate to https://www.instagram.com and log in to your Instagram account.")
    print("4. When you are finished, return here and press Enter to save and close.")
    print("=" * 60 + "\n")

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(CHROME_PROFILE_DIR),
            headless=False,
            channel="chrome",  # Uses local Chrome if available, or falls back to Chromium
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-first-run",
                "--no-default-browser-check",
            ],
            viewport={"width": 1280, "height": 800},
        )

        page = context.new_page()
        page.goto("https://accounts.google.com/")

        input("\n>>> Press ENTER after you have completed logging in to close and save session... <<<")
        context.close()
        logger.info("Authentication session saved successfully!")

if __name__ == "__main__":
    launch_auth_browser()
