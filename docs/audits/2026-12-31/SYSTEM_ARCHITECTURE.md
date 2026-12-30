# SYSTEM ARCHITECTURE & INTEGRATION MAP
**Date:** `2026-12-31` | **Actual Observed Connections (Not Intended)**

```mermaid
flowchart TD
    UI["Dashboard (index.html, 99 FastAPI routes)"] --> API["src/dashboard/app.py"]
    IW["CoreIdleWorker (60s tick)"] --> TS["TaskScheduler (core_tasks.db)"]
    TS --> SB["SkillBrain"]
    SB --> TR["TrendIntelligenceAgent (trends, urgent_news_queue.json)"]
    SB --> IE["CoreImprovementEngine (self_learn_notes, core_dev_experiments.db)"]
    SB --> LB["LearningBrain (core_learning.db)"]
    SB --> LFR["LongFormResearchAgent (longform_research_dossiers)"]
    SB --> PQ_REC["PublishingQueue.reconcile_processing_jobs()"]

    API --> AG["AutoClipperAgent (agent.py)"]
    AG --> QS["AdaptiveQuerySelector (qsel_v1.0)"]
    LB -. "weights" .-> QS
    IE -. "open_notes" .-> QS
    MB["MemoryBrain (core_memory.db)"] -. "mistake_lesson" .-> QS
    TR -. "urgent_news_queue.json" .-> QS

    AG --> DL["VideoDownloader (yt-dlp)"]
    DL --> WH["Transcriber (faster-whisper CUDA fp16)"]
    WH --> HD["HighlightDetector (Gemini/Groq)"]
    HD --> LVA["LocalVisualAnalyzer (moondream:latest, shared_clip_engine.db)"]
    LVA --> SE["AdaptiveStyleEngine (style_v1.0)"]
    SE --> REN["VideoRenderer (FFmpeg NVENC/libx264)"]
    REN --> VO["VoiceoverEngine (Chatterbox)"]
    VO --> SUB["SubtitleGenerator (.ass, skipped if burned-in)"]
    SUB --> VQA["VideoQAAgent (vqa_v1.0, video_qa_reports)"]
    VQA --> PQ["PublishingQueue (growth_intelligence.db)"]
    PQ --> YT["YouTube Data API v3"]
    YT --> SNAP["analytics_snapshots (19,559 rows)"]
    SNAP --> LB
```

## Cross-Component Integration Matrix

| From | To | Observed Status | Evidence |
|---|---|---|---|
| Trend Intelligence | Query Selector | Working | `urgent_news_queue.json` has `5` corroborated items read by `AdaptiveQuerySelector` |
| MemoryBrain | Agent / Query Selector | Partially working | `core_memories: 76` rows; `store_memory` bug fixed in `ee92702` |
| LearningBrain | Query Selector | Working | Pulls active Stage 2 Ridge weights (`489` experiments) |
| Query Selector | Discovery | Partially working | Active in `agent.py`, but `16/16` live selections bucketed `proven` |
| Discovery | Clip Evaluation | Working | `490` rows in `clip_evaluations` |
| Visual Analysis | Editing | Partially working | Feeds `has_burned_captions` dedup + decision log; not driving crop coords |
| Transcription | Captions | Working | Re-aligned to final voiced audio when captions aren't burned-in |
| TTS | Audio/Caption Pipeline | Working | `Chatterbox (multilingual_v3)` ducking + delayed clip |
| Editing | QA | Implemented, not verified live | `VideoQAAgent` wired pre-upload; `0` live `video_qa_reports` rows |
| QA | Publishing | Implemented, not verified live | `REJECT` blocks upload & logs `qa_rejected` |
| Publishing | Analytics | Partially working | `68 PUBLISHED`; `shares`/`subs`/`avg_pct_viewed` `NULL` in latest snapshots |
| Analytics | LearningBrain | Partially working | Runs daily, but blinded by `NULL` retention/subscriber metrics |
| Long-form Research | Long-form Production | Missing | Dossier agent exists; no multi-minute video assembler |
| Resource Manager | All Heavy Tasks | Working | Live VRAM `93/6144 MB`, `keep_alive: 0`, `heavy_lock_owner` enforced |
| Backend | Dashboard | Working | `99` routes; dynamic hardware, QA, query validation & decision log |

## Isolated / Underused Components
- **`shared_clip_engine.db`:** `sources: 0`, `transcripts: 0`, `transcript_segments: 0`, `candidate_moments: 0`, `workspace_candidate_decisions: 0`. Only `local_visual_scans (7)` and `visual_keyframes (21)` are used.
- **`vyro_pipeline.db`:** Dormant by design (`DORMANT_REGION_UNAVAILABLE`). UI removed in `2b92694`.
- **`logs/daily_uploads.json`:** Stale legacy file (last entry `2026-12-06`).
