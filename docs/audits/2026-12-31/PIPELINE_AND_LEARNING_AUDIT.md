# PIPELINE, LEARNING, ANALYTICS & TEST AUDIT
**Date:** `2026-12-31` | **Mode:** Strictly Read-Only

## End-to-End Pipeline Status (Shorts)
- **Discovery & Query Selection (`AdaptiveQuerySelector`):** Active in `agent.py`, rollback toggle `use_learning_selector=False` intact. **Defect found:** `16/16` live selections fell into `proven` (`0` `experimental`, `0` `urgent_news`) because single-token matching matched generic words (`podcast`, `moments`, `stream`) against `clip_evaluations.title`.
- **Source Acquisition & Transcription:** `yt-dlp` laser slice + `faster-whisper` (`small`, `cuda`, `float16`). Working.
- **Visual Analysis:** `LocalVisualAnalyzer` (`moondream:latest`, `keep_alive: 0`) + burned-in caption dedup active in `agent.py`. `7` scans / `21` keyframes cached.
- **Style Selection & Rendering:** `AdaptiveStyleEngine` (`style_v1.0`) picks framing (`center`/`cinema_blur`), narration preset, and duck factor. FFmpeg NVENC/libx264 working.
- **Voiceover & Captions:** `Chatterbox (multilingual_v3)` + final-audio caption sync (skipped automatically when burned-in captions detected).
- **Video QA (`VideoQAAgent`, `vqa_v1.0`):** Wired pre-upload; unit-tested with real FFmpeg clips; **`0` live rows** yet in `video_qa_reports`.
- **Publishing (`PublishingQueue`):** **`68 PUBLISHED`, `1 NEEDS_APPROVAL`, `0 YOUTUBE_PROCESSING`, `8 FAILED` (historical)**. Logging bug (`Unknown error`) fixed in `731bbed`.

## Actual YouTube Channel Outcomes (`growth_intelligence.db`)
- **Latest snapshots (`n=120`):**
  - Total views: **`949`**
  - Total likes: **`4`**
  - Total comments: **`1`**
  - `shares`: **`NULL`**
  - `subscribers_gained`: **`NULL`**
  - `avg_pct_viewed`: **`NULL`**
- **Top 5 Videos by Views:**
  1. `Karan Veer Mehra Savage Attitude Moments! #Shorts` — `124` views, `0` likes, `0` comments
  2. `Gullu vs Qazi: Bigg Boss Funniest Fight! #Shorts` — `66` views, `1` like
  3. `Tanmay Bhat ROASTS Big Boss Contestants! #Shorts` — `60` views, `0` likes
  4. `Keeho's Unhinged Live Moment: Are They Twins?! #Shorts` — `39` views, `2` likes
  5. `Streamers Who Almost Died On Camera` — `37` views, `0` likes

> **Key diagnosis:** The learning engine is NOT getting YouTube Analytics API retention (`avg_pct_viewed`), `subscribers_gained`, or `shares` — only public Data API v3 view/like/comment counts.

## Long-Form Production Audit
- `longform_opportunities`: `10` rows (auto-bridged from top Shorts).
- `longform_weekly_plan`: `1` row.
- `longform_research_dossiers`: `0` rows (implemented in `55bab49`, dry-run verified on `Artificial intelligence`).
- `longform_videos`: `0` rows (**no multi-minute automated video assembler/uploader yet**).

## Read-Only Test Suite Results
- **Command:** `.venv\Scripts\python.exe -m unittest discover -s tests -q`
- **Test files:** `19` (`test_*.py`)
- **Total tests:** **`71`**
- **Passed:** **`71`** | **Failed:** **`0`** | **Errors:** **`0`**
- **Duration:** `20.193s`
- **Observation:** Numerous `ResourceWarning: unclosed database in <sqlite3.Connection>` warnings from older DB helpers (non-failing, P2 cleanup).
