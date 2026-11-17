# 6-Step Pipeline Implementation Rules

### Step 1: Ingestion (`yt-dlp`)
- Download 1080p landscape stream or video.
- Cut or download in ~10-minute chunks to prevent VRAM spikes during transcription.
- Store temporarily in `./temp/`.

### Step 2: Local Transcription (`faster-whisper`)
- Model: `faster-whisper` (e.g. `small` or `medium` for English) on NVIDIA GPU:
  `WhisperModel(model_size_or_path, device="cuda", compute_type="float16")`.
- Audio extraction using FFmpeg.
- Extract with `word_timestamps=True`.
- Retain word list with `(word, start, end)`.

### Step 3: Highlight Detection (Gemini Free Tier API)
- Model: `gemini-1.5-flash` or `gemini-2.0-flash` (free tier via Google GenAI SDK).
- Strictly follow the prompt and JSON schema in PRD Section 5:
  ```json
  {
    "status": "success",
    "clip_start": float,
    "clip_end": float,
    "title": "string",
    "description": "string"
  }
  ```
  Or `{"status": "failed_needs_new_chunk"}`.
- Duration validation: `clip_end - clip_start` must be between 30.0 and 59.0 seconds.

### Step 4: Animated Subtitles (`.ass`)
- Parse word timestamps for the selected clip interval.
- Build ASS subtitle script with Hormozi-style styling:
  - Font: Bold sans-serif (e.g., Arial Black / Montserrat / Impact).
  - High-visibility colors: bright yellow/green/cyan for active word, white for inactive words.
  - Black border/outline (`BorderStyle=1`, `Outline=3`).
  - Centered or bottom-third placement (`Alignment=2` or `Alignment=5`).

### Step 5: Video Formatting (`ffmpeg`)
- Accurate cut: `-ss {clip_start} -to {clip_end}` with stream re-encode.
- Crop 16:9 to 9:16 vertical: `crop=ih*9/16:ih`.
- Subtitle filter: `-vf "crop=ih*9/16:ih,ass=subtitles.ass"` (or appropriate escape for Windows paths).
- Output audio: AAC 192k; Video: H.264 nvenc or libx264.
- Save to `./output/`.

### Step 6: Headless Multi-Platform Upload (`Playwright`)
- YouTube Shorts + Instagram Reels.
- Load persistent Chrome context with the dedicated profile.
- Schedule publishing during US peak times (2:30 AM to 6:30 AM IST) with randomized minutes.
- Human simulation delays: `2.5` - `6.0` seconds.
- Auto-clean temporary chunk files and uploaded MP4s upon verified completion.
