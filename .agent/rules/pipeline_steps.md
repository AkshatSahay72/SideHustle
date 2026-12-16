# 6-Step Hybrid Pipeline Implementation Rules

### Step 1: Peak Discovery & Safe Ingest (`src/ingest/`)
- Enforce copyright safety in `VideoDownloader.discover_streams`: block music videos, trailers, soundtracks, `VEVO`/label channels, and videos shorter than `300s` (preferring `10m–2h` long-form sources).
- Peak detection cascade:
  1. `HeatmapExtractor.fetch_heatmap_peaks()` (YouTube `Most Replayed` crowd markers, zero media download).
  2. For podcast/discussion content (`is_podcast_content`): `PodcastPeakScanner.scan_captions()` (`.json3`/`.vtt` hook & WPM burst scorer) -> fallback to `PodcastPeakScanner.scan_vocal_cadence()` (CPU VAD turn-taking + ZCR/RMS variance).
  3. For gaming/action content: `AudioLoudnessScanner.scan_peaks()` (CPU rolling RMS dB spikes).

### Step 2: Local Transcription (`faster-whisper`)
- Download only a 2-minute audio window around each candidate peak into `./temp/`.
- Model: `faster-whisper` (`small`) on NVIDIA GPU: `WhisperModel("small", device="cuda", compute_type="float16")`.
- Extract with `word_timestamps=True` and retain `(word, start, end)` timings.

### Step 3: Highlight Detection & Empirical Scoring (`src/highlight/`, `src/evaluation/`)
- Primary models: `gemini-3.1-flash-lite` -> `gemini-3.5-flash-lite` via Google GenAI SDK.
- Enforce continuous `30.0–58.0s` buildup + climax arc and punchy `hook_caption` (no clickbait/outdated years).
- Combine Gemini score with `ViralClassifier` empirical benchmarks (target WPM, first-word latency, first-3s word count, max silence).

### Step 4: Animated Subtitles (`.ass`)
- Parse word timestamps for the selected clip interval.
- Build ASS subtitle script with Hormozi-style active-word highlighting (`BorderStyle=1`, `Outline=3`) and a `3.5s` top hook banner.

### Step 5: Laser 9:16 Render & Local Voiceover Mastering (`ffmpeg` + `Kokoro-82M`)
- Laser-fetch exact `~50s` `1080p` slice via `download_targeted_video_slice` (`bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=1080]+bestaudio/best[height<=1080]/best`).
- Crop `16:9` to `9:16` (`crop=ih*9/16:ih`), scale to `1080x1920`, burn `.ass` subtitles, and output to `./output/`.
- Synthesize local intro hook via `VoiceoverEngine` (`Kokoro-82M` ONNX with weighted voice style blends `hype_streamer`/`podcast_deep`, `speed=1.08`, prosody punctuation shaping) and master with FFmpeg studio EQ/compression + `normalize=0` mix + `0.22` background ducking.

### Step 6: Scheduled YouTube Upload (`YouTube Data API v3` + Playwright fallback)
- Upload & schedule via `YouTubeAPIScheduler` with niche-adaptive `categoryId` (`20` Gaming, `28` Science & Tech, `23` Comedy, `22` People & Blogs) and tags.
- Stagger publish times during US Peak Hours (`2:30 AM – 6:30 AM IST`) with randomized minute offsets.
- Auto-clean temporary files (`./temp/`) and uploaded `.mp4`s (`./output/`) upon verified upload.
