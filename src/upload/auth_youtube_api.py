"""Interactive Setup & Authorization Helper for YouTube Data API v3

Run this script to authenticate your YouTube channel once:
    python -m src.upload.auth_youtube_api
"""

import sys
from pathlib import Path

# Add project root to sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from src.utils.config import ROOT_DIR
from src.upload.youtube_api import YouTubeAPIScheduler, CLIENT_SECRETS_FILE, TOKEN_FILE

def authenticate():
    print("\n" + "=" * 65)
    print("   SIDEHUSTLE - YOUTUBE DATA API V3 AUTHORIZATION")
    print("=" * 65)

    if not CLIENT_SECRETS_FILE.exists():
        print("\n[!] 'client_secrets.json' was NOT found in your project root!")
        print("\nPlease follow these 4 quick steps:")
        print("1. Go to Google Cloud Console: https://console.cloud.google.com/")
        print("2. Make sure you are signed in as: akisidehustle@gmail.com")
        print("3. Enable 'YouTube Data API v3'.")
        print("4. Go to 'APIs & Services' -> 'Credentials' -> 'Create Credentials' -> 'OAuth client ID'.")
        print("   - Application type: Desktop app")
        print("   - Download JSON and save it as 'client_secrets.json' in this folder:\n  ", ROOT_DIR)
        print("=" * 65 + "\n")
        return

    print(f"\n[+] Found '{CLIENT_SECRETS_FILE.name}'.")
    print("[*] Launching browser to authorize 'SideHustle' channel...")

    scheduler = YouTubeAPIScheduler()
    try:
        service = scheduler.get_authenticated_service(allow_interactive=True)
        # Verify access by fetching channel info
        request = service.channels().list(part="snippet", mine=True)
        response = request.execute()
        if "items" in response and response["items"]:
            channel_title = response["items"][0]["snippet"]["title"]
            print(f"\n[✓] SUCCESS: Connected to YouTube Channel: '{channel_title}'!")
            print(f"[✓] Token cached at: {TOKEN_FILE.name}")
            print("Now the pipeline will automatically upload and schedule up to 5 videos daily!\n")
        else:
            print("\n[✓] Authentication successful! Token cached.")
    except Exception as e:
        print(f"\n[X] Authentication failed: {e}\n")

if __name__ == "__main__":
    authenticate()
