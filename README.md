# Aki Sidehustle — Autonomous Shorts Pipeline

A local-first, zero-cloud-rendering autonomous video clipping and publishing engine. It transforms long-form streams, podcasts, interviews, and tech/business talks into vertical `9:16` YouTube Shorts with Hormozi-style animated subtitles, local neural voiceover hooks, empirical virality scoring, and staggered US peak-hour scheduling.

---

## Architecture Overview

### 1. Channel Intelligence & Zero-Touch Autopilot (`src/analytics/channel_insights.py`)
- **Live YouTube Insights:** Connects to YouTube Data API v3 (`token.json`) to read subscriber/view counts, recent Shorts performance (`views`, `likes`, `comments`, `views_per_hour`), and today's upload count (including private scheduled Shorts).
- **All-Rounder Niche Strategist:** Classifies channel performance across 5 niches (`Podcasts & Debates`, `Tech & AI`, `Business & Mindset`, `Gaming & Chaos`, `Comedy & IRL`) and uses Gemini to recommend fresh, copyright-safe, long-form queries while rotating niches daily.
- **Startup Autopilot (`src/dashboard/app.py`):** Launching the dashboard automatically checks today's YouTube upload count against the configured daily goal (`3/day` or `5/day`) and dispatches background batches if slots remain.

### 2. Hybrid 6-Step Clipping Pipeline (`agent.py`)
1. **Peak Discovery & Copyright-Safe Ingest (`src/ingest/`):**
   - Filters out copyright-risky short clips, music videos, trailers, and `VEVO`/label channels (`VideoDownloader._is_copyright_risk`), enforcing `>= 5–10 min` long-form sources.
   - **Tier 1 (Crowd Heatmap):** Extracts YouTube `Most Replayed` peaks (`HeatmapExtractor`) with zero media download.
   - **Tier 2 (Podcast Mode — `PodcastPeakScanner`):** Fetches YouTube auto-captions (`.json3`/`.vtt`) without downloading media and scores 90s windows for curiosity hooks, question density, audience reactions, and WPM bursts; falls back to CPU vocal cadence & turn-taking analysis (`scan_vocal_cadence`) when captions are disabled.
   - **Tier 3 (Gaming/Action Fallback — `AudioLoudnessScanner`):** Scans lightweight audio on CPU (`numpy`) for decibel/RMS spikes.
2. **Local GPU Transcription (`src/transcribe/transcriber.py`):**
   - Downloads only a targeted 2-minute audio window around each peak and transcribes locally with `faster-whisper` (`device="cuda"`, `compute_type="float16"`, `word_timestamps=True`).
3. **Highlight Detection & Empirical Calibration (`src/highlight/detector.py`, `src/evaluation/`):**
   - Queries Gemini (`gemini-3.1-flash-lite` / `gemini-3.5-flash-lite`) for a continuous `30–58s` narrative arc with a punchy `hook_caption`.
   - Blends Gemini scoring with `ViralClassifier`, calibrated empirically against real viral vs. low-view Shorts (WPM, first-word latency, first-3s word density, dead-air ceiling).
4. **Animated Subtitles (`src/subtitles/generator.py`):**
   - Generates Hormozi-style `.ass` subtitles with active-word highlighting and a `3.5s` top hook banner.
5. **Laser 9:16 Render & Local Voiceover Mastering (`src/render/cropper.py`, `src/voice/voiceover.py`):**
   - Downloads only the exact `~50s` `1080p` video slice (`download_targeted_video_slice` with adaptive `m3u8`/separate-stream format fallback) and crops to `1080x1920` with burned-in `.ass` subtitles.
   - Synthesizes an expressive intro voiceover hook locally using **Kokoro-82M ONNX** (`models/kokoro/`) with weighted voice style blending (`hype_streamer` = `am_fenrir` + `am_onyx`; `podcast_deep` = `am_onyx` + `am_michael`), prosody punctuation shaping, and FFmpeg studio vocal mastering (140Hz chest warmth, 3.2kHz presence, compression, `normalize=0` mixing, and `0.22` background ducking).
6. **YouTube Scheduling & Cleanup (`src/upload/youtube_api.py`, `src/upload/uploader.py`):**
   - Uploads via **YouTube Data API v3** with niche-adaptive `categoryId` and tags, staggered across US peak hours (`2:30 AM – 6:30 AM IST`).
   - Purges temporary slices/audio (`./temp/`) and uploaded `.mp4`s (`./output/`) automatically.

---

## Quick Start & CLI (`cli.py`)

```bash
# Launch the Control Center Dashboard (opens at http://127.0.0.1:8000)
sidehustle

# Run a relentless clipping job from CLI
sidehustle clip --query "Lex Fridman podcast full episode 2026" --count 3

# Generate a local review batch for 1-10 rating in the UI
sidehustle batch --count 10

# Resume from saved checkpoint
sidehustle resume

# Publish top-rated review clips to YouTube Shorts
sidehustle upload

# Recalibrate empirical YouTube Shorts benchmarks
sidehustle calibrate
```

---

## Key Directories & OPSEC
- `src/analytics/`: `channel_insights.py` (YouTube Data API analytics & all-rounder query strategist)
- `src/ingest/`: `downloader.py`, `heatmap.py`, `podcast_scanner.py`, `audio_scanner.py`, `selector.py`
- `src/transcribe/`, `src/highlight/`, `src/subtitles/`, `src/render/`, `src/voice/`, `src/upload/`
- `src/dashboard/`: `app.py` (FastAPI backend + Autopilot lifespan) & `static/index.html` (dark-mode control console)
- **OPSEC:** Credentials live in `.env` and `token.json` (gitignored); Playwright uses isolated `./chrome_profile/`; no hardcoded personal user paths.
