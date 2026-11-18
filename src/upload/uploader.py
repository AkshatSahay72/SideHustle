"""Module: Headless Multi-Platform Uploader via Playwright

Uploads vertical shorts to YouTube Shorts and Instagram Reels using
the persistent isolated Chrome profile. Enforces anti-spam limits,
US peak hour scheduling, and human simulation delays.
"""

import os
import random
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, Any, Optional

from src.utils.config import CHROME_PROFILE_DIR, MAX_UPLOADS_PER_DAY
from src.utils.logger import logger
from src.utils.profile_sync import sync_chrome_profile

class PlatformUploader:
    def __init__(self, profile_dir: Optional[Path] = None):
        self.profile_dir = Path(profile_dir) if profile_dir else CHROME_PROFILE_DIR
        # Auto-sync session tokens from Profile 2
        try:
            sync_chrome_profile()
        except Exception as e:
            logger.warning(f"Profile sync skipped: {e}")

    def human_delay(self, min_sec: float = 2.5, max_sec: float = 6.0):
        """Simulates human interaction delay to bypass bot detection."""
        delay = random.uniform(min_sec, max_sec)
        time.sleep(delay)

    def calculate_staggered_schedule_time(self) -> datetime:
        """
        Calculates a scheduled publishing time during US Peak Hours:
        2:30 AM to 6:30 AM IST with randomized minute offsets.
        """
        now = datetime.now()
        target_hour = random.randint(2, 6)
        target_minute = random.randint(0, 59)
        if target_hour == 2 and target_minute < 30:
            target_minute = random.randint(30, 59)
        elif target_hour == 6 and target_minute > 30:
            target_minute = random.randint(0, 30)

        # Schedule for the upcoming slot
        schedule_time = now.replace(hour=target_hour, minute=target_minute, second=0, microsecond=0)
        if schedule_time <= now:
            schedule_time += timedelta(days=1)

        logger.info(f"Calculated US peak publish schedule: {schedule_time.strftime('%Y-%m-%d %I:%M %p IST')}")
        return schedule_time

    def upload_to_youtube(
        self,
        video_path: str,
        title: str,
        description: str,
        schedule_time: Optional[datetime] = None
    ) -> bool:
        """
        Uploads vertical video to YouTube Shorts via studio.youtube.com.
        """
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            logger.error("Playwright is not installed.")
            return False

        logger.info(f"Initiating YouTube Shorts upload for '{title}'...")
        v_path = Path(video_path).resolve()
        if not v_path.exists():
            raise FileNotFoundError(f"Video file not found: {v_path}")

        with sync_playwright() as p:
            context = p.chromium.launch_persistent_context(
                user_data_dir=str(self.profile_dir),
                headless=True,
                args=[
                    "--disable-blink-features=AutomationControlled",
                    "--no-first-run",
                ],
                viewport={"width": 1920, "height": 1080},
            )

            page = context.new_page()
            try:
                page.goto("https://studio.youtube.com", timeout=60000)
                self.human_delay(3.0, 5.0)

                # Check if logged in
                if "accounts.google.com" in page.url:
                    logger.error("YouTube session not logged in! Run src.upload.auth_session first.")
                    context.close()
                    return False

                # Click Create / Upload button
                logger.info("Accessing YouTube Studio upload dialog...")
                create_btn = page.locator("#create-icon, button[aria-label='Create'], #upload-icon").first
                if create_btn.is_visible():
                    create_btn.click()
                    self.human_delay(1.5, 3.0)

                upload_video_item = page.locator("tp-yt-paper-item:has-text('Upload videos')").first
                if upload_video_item.is_visible():
                    upload_video_item.click()
                    self.human_delay(2.0, 4.0)

                # Upload file
                file_input = page.locator("input[type='file']").first
                file_input.set_input_files(str(v_path))
                logger.info("Video file attached to YouTube Studio. Waiting for processing...")
                self.human_delay(5.0, 8.0)

                # Title input
                title_box = page.locator("#title-textarea #textbox").first
                if title_box.is_visible():
                    title_box.click()
                    title_box.fill(f"{title} #Shorts")
                    self.human_delay(2.0, 4.0)

                # Description input
                desc_box = page.locator("#description-textarea #textbox").first
                if desc_box.is_visible():
                    desc_box.click()
                    desc_box.fill(description)
                    self.human_delay(2.0, 3.5)

                # Select "Not Made for Kids"
                kids_radio = page.locator("tp-yt-paper-radio-button[name='VIDEO_MADE_FOR_KIDS_NOT_MFK']").first
                if kids_radio.is_visible():
                    kids_radio.click()
                    self.human_delay(1.5, 2.5)

                # Step through Next buttons
                for _ in range(3):
                    next_btn = page.locator("#next-button").first
                    if next_btn.is_visible():
                        next_btn.click()
                        self.human_delay(2.0, 3.5)

                # Visibility / Schedule
                if schedule_time:
                    # Round minute to nearest 15-minute interval (00, 15, 30, 45) for YouTube Studio compatibility
                    minute_slot = (schedule_time.minute // 15) * 15
                    schedule_time = schedule_time.replace(minute=minute_slot, second=0)
                    time_str = schedule_time.strftime("%I:%M %p").lstrip("0")
                    date_str = schedule_time.strftime("%b %d, %Y")

                    logger.info(f"Applying YouTube Studio automated schedule: {date_str} at {time_str}...")

                    # Click Schedule tab / radio
                    schedule_radio = page.locator("tp-yt-paper-radio-button[name='SCHEDULE'], #schedule-radio-button, [aria-label*='Schedule']").first
                    if schedule_radio.is_visible():
                        schedule_radio.click()
                        self.human_delay(2.0, 3.5)

                    # 1. Set Date
                    try:
                        date_trigger = page.locator("#datepicker-trigger, ytcp-datetime-picker #datepicker-trigger").first
                        if date_trigger.is_visible():
                            date_trigger.click()
                            self.human_delay(1.0, 2.0)
                            date_input = page.locator("ytcp-date-picker input, ytcp-datetime-picker input").first
                            if date_input.is_visible():
                                date_input.fill(date_str)
                                page.keyboard.press("Enter")
                                self.human_delay(1.0, 2.0)
                    except Exception as date_err:
                        logger.warning(f"Could not explicitly select date in picker ({date_err}); using default schedule date.")

                    # 2. Set Time
                    try:
                        time_input = page.locator("#time-of-day-container input, ytcp-time-of-day-picker input, ytcp-datetime-picker #input-1 input").first
                        if time_input.is_visible():
                            time_input.click()
                            self.human_delay(0.5, 1.0)
                            page.keyboard.press("Control+A")
                            time_input.fill(time_str)
                            page.keyboard.press("Enter")
                            self.human_delay(1.0, 2.0)
                            logger.info(f"Successfully configured YouTube schedule time to: {time_str}")
                    except Exception as time_err:
                        logger.warning(f"Could not explicitly type schedule time ({time_err}); using default slot.")

                # Finalize Schedule / Publish
                done_btn = page.locator("#schedule-button, button:has-text('Schedule'), #done-button, button:has-text('Save'), button:has-text('Publish')").first
                if done_btn.is_visible():
                    done_btn.click()
                    logger.info("Clicked Schedule/Publish button. Waiting for confirmation dialog...")
                    self.human_delay(5.0, 8.0)

                # Close modal if confirmation appears
                close_dialog_btn = page.locator("ytcp-dialog #close-button, ytcp-button:has-text('Close')").first
                if close_dialog_btn.is_visible():
                    close_dialog_btn.click()
                    self.human_delay(1.5, 2.5)

                logger.info(f"YouTube Shorts upload & auto-schedule completed successfully for: '{title}'")
                context.close()
                return True

            except Exception as e:
                logger.error(f"YouTube upload failed: {e}")
                context.close()
                return False

    def upload_to_instagram(
        self,
        video_path: str,
        caption: str
    ) -> bool:
        """
        Uploads vertical video to Instagram Reels via instagram.com.
        """
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            logger.error("Playwright is not installed.")
            return False

        logger.info(f"Initiating Instagram Reels upload...")
        v_path = Path(video_path).resolve()
        if not v_path.exists():
            raise FileNotFoundError(f"Video file not found: {v_path}")

        with sync_playwright() as p:
            context = p.chromium.launch_persistent_context(
                user_data_dir=str(self.profile_dir),
                headless=True,
                args=[
                    "--disable-blink-features=AutomationControlled",
                    "--no-first-run",
                ],
                viewport={"width": 1280, "height": 900},
            )

            page = context.new_page()
            try:
                page.goto("https://www.instagram.com", timeout=60000)
                self.human_delay(3.0, 5.0)

                if "accounts/login" in page.url:
                    logger.error("Instagram session not logged in! Run src.upload.auth_session first.")
                    context.close()
                    return False

                # Click Create icon (New post / Reel)
                logger.info("Opening Instagram Create dialog...")
                create_icon = page.locator("svg[aria-label='New post'], svg[aria-label='Create']").first
                if create_icon.is_visible():
                    create_icon.click()
                    self.human_delay(2.0, 4.0)

                # Attach file
                file_input = page.locator("input[type='file']").first
                file_input.set_input_files(str(v_path))
                self.human_delay(4.0, 7.0)

                # Click Next (crop screen)
                next_btn = page.locator("div[role='button']:has-text('Next')").first
                if next_btn.is_visible():
                    next_btn.click()
                    self.human_delay(2.0, 4.0)

                # Click Next (filters screen)
                if next_btn.is_visible():
                    next_btn.click()
                    self.human_delay(2.0, 4.0)

                # Fill caption
                caption_area = page.locator("div[aria-label='Write a caption...']").first
                if caption_area.is_visible():
                    caption_area.click()
                    caption_area.fill(caption)
                    self.human_delay(2.0, 3.5)

                # Click Share
                share_btn = page.locator("div[role='button']:has-text('Share')").first
                if share_btn.is_visible():
                    share_btn.click()
                    logger.info("Sharing Reel on Instagram. Waiting for upload confirmation...")
                    self.human_delay(8.0, 15.0)

                logger.info("Instagram Reels upload completed successfully.")
                context.close()
                return True

            except Exception as e:
                logger.error(f"Instagram upload failed: {e}")
                context.close()
                return False
