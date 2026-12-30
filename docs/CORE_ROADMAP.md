# SIDEHUSTLE CORE — PERMANENT DEVELOPMENT ROADMAP

Status Legend: `[DONE]` | `[IN_PROGRESS]` | `[PENDING]` | `[BLOCKED]`

---

## Phase 0: Repository Inspection & Planning `[DONE]`
- [x] Inspect full existing repository (`agent.py`, `src/`, `cli.py`, SQLite `logs/growth_intelligence.db`).
- [x] Preserve existing YouTube automation pipeline & Growth Intelligence v2.
- [x] Check Ollama installation and local model availability (`ollama` not yet installed; documented in `CORE_PROGRESS.md`).
- [x] Establish permanent documentation suite in `docs/`.

## Phase 1: Local Runtime Foundation `[DONE]`
- [x] Implement `src/core/resource_manager.py` (Windows RAM via `ctypes`, NVIDIA VRAM/GPU via `nvidia-smi`, Eco/Balanced/Performance modes, fail-closed checks).
- [x] Implement `src/core/model_router.py` (Ollama `qwen3:4b` gateway with `keep_alive: 0`, `num_ctx: 4096`, structured JSON validation, automatic Gemini/Groq routing & fallback).
- [x] Expose SideHustle Core mode/resource status & mode switching in dashboard (`/api/core/status`, `/api/core/mode`).
- [x] User approval & project-local installation of Ollama (`tools/ollama/`) + `qwen3:4b` + `nomic-embed-text` (`models/ollama/`).
- [x] Live `ollama ps` VRAM measurement & `qwen3:4b` structured-output benchmark on RTX 3050 6 GB (`keep_alive=0` verified).
- [x] Verify existing YouTube pipeline compatibility (scoring decisions unchanged).

## Phase 2: Persistent Memory `[DONE]`
- [x] Structured memory tables in SQLite (`core_memories`, `core_decisions`, `core_task_history` in `logs/core_memory.db`) with `workspace_id` isolation.
- [x] Semantic memory index using `nomic-embed-text` (`keep_alive=0`, never co-resident with `qwen3:4b`, lexical fallback in Eco mode).
- [x] Project separation (`workspace_id` scoping + SHA-256 deduplication).
- [x] Decision history & task history (`record_decision`, `record_task`).
- [x] Memory retrieval & maintenance (`retrieve_memories`, `maintain` pruning + `/api/core/memory`).

## Phase 3: YouTube Intelligence & Learning `[DONE]`
- [x] Growth Score v2 (`20/20/15/15/15/10/5`) + 4 mandatory independent gates.
- [x] Audience Intelligence, Hook Intelligence, Hybrid Content Assistant, Series Intelligence, and append-only Analytics Snapshots (`logs/growth_intelligence.db`).
- [x] Trend lifecycle analysis (`compute_trend_lifecycle`: `emerging` / `peaking` / `plateau` / `decaying`) & empirical weight calibration hook.

## Phase 4: Skills & Autonomy `[DONE]`
- [x] Typed Skill Registry (`src/core/skill_brain.py`: schemas, `autonomous` vs `requires_approval` permission gate, timeout, resource checks, recovery hints).
- [x] Persistent SQLite Task Scheduler (`src/core/scheduler.py`: priorities, dependencies, crash recovery, retry limits, duplicate prevention, daily summaries).
- [x] Executive Brain multi-step goal planner (`src/core/executive_brain.py`: `/api/core/goal`).
- [x] Dashboard API (`/api/core/skills`, `/api/core/tasks`, `/api/core/tasks/run-next`, `/api/core/goal`).

## Phase 5: Multimodal Intelligence `[DONE]`
- [x] Specialist routing for document, image (PIL + Gemini Vision), and audio/video (`ffprobe`) understanding (`src/core/multimodal_brain.py`).

## Phase 6: Advanced Model Adaptation `[DONE]`
- [x] Stage 2 traditional ML predictor & baseline comparator (`src/core/learning_brain.py`: NumPy Ridge regressor gated at `min_samples=15`, MAE baseline comparison, experiment log).
- [x] Fixed evaluation dataset extraction from `logs/growth_intelligence.db` (`36` linked videos, `baseline_mae=74.912` vs `candidate_mae=4.099` promoted).
- [x] Model versioning & rollback (`LearningBrain.get_active_model()`, `LearningBrain.rollback_experiment()`).
- [x] Stage 3 LoRA/QLoRA fine-tuning intentionally excluded for the RTX 3050 6 GB hardware budget (keep base `qwen3:4b` + Stage 2 Ridge predictor).

## Phase 7: Multiple Workspaces `[DONE]`
- [x] Workspace Manager (`src/core/workspace_manager.py`: SQLite registry, per-workspace skill permissions, `/api/core/workspaces`, pre-registered `youtube_sidehustle` active).

> **Note:** Future `SideQuest` workspace (former Phase 8) removed from active roadmap per user directive (`2026-12-13`).


---

## Video Quality Improvements (Active Milestone)

**Scope Constraint:** Implement ONLY the two video quality improvements below. Do **NOT** implement or plan any "With AI" opening text/label feature or unrelated presentation changes.

### VQ-1: Natural, Expressive AI Narration (`Tested`)
- **Current Implementation:** `src/voice/voiceover.py` (`VoiceoverEngine`) using local Kokoro-82M ONNX (`models/kokoro/kokoro-v1.0.onnx` + `voices-v1.0.bin`) with `am_puck`/`am_fenrir`/`am_michael`/`am_onyx` blends and FFmpeg EQ/ducking (`overlay_voiceover_with_ducking`).
- **Identified Problems:** Default `hype_streamer` leans heavily on `am_puck` (thin/bright), `kokoro.create()` is called without `sentence_pause`, `clause_pause`, or `continuous=True`, sentence-level emotional/style analysis is missing, endings can clip without trailing pad, and configurable narration presets (`Natural`, `Energetic`, `Dramatic`, `Custom`) are absent.
- **Planned Solution:**
  - Upgrade `VOICE_PRESETS` and add narration style presets (`Natural`, `Energetic`, `Dramatic`, `Custom`) with deeper, warmer voice blends (`am_onyx`, `bm_george`, `am_adam`, `am_michael`, `am_fenrir`).
  - Add sentence-level delivery style analyzer (`excited`, `curious`, `dramatic`, `conversational`, `serious`, `calm`, `emphatic`) controlling per-sentence speed, `sentence_pause`, `clause_pause`, and `continuous=True`.
  - Add trailing silence/fade pad to prevent clipped endings and tune chest-warmth EQ + natural dynamics in `overlay_voiceover_with_ducking`.
- **Files Modified:** `src/voice/voiceover.py`, `src/utils/config.py` (if needed), `agent.py`.
- **Dependencies:** Existing local Kokoro-82M ONNX (`kokoro_onnx`) and FFmpeg; zero new paid APIs.

### VQ-2: Accurate Automatic Caption Synchronization (`Tested`)
- **Current Implementation:** `agent.py` Step 4 calls `SubtitleGenerator.generate_ass()` using `transcript_data["words"]` from the raw 2-minute audio window *before* Step 5 slices/trims the video (`force_keyframes_at_cuts=False` keyframe seek offset) and *before* `VoiceoverEngine.overlay_voiceover_with_ducking()` mixes in the intro narration.
- **Identified Problems:** `.ass` timestamps reflect the pre-cut raw window rather than the final rendered/voiced audio, causing captions to drift early/late and miss spoken narration words.
- **Planned Solution:**
  - Render vertical `9:16` video clean first (`ass_subtitle_path=None` supported in `VideoRenderer.render_vertical_short`), mix the final narration audio (`overlay_voiceover_with_ducking`), extract 16kHz mono PCM from the **FINAL** rendered audio, invalidate old raw timestamps, and run existing local `Transcriber` (`faster-whisper` CUDA `float16`, `word_timestamps=True`) to align words directly to the final audio.
  - Regenerate `.ass` with readable line breaks and mobile-safe positioning and burn `.ass` onto the final video.
- **Files Modified:** `src/render/cropper.py`, `src/captions/subtitles.py` (if needed), `agent.py`.
- **Dependencies:** Existing local `faster-whisper` (`Transcriber`) and FFmpeg; sequential execution to respect RTX 3050 6GB VRAM limit.


---

## Adaptive Male Voiceover (Chatterbox TTS)

**Status:** `In Progress` (Milestone 1: Repository & Dependency Inspection)  
**Target Identity:** Consistently male, mature Indian male creator/podcast-host personality (English + Hindi + code-switched Hinglish), never silently falling back to female or unverified voices.  
**Production Rule:** Do **NOT** replace existing Kokoro-82M production TTS until Milestone 9 audition samples are generated, evaluated, and explicitly approved by the user.

### Milestones
1. **Repository and dependency inspection** (`Tested`): Verified `resemble-ai/chatterbox` (MIT license, public research asset, 0.5B Multilingual V3) and strict dependency pins (`torch==2.6.0`, `transformers==5.2.0`, `diffusers==0.29.0`, `numpy<2`).
2. **Hardware compatibility test** (`Tested`): Benchmarked `ChatterboxMultilingualTTS` on RTX 3050 6 GB (`LOAD_SEC=16.73s`, `GEN_SEC=11.13s`, `ALLOC_MB=3074.8`, `PEAK_MB=3195.6` — fits under 4.5 GB VRAM limit; isolated subprocess unloads 100% of VRAM on exit).
3. **Chatterbox installation** (`Tested`): Installed `chatterbox-tts==0.1.7` + `torch==2.6.0+cu124` in isolated Python 3.11.9 `.venv_chatterbox`, with model cache in `models/chatterbox_cache/` and `perth.DummyWatermarker` Windows fallback.
4. **Male reference voice setup** (`Tested`): Extracted clean 12.0s 24kHz mono speech reference `assets/voice_references/male_english_reference.wav` from user-supplied `scratch/Akshat Sahay VideoCV.mp4`; `male_hindi_reference.wav` pending optional Hindi recording (fail-closed `MissingMaleReferenceError` guard active).
5. **English/Hindi generation tests** (`Tested`): Generated 6 cloned voice samples in `output/chatterbox_auditions/` (EN Tech/Confident, EN Creator/Energetic, EN Business/Serious, EN Emotional Story, Hinglish, and Hindi) at `peak_vram_mb=3702.8`.
6. **Adaptive narration implementation** (`Tested`): Implemented `ChatterboxAdaptiveNarrator` (`detect_script_language`, `analyze_narration_profile` for tech/business/gaming/suspense/educational/emotional/creator, unit-tested).
7. **Caption alignment integration** (`Tested`): `agent.py` already aligns captions to the **final** voiced/mixed audio via `faster-whisper` after `VoiceoverEngine` completes and Chatterbox unloads.
8. **Production pipeline integration** (`Implemented`): Wired `VoiceoverEngine.generate_hook_voiceover(..., tts_engine=...)` + `TTS_ENGINE` config (`kokoro` remains default until Milestone 9 approval).
9. **Quality testing and user approval** (`Tested — Approved`): User auditioned and approved `10_exact_voice_normal_accent_en.wav` (dedicated English `ChatterboxTTS`, `cfg_weight=0.55`, `exaggeration=0.44`, `repetition_penalty=1.2`); locked into `assets/voice_references/` and set `TTS_ENGINE=chatterbox` as production default with `delay_clip_until_narration_ends=True`.


---

## Emotional Connection and Subscriber Growth Engine (`Tested`)

- [x] **New Content Pillars (35/25/20/20):** Configured in `src/evaluation/emotional_growth.py` & `src/analytics/growth_db.py` (`Relatable real-life situations and emotions` 35%, `Movie storytelling, character analysis and meaningful scenes` 25%, `Creator and podcast moments` 20%, `Gaming, internet culture, technology and experimental content` 20%).
- [x] **Resonance & 6-Part Storytelling (`EmotionalGrowthEngine`):** Evaluates emotional theme, target audience, and why a topic resonates; builds 6-part original narrative outlines without generic clichés or fabricated claims.
- [x] **Movie Copyright & Editorial Gate:** Blocks simple scene compilations, rejects cropping/subtitles/filters/AI-narration-only transformation, and holds uncertain/movie footage for human approval (`auto_publish_allowed=False`) in `agent.py`.
- [x] **Emotional Growth Scoring & Per-1K Analytics Loop:** Scores all 10 dimensions with mandatory gate enforcement + tracks `likes_per_1k`, `comments_per_1k`, `shares_per_1k`, and `subs_per_1k` with `min_samples_for_adaptation=5` guard.


---

## Balanced Content Intelligence & Persistent Learning Roadmap (`Tested`)

1. [x] **Inspect existing discovery, scoring & analytics** (`Tested`): Mapped `emotional_growth.py`, `growth_intelligence.py`, `growth_db.py`, and `channel_insights.py`.
2. [x] **Independent topic & format registries** (`Tested`): Implemented 10 decoupled presentation formats in `src/evaluation/content_intelligence.py` (`FORMAT_REGISTRY`).
3. [x] **Content-diversity controls** (`Tested`): Implemented `select_diverse_topic_and_format()` preventing back-to-back repetition and balancing proven formats with exploration.
4. [x] **Occasional thinking monologue support** (`Tested`): Implemented `build_thinking_monologue()` (low-distraction visuals, natural male narration, natural endings without forced CTAs, capped `max_recent_share=0.15`).
5. [x] **Extended 11-dimension audience-connection scoring** (`Tested`): Implemented `score_audience_connection()` (videos need not score high on every dimension; rights/policy gates mandatory).
6. [x] **Structured persistent learning records** (`Tested`): Implemented `published_experiments` & `learning_discoveries` tables in `src/analytics/learning_repo.py` preserving both successful and failed hypotheses.
7. [x] **Historical YouTube performance integration** (`Tested`): Joined `published_experiments` with `analytics_snapshots` and normalized per-1K metrics (`likes_per_1k`, `subs_per_1k`, etc.).
8. [x] **Experiment tracking & learning reports** (`Tested`): Implemented `generate_learning_report()` + `/api/learning/report` endpoint + privacy-safe `analyze_comment_themes()`.
9. [x] **Exportable datasets** (`Tested`): Implemented `export_learning_dataset()` (CSV + optional Parquet in `logs/exports/`) + `/api/learning/export` endpoint.
10. [x] **Future data science & human-control readiness** (`Documented`): Schema documented for Pandas/NumPy/ML workflows; human approval remains mandatory for strategy/editorial changes.


---

## Priority Upgrade: Reliable Full Autonomy & End-to-End YouTube Publishing (`Tested`)

- [x] **Persistent Publishing State Machine (`src/upload/publishing_queue.py`):** `GENERATED → QUALITY_CHECKED → READY_TO_UPLOAD → UPLOADING → UPLOADED → YOUTUBE_PROCESSING → PUBLISHED` (+ `RETRY_WAIT`, `FAILED`, `NEEDS_APPROVAL`), exponential backoff, `videos().list` status verification, and post-verification cleanup.
- [x] **Resource-Aware Priority Scheduler (`src/core/resource_manager.py`):** `light` / `medium` / `heavy` execution tiers with CPU, RAM, VRAM, disk, network, thermal, and hysteresis guards (runs cleanly while user watches videos/TV series when spare resources exist).
- [x] **Daily Mission Controller & Operational Insight Report (`src/core/mission_controller.py`, `/api/core/mission`):** Inspects time, verified `PUBLISHED` count, pending/retry upload queue, diversity, and resources; prioritizes finishing pending uploads before generating new clips.


---

## YouTube Channel Growth, Audience Intelligence & Continuous Optimization (`Tested`)

1. [x] **Analytics data reliability & video-level analyzer (`ChannelGrowthAnalyzer.analyze_video_performance`):** Preserves missing metrics as `None` (never invented as `0`), computes normalized per-1K metrics, and classifies `strong_performers`, `weak_performers`, `high_views_low_subs`, `low_views_high_engagement`, `high_share_discussion`, `returning_viewer_drivers`, `early_dropoff`, and `high_retention`.
2. [x] **10-Category Hook Library & Controlled Experiments (`HOOK_LIBRARY`, `content_experiments`):** Tracks hypothesis, variable, control vs test, sample size, confidence, confounding factors, and retest flag; preserves failed experiments.
3. [x] **10-Point Pre-Production & Growth Scorecard (`evaluate_pre_production`, `compute_growth_scorecard`):** Transparent metrics + mandatory compliance/copyright gates.
4. [x] **YPP Monetization Eligibility Tracker (`compute_ypp_progress`, `GET /api/growth/analyzer`):** Tracks official 500-sub / 1,000-sub YPP thresholds and explicitly distinguishes threshold eligibility from actual YPP approval.

---

## Autonomous Vyro Pipeline (`Tested` — Isolated Workspace `vyro_campaigns`)

- [x] **Phase 1 — Official Integration & Feasibility Investigation (`src/vyro/feasibility.py`, `docs/VYRO_FEASIBILITY.md`):** Documented Vyro creator terms, India platform compatibility (TikTok excluded; YouTube Shorts, Instagram Reels Business, X supported), Whop $10/7-day payouts, 5,000-view per-post threshold, and A/B/C Capability Matrix.
- [x] **Phase 2 — Campaign Discovery & Snapshots (`src/vyro/discovery.py`):** Authorized feed URL (`VYRO_FEED_URL`) + assisted JSON/brief import (`logs/vyro_campaign_inbox.json`), deadline/budget/closure monitoring, and historical snapshot diffing.
- [x] **Phase 3 — Opportunity Intelligence (`src/vyro/intelligence.py`):** Realistic ROI/hour ranking across 13 factors; detects unusual perpetual/irrevocable licenses and gates participation on explicit user authorization.
- [x] **Phase 4 — Clip Production Integration (`src/vyro/producer.py`):** Reuses SideHustle ingest/transcribe/highlight/subtitle/render modules under campaign brief rules with zero personal channel branding and source-file preservation under `output/vyro/<campaign_id>/`.
- [x] **Phase 5 — Campaign Compliance Engine (`src/vyro/compliance.py`):** 10-point compliance report (source permissions, FTC disclosures, branding isolation, restricted claims, duration, 5/24h cap, isolated account identity); pauses unclear/high-risk clips in `PAUSED_APPROVAL`.
- [x] **Phase 6 — Publishing & Submission Manager (`src/vyro/publisher.py`):** Isolated Vyro account selection, `collab` pre-posting review gate, live URL verification, and assisted/verified Vyro submission tracking.
- [x] **Phase 7 — Performance & Earnings Tracking (`src/vyro/db.py`):** Independent per-campaign tracking distinguishing estimates, pending earnings, approved earnings, available balance, and user-authorized Whop payouts.
- [x] **Phase 8 — Autonomous Scheduling & Recovery (`src/vyro/pipeline.py`, `src/core/mission_controller.py`):** 17-state persistent queue, exponential-backoff retries, duplicate `file_hash` prevention, and personal channel daily-goal protection.
- [x] **Phase 9 — Dashboard & Shared Learning (`src/vyro/learning.py`, `/api/vyro/*`, `#vyro-section`):** Dedicated Vyro dashboard section and isolated learning analytics.

---

## Sequential Multi-Project Autonomy & Overnight Operations (`Tested`)

- [x] **Phase 1–2 — Sequential Heavy Lock & 11-State Scheduler (`src/core/scheduler.py`, `src/core/resource_manager.py`, `src/core/idle_worker.py`):** Process-wide `acquire_heavy_lock`/`release_heavy_lock` mutex ensures only one heavy GPU/rendering job runs at a time; workspace anti-starvation fairness scoring; `ScheduleProfile` (`college_schedule` vs `extended_24_7`) + overnight window (`23:00–07:00`).
- [x] **Phase 3–4 — YouTube & Vyro Coexistence (`src/dashboard/app.py`):** `trigger_autopilot_job` checks `get_heavy_lock_owner()` so YouTube, Vyro, and Core Dev never contend for RTX 3050 VRAM.
- [x] **Phase 5–6 — Core Development & Learning Workspaces (`src/core/workspace_manager.py`, `src/core/improvement_engine.py`):** Registered `core_development` and `learning_datascience` workspaces; added test-gated `CoreImprovementEngine` (observe → isolated `unittest` → `verified_ready` or `rejected_rollback`).
- [x] **Phase 7–8 — Overnight Runner, Daily Report & Extensibility (`src/core/daily_report.py`, `/api/core/profile`, `/api/core/report`, `/api/core/overnight`):** 10-section `logs/daily_report_YYYY-MM-DD.json` + verified 5th-workspace extensibility (`tests/test_sequential_autonomy.py`).

---

## Master Pipeline Extension — Shared Intelligent Clip Discovery Engine & Autonomous Vyro Integration (`Tested`)

- [x] **Phase 1 — Audit & Reuse Existing Pipeline (`DONE`):** Audited `Transcriber`, `AudioLoudnessScanner`, `HighlightDetector`, `MemoryBrain` (`nomic-embed-text`), `MultimodalBrain`, `TaskScheduler`, `ResourceManager`, `VyroPipelineOrchestrator`, and `AutoClipperAgent`.
- [x] **Phase 2 — Full-Source Transcription & Timestamp Storage (`Tested`):** Added `SharedDiscoveryDB` (`logs/shared_clip_engine.db`) with `sources`, `transcripts`, `transcript_segments`, and `Transcriber.transcribe_full_source_resumable()` (chunked, timestamp-offset, cached).
- [x] **Phase 3 — Transcript RAG & Semantic Moment Retrieval (`Tested`):** Added `TranscriptRAGIndexer` (`src/discovery/rag_indexer.py`) with overlapping sentence-aware chunks, surrounding context, `nomic-embed-text` (`keep_alive=0`) + lexical fallback, and completeness scoring.
- [x] **Phase 4 — Audio Feature Extraction & Voice-Energy Timeline (`Tested`):** Added `AudioTimelineAnalyzer` (`src/discovery/audio_timeline.py`) measuring RMS, short-term energy, dynamic range, pitch-variation proxy, speech rate, pause duration, voice activity, and acoustic event tags.
- [x] **Phase 5 — Multimodal Candidate Ranking & Scoring (`Tested`):** Added `SharedClipDiscoveryEngine` (`src/discovery/candidate_engine.py`) with selective `MultimodalBrain` frame inspection, 13-dimension scoring, and IoU deduplication.
- [x] **Phase 6 — Connect Shared Clip Engine to Regular YouTube Pipeline (`Tested`):** Added `AutoClipperAgent.discover_shared_candidates_for_source()` in `agent.py` reusing cached transcripts/candidates while keeping YouTube decisions isolated.
- [x] **Phase 7 — Vyro Account Monitoring & Permitted Discovery (`Tested`):** Added `logs/vyro_monitor_state.json` tracking `last_successful_check`, `availability_state` (`no_campaigns_available`, `india_ineligible`, `auth_failure`, `technical_failure`, `campaigns_available`), and `reason_no_work`.
- [x] **Phase 8 — Campaign-Specific Production Strategies (`Tested`):** Added `VyroCampaignStrategyRouter` (`src/vyro/strategies.py`) supporting Strategy A (long-form shared discovery), Strategy B (preselected clips respecting `editing_allowed`), Strategy C (original UGC script), and Strategy D (Collab pre-publication review gate).
- [x] **Phase 9 — Submission Tracking, Performance Learning & Earnings (`Tested`):** Mandatory `permission_basis` source rights check + isolated `workspace_candidate_decisions` + separate YouTube/Vyro learning & earnings tables.
- [x] **Phase 10 — Recovery, Overnight Scheduling & Long-Term Operation (`Tested`):** Stage-level resumable checkpoints, `/api/discovery/status` + `/api/vyro/status` UI telemetry, and `tests/test_shared_discovery_engine.py`.

---

## Shared YouTube Channel + Vyro Integration Boundary (`Tested`)

- [x] **Immutable Content Origin Attribution (`src/analytics/growth_db.py`, `src/upload/publishing_queue.py`):** Tagged `uploaded_clips`, `analytics_snapshots`, `clip_evaluations`, and `publishing_jobs` with `content_origin` (`REGULAR` | `VYRO_CAMPAIGN` | `OTHER`) + `campaign_id`, plus `get_origin_performance_comparison()` (keeping campaign earnings strictly separate in `logs/vyro_pipeline.db`).
- [x] **Unified Publishing Decision Engine (`src/core/publishing_coordinator.py`, `GET /api/publishing/coordinator`):** Coordinates `REGULAR` and `VYRO_CAMPAIGN` uploads on the same channel calendar (daily/weekly caps, Vyro share cap, `90m` upload spacing, regular-video displacement protection, and automatic Vyro throttling if channel retention/subs drop while surfacing deadline conflicts).
- [x] **Shared YouTube Channel Publishing (`src/vyro/publisher.py`, `src/vyro/compliance.py`):** Routes Vyro YouTube Shorts through the shared `PublishingQueue` & `YouTubeAPIScheduler` (`delete_after_verify=False` to preserve Vyro source files), verified by `tests/test_shared_channel_boundary.py`.

---

## Master Upgrade — Adaptive Content Intelligence, Long-Form & Multi-Channel Learning (`Tested`)

- [x] **Phase 0 — Backup & Vyro Operational Archive (`DORMANT_REGION_UNAVAILABLE`):** Backed up all DBs (`logs/backups/backup_20261230_101727`), audited live `growth_intelligence.db` (18,679 snapshots, 472 evals, 113 linked videos, 0 populated learning records), and archived Vyro (`set_dormant()` / `reactivate()`) without deleting code/records/UI.
- [x] **Phase 1 — Adaptive Learning Engine (`src/intelligence/learning_engine.py`):** Added `prediction_records`, `prediction_evaluations`, `model_versions`, and `learning_audit_log`; backfilled 113 linked videos (legacy MAE `61.62` pts, calibration `38.38`, `113/113` overestimated) and generated 5 evidence-backed `learning_discoveries`.
- [x] **Phase 2 — 15-Dimension Format-Aware Scoring (`src/intelligence/scoring_engine.py`):** Separate `shorts` vs `long_form` profiles with anti-concealment weakness flags.
- [x] **Phase 3 — Dynamic Content Identity Discovery (`src/intelligence/identity_engine.py`):** Discovered 10 recurring identities (`8` unclustered) with full lifecycle (`emerging`/`established`/`declining`/`experimental`/`merged`/`split`/`retired`).
- [x] **Phase 4 — Hook, Context & First-Second Intelligence (`src/intelligence/hook_intelligence.py`):** Populated 13 hook patterns with real metrics and opening dead-air/generic-intro/payoff checks.
- [x] **Phase 5 — Returning-Viewer & Audience-Loyalty (`src/intelligence/loyalty_engine.py`):** Honest missing-safe loyalty analysis (`None` preserved when returning-viewer scope absent) and continuity opportunities.
- [x] **Phase 6 — Long-Form Workflow & Shorts-to-Long-Form Bridge (`src/intelligence/longform_engine.py`):** Evaluated top Shorts into 5 `longform_opportunities` with outlines and separate long-form metrics.
- [x] **Phase 7–9 — Multi-Channel Telemetry & Shared Learning (`src/intelligence/telemetry_service.py`):** Defaults `DETAILED`, `INDEFINITE` local retention, `keep_local_metrics=True`, `auto_apply_validated_improvements=True`, strict allowlist blocking credentials/raw comments/scripts/owners, consent withdrawal, 3-layer validation, and auto-rollback on regression.
- [x] **Phase 10–11 — Dashboard, API & Tests (`/api/intelligence/*`, `#intelligence-section`, `tests/test_master_intelligence.py`):** Verified end-to-end.
- [ ] **Phase 12 — External Research & Data-Source Integration (`DEFERRED`):** Intentionally deferred until internal/multi-channel learning matures.

---

## Autonomous Media Production Foundation (`Tested`)

- [x] **Capabilities Registry (`src/media_foundation/capabilities_registry.py`):** Structured registry describing 11 validated intelligence/production capabilities (inputs, outputs, dependencies, resource tiers, reliability, limitations, version).
- [x] **Unified Media Understanding Layer (`src/media_foundation/media_understanding.py`):** Cached video shot/scene detection, audio energy/silence timeline, and semantic narrative structure (`beginning`/`development`/`payoff`) in `logs/shared_clip_engine.db` (`media_understanding_cache`).
- [x] **Autonomous Editing Intelligence (`src/media_foundation/editing_intelligence.py`):** Context-aware EDL builder distinguishing opening dead air from meaningful pauses + 9-point edit quality evaluation with bounded revision passes (source media preserved).
- [x] **Adaptive Voice Intelligence (`src/media_foundation/voice_intelligence.py`):** Content/language/audience profile selection (`en`/`hi`/`hinglish`) + WAV clipping/silence QA while preserving current production TTS default.
- [x] **Adaptive Production Planner (`src/media_foundation/production_planner.py`):** Resumable, dependency-ordered sequential execution plans (`/api/foundation/status`, `/api/foundation/plan`), verified by `tests/test_media_foundation.py`.

---

## Local-First Visual Analysis, Audiovisual Fusion & Weekly Long-Form (`Tested`)

- [x] **4-Stage Local Visual Analyzer (`src/media_foundation/local_visual_analyzer.py`):** Strictly zero cloud vision APIs. Stage 1 full-video scan (`ffprobe`/`ffmpeg` scenes & black frames), Stage 2 adaptive keyframes + 64-bit dHash duplicate filtering (`PIL`/`NumPy`), Stage 3 local Ollama VLM detection (cleanly defers if no local VLM installed), Stage 4 `(before/during/after)` sequence inspection, cached in `local_visual_scans` / `visual_keyframes`.
- [x] **Audiovisual Fusion Engine (`src/media_foundation/audiovisual_fusion.py`):** Synchronizes audio/transcript & visual observations into `audiovisual_boosted`, `audio_only`, `visual_only`, or `weak_payoff_risk` with audio-vs-audiovisual benchmarking.
- [x] **Weekly Long-Form Scheduler (`src/intelligence/weekly_longform.py`):** 1 long-form video/week experiment tracker (`longform_weekly_plan`) with 13-step progression and clean rescheduling when no qualified topic exists.
- [x] **APIs & Tests:** Added `/api/visual/status`, `/api/visual/analyze`, `/api/longform/weekly`, `/api/longform/weekly/plan`; verified by FFmpeg benchmark test suite (`tests/test_local_visual_and_weekly.py`).

---

## Trend Intelligence + Experimental Content Engine (`Tested`)

- [x] **Trend Intelligence Agent (`src/intelligence/trend_agent.py`):** Modular public RSS/feed adapters (zero scraping bypass, zero cloud AI), cross-source deduplication, multi-observation lifecycle (`emerging`/`accelerating`/`established`/`peaking`/`declining`/`evergreen`), 13D opportunity scoring separate from raw observations, and daily/weekly reports (`trends`, `trend_observations`).
- [x] **Content Exploration & Experimentation Engine (`src/intelligence/exploration_engine.py`):** Adaptive `60%` proven / `40%` experimental allocation (bounded `50/50`–`75/25`), structured hypotheses inside `content_experiments`, honest `inconclusive`/`validated`/`unsuccessful` lifecycle (preserving failed experiments), and diversity/anti-repetition check.
- [x] **APIs & Tests:** Added `/api/trends/dashboard`, `/api/trends/refresh`, `/api/exploration/status`, `/api/exploration/propose`; verified by `tests/test_trend_and_exploration.py`.


## Adaptive Production, Editing & Automated QA Upgrade (2026-12-31)
- **Completed:**
  - `src/media_foundation/video_qa.py` (`vqa_v1.0`): Mandatory post-render Technical, Visual (`blackdetect`), Audio (`volumedetect` clipping/silence, A/V drift), Caption (ASS validity/length/OOB), and Content QA returning `PASS`/`REPAIR`/`REJECT`, persisted in `logs/growth_intelligence.db` (`video_qa_reports`).
  - `src/media_foundation/style_engine.py` (`style_v1.0`): Versioned editing style profiles (`creator_energetic`, `podcast_clean`, `story_cinema`, `news_explainer`) driving framing, narration preset, ducking, and strict B-roll asset-rights gating.
  - Wired into `agent.py` (pre-upload QA gate blocking `REJECT` renders) and exposed via `GET /api/production/qa`.
  - Local VLM visual capture (`moondream:latest`) + burned-in caption deduplication active in `agent.py`.
  - `AdaptiveQuerySelector` (`qsel_v1.0`) with append-only `query_attribution`, leak-free shadow testing, and live dashboard validation panel.
- **Deferred (future milestones):**
  - Automatic face-tracked dynamic reframing (`cv2`/YOLO not installed; uses deterministic `center` / `cinema_blur`).
  - Automated multi-variant A/B creative rendering (intentionally disabled to avoid duplicate-content risk until ≥15 attributed uploads complete 7d windows).
  - Dedicated licensed music/SFX asset library curation & automated segment-level partial re-render repair.


## Autonomous Adaptive Long-Form Intelligence Upgrade (2026-12-31)
- **Completed:**
  - `src/intelligence/longform_research.py` (`lfr_v1.0`): Multi-source research dossier builder reusing `trends`, `urgent_news_queue.json`, and free public Wikipedia summary API; persists traceable claims, verification status, confidence, contradictory-evidence slots, 3 distinct narrative angles, adaptive duration (`4–16 min`), rights-aware visual plan, and truthful packaging titles in `logs/growth_intelligence.db` (`longform_research_dossiers`).
  - Registered autonomous `research_longform_topic` skill in `SkillBrain` and scheduled weekly in `CoreIdleWorker` (light tier, `ECO`-safe).
  - Exposed `GET /api/longform/dossiers` and `POST /api/longform/research`.
- **Deferred (future milestones):**
  - Full automated multi-minute long-form video assembly, TTS chunk stitching, and YouTube long-form upload scheduling.
  - Retention-curve section-level drop-off attribution (requires published long-form videos with real YouTube retention data).
