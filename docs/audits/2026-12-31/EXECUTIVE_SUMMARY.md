# MASTER FORENSIC AUDIT — EXECUTIVE SUMMARY
**Date:** `2026-12-31` | **Mode:** Strictly Read-Only (zero production edits, zero commits) | **HEAD:** `55bab49`

## Direct Answers to the 15 Executive Questions

1. **What percentage of major system capabilities are genuinely verified working?**
   **~64% (14 of 22 scorecard areas** rated `VERIFIED WORKING` or `WORKING WITH LIMITATIONS`). Several recent additions (`VideoQAAgent`, `query_attribution`, `LongFormResearchAgent`) pass unit tests cleanly but have **`0` live production rows** so far.
2. **Five strongest existing components:**
   1. `PublishingQueue` + `reconcile_processing_jobs()` (`68 PUBLISHED`, `1 NEEDS_APPROVAL`, `0 YOUTUBE_PROCESSING`, `8 FAILED` historical).
   2. `CoreIdleWorker` + `TaskScheduler` (`4,774` completed tasks, `10` pending, active `ECO`/overnight scheduling).
   3. `TrendIntelligenceAgent` + verified world news queue (`236` trends, `4,592` observations, **`5` corroborated urgent news items**).
   4. `Dashboard` (`99` FastAPI routes, dynamic hardware telemetry, clean JS syntax, zero Vyro clutter).
   5. Test harness & secret hygiene (`71/71` tests `OK`, `0` hardcoded secrets in `src/` or `agent.py`).
3. **Five weakest existing components:**
   1. **YouTube Analytics Retention/Subscriber ingestion** — `shares`, `subscribers_gained`, and `avg_pct_viewed` are **`NULL` across all 120 latest snapshots** (`949` views, `4` likes, `1` comment total).
   2. **Snapshot & task storage hygiene** — `analytics_snapshots` has **`19,559` rows for 120 videos** (~163x/video); `core_dev_experiments` has `3,450` rows; `core_tasks` has `4,784` rows.
   3. **`AdaptiveQuerySelector` live bucketing** — All **`16/16`** live query selections fell into `proven` (`0` `experimental`, `0` `urgent_news`) due to broad single-token overlap (`podcast`, `moments`, `stream`) against `clip_evaluations.title`.
   4. **`shared_clip_engine.db` integration** — `sources`, `transcripts`, `candidate_moments`, and `workspace_candidate_decisions` all have **`0` rows** (only `local_visual_scans: 7` and `visual_keyframes: 21` are populated).
   5. **Long-form video production** — Research dossier agent exists (`lfr_v1.0`), but `longform_videos` = **`0` rows** and `longform_research_dossiers` = **`0` rows** (no automated multi-minute render/upload pipeline yet).
4. **Five biggest problems:**
   1. **Blind learning signal (P0/P1):** Learning cannot optimize retention, shares, or subscribers while latest snapshots lack `avg_pct_viewed`, `shares`, and `subscribers_gained` (`NULL`).
   2. **False `proven` classification (P1):** Broad token matching in `AdaptiveQuerySelector` starves the `experimental` and `urgent_news` buckets in live runs.
   3. **Unbounded DB/table bloat (P1):** `19,559` `analytics_snapshots` + `4,784` `core_tasks` + `4,899` `core_task_history` + `3,450` `core_dev_experiments` with no retention pruning.
   4. **Tiny VLM hallucinations (P2):** `moondream:latest` works locally with `keep_alive: 0`, but produces noisy descriptions on dark stage frames (e.g., `"urn of water..."`).
   5. **Unclosed `sqlite3.Connection` ResourceWarnings (P2):** Widespread `ResourceWarning: unclosed database` during test runs across older modules.
5. **Is the system genuinely autonomous?**
   **Partially.** Scheduling, trend/news research, self-learning notes, DB backups, queue reconciliation, and Shorts clipping/uploading run automatically. However, **long-form assembly, automatic segment repair, and editorial approval (`NEEDS_APPROVAL`)** still require manual review/future work.
6. **Is the system genuinely learning?**
   **Partially (data-gated, early stage).** It genuinely stores mistakes (`self_learn_notes` + `core_memories`), trains Stage 2 Ridge (`learning_experiments: 489` rows), and reads weights in `AdaptiveQuerySelector`. However, because **retention/subscriber columns are `NULL` in latest snapshots** and `query_attribution` has `0` rows, learning lift is **not yet proven**.
7. **Does the system understand visual video content?**
   **Yes, with limitations.** `LocalVisualAnalyzer` + `moondream:latest` runs strictly locally (`7` scans, `21` keyframes cached in `shared_clip_engine.db`) and checks burned-in captions. It does not perform face tracking or reliable dark-stage object recognition.
8. **Is video production quality being checked automatically?**
   **Implemented and unit-tested (`VideoQAAgent`, `vqa_v1.0`), `0` live production runs yet** (`video_qa_reports: 0`).
9. **Is the long-form workflow actually operational?**
   **Research & planning only.** `longform_opportunities` (`10` rows) and `longform_weekly_plan` (`1` row) exist; `longform_research_dossiers` (`0` rows) and `longform_videos` (`0` rows). Full multi-minute video assembly is **not implemented**.
10. **Is the dashboard accurately representing backend reality?**
    **Mostly yes.** Hardware labels, `99` routes, dynamic GPU/RAM/Whisper/TTS metrics, and Decision Log now reflect live state. Archived Vyro UI is removed.
11. **Is the system using laptop resources efficiently?**
    **Good runtime safety, high disk usage.** Live snapshot: `RAM 6.62 / 23.71 GB free (72% used)`, `RTX 3050 VRAM 93 / 6144 MB used (46°C)`, `CPU 23.2%`, `Disk 43.54 GB free`. `models/` uses **`10.5 GB`** (`10,747.52 MB`).
12. **What is preventing further channel growth?**
    Low per-video distribution (`949` total views across `120` snapshots; top video `124` views, only `4` likes and `1` comment) and missing retention/subscriber feedback so the system cannot tell *which* hooks retain viewers.
13. **Biggest architectural weakness:**
    Overlapping storage across **8 SQLite DBs + 26 JSON files**, including stale legacy `logs/daily_uploads.json` (frozen at `2026-12-06`) and an underused `shared_clip_engine.db`.
14. **Biggest opportunity for improvement:**
    Fix **YouTube Analytics API scope/sync** to capture real `avg_pct_viewed`, `subscribers_gained`, and `shares`, plus tighten `AdaptiveQuerySelector` token matching so the 60/40 proven/experimental/urgent-news loop genuinely fires.
15. **What should be fixed first?**
    1. Diagnose why `avg_pct_viewed`, `subscribers_gained`, and `shares` are `NULL` in latest `analytics_snapshots`.
    2. Tighten `AdaptiveQuerySelector` matching so fresh/experimental queries aren't falsely marked `proven`.
    3. Add retention/dedup pruning for `analytics_snapshots`, `core_tasks`, `core_task_history`, and `core_dev_experiments`.

## Master Health Scorecard

| # | Area | Status | Evidence |
|---|---|---|---|
| 1 | Core application stability | VERIFIED WORKING | `71/71` tests `OK`; clean git tree at `55bab49` |
| 2 | Agent orchestration | WORKING WITH LIMITATIONS | `agent.py` runs end-to-end; `shared_clip_engine.db` bypassed for Shorts |
| 3 | Autonomous scheduling | VERIFIED WORKING | `CoreIdleWorker`: `4,774` completed tasks, `10` pending |
| 4 | Topic discovery | WORKING WITH LIMITATIONS | Works via `query_generator()` + `AdaptiveQuerySelector` |
| 5 | Trend intelligence | VERIFIED WORKING | `236` trends, `4,592` obs, `5` corroborated urgent news items |
| 6 | Adaptive query selection | PARTIALLY WORKING | `16/16` live selections fell into `proven`; `query_attribution: 0` |
| 7 | Content evaluation | WORKING WITH LIMITATIONS | `490` `clip_evaluations`, `399` cached LLM evals |
| 8 | Visual understanding | WORKING WITH LIMITATIONS | `moondream:latest` local (`7` scans, `21` keyframes); noisy dark frames |
| 9 | Video editing | PARTIALLY WORKING | `AdaptiveStyleEngine` profiles active; no face-tracking/dynamic B-roll |
| 10 | Voiceover and audio | WORKING WITH LIMITATIONS | Chatterbox (`multilingual_v3`) + ducking; no automated LUFS master pass |
| 11 | Caption generation | WORKING WITH LIMITATIONS | Final-audio Whisper sync + burned-in caption dedup wired |
| 12 | Rendering | VERIFIED WORKING | FFmpeg NVENC/libx264 `9:16` `center`/`cinema_blur` |
| 13 | Video QA | IMPLEMENTED BUT NOT VERIFIED | `VideoQAAgent` unit-tested (`FFmpeg`), `0` live rows yet |
| 14 | YouTube publishing | VERIFIED WORKING | `68 PUBLISHED`, `1 NEEDS_APPROVAL`, `0 YOUTUBE_PROCESSING`, `8 FAILED` |
| 15 | Analytics | PARTIALLY WORKING | `19,559` snapshots (bloated); `shares`/`subs`/`avg_pct_viewed` = `NULL` |
| 16 | Learning and memory | PARTIALLY WORKING | `489` `learning_experiments`, `76` memories, `1` `self_learn_note`; blinded by NULL retention |
| 17 | Long-form research | IMPLEMENTED BUT NOT VERIFIED | `LongFormResearchAgent` dry-run tested, `0` persisted dossiers yet |
| 18 | Long-form production | NOT IMPLEMENTED | `longform_videos: 0`; no multi-minute assembler |
| 19 | Dashboard | VERIFIED WORKING | `99` routes, dynamic hardware/metrics, clean JS (`node --check` `0`) |
| 20 | Resource management | VERIFIED WORKING | Live RTX 3050 `93/6144 MB`, `keep_alive: 0`, `RAM 6.62 GB free` |
| 21 | Database integrity | WORKING WITH LIMITATIONS | `8` SQLite DBs; severe table bloat + `ResourceWarning` unclosed conns |
| 22 | Security and reliability | VERIFIED WORKING | `0` hardcoded secrets; `.env` keys properly isolated |
