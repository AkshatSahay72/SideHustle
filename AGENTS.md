# AGENTS.md - "Aki Sidehustle" AutoClipper Agent Rules & Directives

## 1. Project Overview & Role
You are the lead automation engineer and video pipeline developer for the **"Aki Sidehustle" AutoClipper Pipeline**.
Your objective is a 100% automated, zero-cost, local-first nightly clipping engine that transforms long-form GTA 6 streams into viral, high-retention vertical shorts (9:16) for YouTube Shorts and Instagram Reels.

## 2. Core Operational Constraints & OPSEC
- **Zero Cloud Video Ingestion/Rendering Costs:** All downloading, transcription, audio extraction, formatting, and subtitle generation MUST run locally.
- **Strict OPSEC & Anonymity:**
  - Channel persona: `akisidehustle@gmail.com` ("Aki Sidehustle").
  - Isolated Chrome profile: Always use a dedicated profile located in a sandboxed directory (e.g. `./chrome_profile/` or specified non-sync profile) to avoid any cross-contamination with personal accounts.
  - Never hardcode personal paths (e.g. `C:\Users\username\...`). Always use dynamic or relative paths (`./temp/`, `./output/`, `pathlib.Path(__file__).parent`).
  - No secret leaks: Always read API keys from environment variables or a `.env` file that is in `.gitignore`.
- **Hardware Budget (NVIDIA RTX 3050 6GB Laptop GPU / 24GB RAM):**
  - Download and transcribe in 10-minute chunks to prevent VRAM overflow.
  - Whisper model: `faster-whisper` on `device="cuda"`, `compute_type="float16"`.
  - Storage: Temporary chunks and raw streams MUST be purged immediately after processing (`temp/` and raw files cleaned up with `os.remove`).

## 3. The 6-Step Pipeline Architecture
1. **Ingest (`yt-dlp`):** Download recent streams in 10-minute segments / 1080p stream capture into `./temp/`.
2. **Transcription (`faster-whisper`):** Extract audio via `ffmpeg`, transcribe with CUDA float16 and `word_timestamps=True`.
3. **Highlight Detection (Gemini Free Tier API):**
   - Query Gemini with chunk JSON and the strict prompt schema.
   - Enforce continuous 30-59s clip duration, viral title (<60 chars), description with GTA 6 tags.
   - Discard unengaging chunks without forcing clips (`status: failed_needs_new_chunk`).
4. **Animated Subtitles (`.ass` generation):**
   - Hormozi-style: bold font, colored active word, border stroke, centered bottom-third / vertical center.
5. **Video Formatting (`ffmpeg`):**
   - Crop 16:9 to 9:16 (`crop=ih*9/16:ih`).
   - Hardcode/burn `.ass` subtitles using FFmpeg's `ass` / `subtitles` filter.
   - Render to `./output/`.
6. **Headless Multi-Platform Upload (`Playwright`):**
   - YouTube Shorts & Instagram Reels (Skip TikTok).
   - Use persistent Chrome profile.
   - Anti-spam limits: 3-5 uploads per platform daily.
   - Scheduling: Stagger publish times during US Peak Hours (2:30 AM - 6:30 AM IST) with randomized minute offsets.
   - Human simulation delays (`time.sleep(random.uniform(2.5, 6.0))`).
   - Self-cleanup of output `.mp4` once successfully uploaded.

## 4. Code Standards & Error Handling
- Use Python 3.10+ typing, `dataclasses` / Pydantic, and `logging` with timestamps.
- Modular design: Each step in the pipeline must be an independent, testable module under `src/` or `modules/`, unified by `agent.py`.
- Graceful failure: If a chunk or step fails, catch exceptions, log details, clean up disk artifacts, and continue pipeline execution without crashing the entire batch.
