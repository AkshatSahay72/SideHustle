# SIDEHUSTLE CORE — SYSTEM ARCHITECTURE

## Current Repository Structure

```text
SideHustle/
├── agent.py                     # YouTube workspace orchestrator (6-step pipeline)
├── cli.py                       # Unified CLI & dashboard launcher
├── docs/                        # SideHustle Core permanent specification, roadmap & policies
├── logs/
│   └── growth_intelligence.db   # SQLite store (evaluations, snapshots, series, weights, pillars, cache)
└── src/
    ├── core/                    # [Phase 1+] SideHustle Core shared intelligence layer
    │   ├── resource_manager.py  # Hardware monitor (RAM/VRAM/CPU/GPU) + Eco/Balanced/Performance modes
    │   └── model_router.py      # Ollama (qwen3:4b) + Gemini + Groq model gateway & JSON validator
    ├── analytics/               # Channel insights, GrowthDatabase, YouTube Analytics feedback
    ├── dashboard/               # FastAPI + flat dark UI (http://127.0.0.1:8000)
    ├── evaluation/              # ViralClassifier + GrowthIntelligenceEvaluator + SeriesGenerator
    ├── highlight/               # HighlightDetector (LLM + empirical calibration)
    ├── ingest/                  # VideoDownloader, HeatmapExtractor, PodcastPeakScanner, AudioLoudnessScanner
    ├── render/                  # VideoRenderer (9:16 crop, cinema_blur, push-in zoom, NVENC/libx264)
    ├── subtitles/               # SubtitleGenerator (.ass Hormozi + Roman Hinglish)
    ├── transcribe/              # Local CUDA faster-whisper (fp16)
    ├── upload/                  # YouTubeAPIScheduler + DailyPublisher + Playwright fallback
    ├── utils/                   # Config, IPv4 DNS fix, Logger, LLM client (Gemini->Groq)
    └── voice/                   # Local Kokoro-82M TTS + SFX/ambient music bed
```

## Architectural Boundary
- `src/core/` is **workspace-agnostic**. It must not import YouTube-specific upload or video-cropping logic.
- `agent.py` and `src/analytics|evaluation|upload/...` represent **Workspace 1 (`youtube_sidehustle`)** and consume `src/core/` services.
- `src/vyro/` represents **Workspace 2 (`vyro_campaigns`)**, reusing `src/core/`, `src/ingest/`, `src/transcribe/`, `src/highlight/`, `src/subtitles/`, and `src/render/` while maintaining strict isolation in `logs/vyro_pipeline.db` and `output/vyro/`.
- `src/core/improvement_engine.py` and `src/core/daily_report.py` power **Workspace 3 (`core_development`)** and **Workspace 4 (`learning_datascience`)**, coordinated by a single sequential heavy-workload mutex in `ResourceManager` and fair anti-starvation scoring in `TaskScheduler`.
- `src/discovery/` (`SharedDiscoveryDB`, `TranscriptRAGIndexer`, `AudioTimelineAnalyzer`, `SharedClipDiscoveryEngine`) provides one shared full-source transcription, RAG, acoustic, and multimodal candidate engine in `logs/shared_clip_engine.db` consumed independently by both `youtube_sidehustle` (`agent.py`) and `vyro_campaigns` (`src/vyro/strategies.py`).
- `src/core/publishing_coordinator.py` (`UnifiedPublishingCoordinator`) coordinates `REGULAR` and `VYRO_CAMPAIGN` uploads onto the same YouTube channel calendar (`PublishingQueue` + `YouTubeAPIScheduler`) with immutable `content_origin` attribution in `GrowthDatabase` while keeping Vyro campaign briefs, permissions, and earnings separate in `logs/vyro_pipeline.db`.
- `src/intelligence/` extends `logs/growth_intelligence.db` with `AdaptiveLearningEngine`, `MultiDimensionalScorer` (15D format-aware), `DynamicIdentityEngine`, `HookContextAnalyzer`, `AudienceLoyaltyEngine`, `LongFormWorkflowEngine`, and `MultiChannelTelemetryService` / `SharedIntelligenceService` (3-layer privacy-safe learning with auto-rollback).
- `src/media_foundation/` provides the reusable media understanding (`media_understanding_cache`), context-aware editing (`AutonomousEditingEngine`), adaptive voice QA (`AdaptiveVoiceIntelligence`), capability catalog (`CapabilitiesRegistry`), and resumable planning (`AdaptiveProductionPlanner`) layers.
- `LocalVisualAnalyzer` (`src/media_foundation/local_visual_analyzer.py`) and `AudiovisualFusionEngine` run strictly locally (zero cloud vision APIs) and feed `WeeklyLongFormScheduler` (`src/intelligence/weekly_longform.py`) on the shared YouTube calendar.
- `TrendIntelligenceAgent` (`src/intelligence/trend_agent.py`) and `ExplorationEngine` (`src/intelligence/exploration_engine.py`) drive modular public trend discovery and adaptive `60/40` proven-vs-experimental content allocation inside `logs/growth_intelligence.db`.
