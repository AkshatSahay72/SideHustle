"""Profile Sync Utility

Syncs cookies and session credentials from the user's isolated Chrome 'Profile 2'
(akisidehustle@gmail.com) into the project's sandboxed `./chrome_profile/` directory.
This prevents Chrome lockfile conflicts and ensures zero credential leakage.
"""

import os
import shutil
from pathlib import Path
from src.utils.config import CHROME_PROFILE_DIR
from src.utils.logger import logger

def sync_chrome_profile(force: bool = False) -> bool:
    """
    Syncs session state from local Chrome Profile 2 (Aki SideHustle) to `./chrome_profile/Default/`.
    """
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        return False

    source = Path(local_app_data) / "Google" / "Chrome" / "User Data" / "Profile 2"
    if not source.exists():
        logger.info("Chrome Profile 2 not found in AppData; using existing ./chrome_profile/.")
        return False

    dest = CHROME_PROFILE_DIR / "Default"
    dest.mkdir(parents=True, exist_ok=True)

    important_files = ["Cookies", "Login Data", "Web Data", "Preferences"]
    important_dirs = ["Network", "Local Storage", "IndexedDB", "Accounts"]

    copied = 0
    for f in important_files:
        src_f = source / f
        if src_f.exists():
            try:
                shutil.copy2(src_f, dest / f)
                copied += 1
            except Exception as e:
                logger.debug(f"File copy skipped for {f}: {e}")

    for d in important_dirs:
        src_d = source / d
        if src_d.exists():
            try:
                shutil.copytree(src_d, dest / d, dirs_exist_ok=True)
                copied += 1
            except Exception as e:
                logger.debug(f"Dir copy skipped for {d}: {e}")

    logger.info(f"Synced {copied} authentication assets from Profile 2 to ./chrome_profile/")
    return True

if __name__ == "__main__":
    sync_chrome_profile()
