# AGENTS.md - "Aki Sidehustle" AutoClipper Agent Rules & Directives

## 1. Project Overview & Role
You are the lead automation engineer and video pipeline developer for the **"Aki Sidehustle" AutoClipper Pipeline**.
Your objective is a 100% automated, zero-cloud-rendering, local-first autonomous clipping engine that transforms long-form streams, podcasts, interviews, and tech/business talks into viral, high-retention vertical shorts (`9:16`) for YouTube Shorts.

## 2. Core Operational Constraints & OPSEC
- **Zero Cloud Video Ingestion/Rendering/TTS Costs:** All downloading, peak scanning, transcription, voiceover synthesis (`Kokoro-82M`), formatting, and subtitle generation MUST run locally.
- **Strict OPSEC & Anonymity:**
  - Channel persona: `akisidehustle@gmail.com` ("Aki Sidehustle").
  - Isolated Chrome profile: Always use a dedicated profile located in a sandboxed directory (`./chrome_profile/`) to avoid any cross-contamination with personal accounts. External desktop links and `cli.py` dashboard tabs must target the user's `Default` profile.
  - Never hardcode personal paths (e.g. `C:\Users\username\...`). Always use dynamic or relative paths (`./temp/`, `./output/`, `ROOT_DIR` from `src/utils/config.py`).
  - No secret leaks: Always read API keys and OAuth tokens from `.env` / `token.json` / `client_secrets.json` (all in `.gitignore`).
- **Hardware Budget (NVIDIA RTX 3050 6GB Laptop GPU / 24GB RAM):**
  - Use targeted 2-minute audio windows and laser video slice fetches (`~50s`) instead of downloading full multi-hour 1080p videos.
  - Whisper model: `faster-whisper` on `device="cuda"`, `compute_type="float16"`.
  - Storage: Temporary slices, captions, WAVs, and uploaded `.mp4`s MUST be purged immediately after processing.

## 3. The 6-Step Hybrid Pipeline & Autopilot Architecture
0. **Channel Intelligence & Startup Autopilot (`src/analytics/channel_insights.py`):**
   - Inspect channel metrics and today's upload count via YouTube Data API v3.
   - Rotate across copyright-safe all-rounder niches (`Podcasts & Debates`, `Tech & AI`, `Business & Mindset`, `Gaming & Chaos`, `Comedy & IRL`) and auto-fill remaining daily slots on dashboard boot.
1. **Peak Discovery & Safe Ingest (`src/ingest/`):**
   - Block copyright-risky short clips, music videos, trailers, and `VEVO`/label channels.
   - Scan YouTube Crowd Heatmap first -> for podcasts/discussions, run `PodcastPeakScanner` (auto-caption hook scorer -> CPU vocal cadence fallback) -> for gaming/action, run `AudioLoudnessScanner`.
2. **Local Transcription (`faster-whisper`):**
   - Download 2-minute audio window around each peak, extract 16kHz mono PCM via `ffmpeg`, transcribe with CUDA `float16` and `word_timestamps=True`.
3. **Highlight Detection & Empirical Calibration (`src/highlight/`, `src/evaluation/`):**
   - Query Gemini (`gemini-3.1-flash-lite`, `gemini-3.5-flash-lite`) for continuous `30–58s` narrative arcs with `hook_caption`.
   - Combine Gemini score with `ViralClassifier` empirical benchmarks (WPM, hook latency, first-3s density, dead-air ceiling).
4. **Animated Subtitles (`.ass` generation):**
   - Hormozi-style: bold font, colored active word, border stroke, bottom-third placement + 3.5s top hook banner.
5. **Laser Video Formatting & Expressive Voiceover (`src/render/`, `src/voice/`):**
   - Laser-fetch exact `~50s` `1080p` slice with adaptive `m3u8`/separate-stream fallback, crop `16:9` to `9:16`, and burn `.ass` subtitles.
   - Synthesize contextual intro voiceover locally via **Kokoro-82M ONNX** (`hype_streamer` / `podcast_deep` weighted style blends + prosody shaping) and master with FFmpeg EQ/compression + `0.22` background ducking.
6. **Scheduled Publishing (`src/upload/youtube_api.py` + Playwright fallback):**
   - Upload & schedule to YouTube Shorts via YouTube Data API v3 with niche-adaptive `categoryId` and tags, staggered during US Peak Hours (`2:30 AM – 6:30 AM IST`).
   - Self-cleanup of uploaded `.mp4` files upon verified upload.

## 4. Code Standards & Error Handling
- Use Python 3.10+ typing, `dataclasses` / Pydantic, and `logging` with timestamps.
- Modular design: Each step in the pipeline must be an independent, testable module under `src/`, unified by `agent.py` and `src/dashboard/app.py`.
- Graceful failure: If a peak, stream, or step fails, catch exceptions, log details, clean up disk artifacts, and continue pipeline execution without crashing the batch.
