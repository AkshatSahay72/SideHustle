# SIDEHUSTLE CORE — MASTER DIRECTIVE & PERMANENT SPECIFICATION

> **Standing Development Specification:** Treat this document as the permanent source of truth for **SideHustle Core**. Future sessions should read this file alongside [CORE_ROADMAP.md](./CORE_ROADMAP.md) and [CORE_PROGRESS.md](./CORE_PROGRESS.md) before starting work.

---

## 1. Environment & Non-Negotiable Hardware Philosophy

- **Device:** Lenovo LOQ Laptop
- **CPU:** Intel i5
- **System RAM:** 24 GB (23.7 GB usable)
- **GPU:** NVIDIA GeForce RTX 3050 Laptop GPU (6 GB VRAM)
- **OS:** Windows 11
- **Local AI Runtime:** Ollama (target runtime; check installation status in `CORE_PROGRESS.md`)
- **Cloud AI Providers:** Google Gemini API (`GEMINI_API_KEY`) + Groq failsafe (`GROQ_API`)
- **Operating Preference:** Hybrid (lightweight monitoring always available; heavy jobs run when idle and pause/throttle when user is active or resources are constrained)

### Hardware Philosophy
- **Never** degrade laptop responsiveness with oversized models or excessive background processes.
- Optimize for **reliability, efficiency, low resource consumption, useful autonomy, good reasoning, and long-term maintainability**.
- Do not require new hardware or paid APIs unless strongly justified and explicitly approved.

---

## 2. The Vision

SideHustle Core is evolving into an independent, reusable personal intelligence engine capable of:
- Understanding goals and preferences and remembering important outcomes from prior tasks.
- Researching online, planning/executing multi-step workflows, and using connected tools/skills.
- Working with files, code, documents, images, audio, and video.
- Learning from outcomes, detecting failures, recovering safely, and managing a persistent task queue.
- Operating with minimal supervision within **observable, reversible, permission-based** boundaries.

---

## 3. First Priority: Preserve the Existing YouTube Automation Workspace

The existing **SideHustle** YouTube automation pipeline (`agent.py`, `src/`, `logs/growth_intelligence.db`) is SideHustle Core's **first workspace** and must be preserved:
- Trend/stream discovery, YouTube crowd heatmap & audio/podcast peak scanning.
- Local CUDA `faster-whisper` transcription, WPM/latency/dead-air evaluation (`ViralClassifier`).
- Highlight detection, Growth Score v2 (`20/20/15/15/15/10/5`), Audience Intelligence, Hybrid Content Assistant, Series Intelligence, and SQLite analytics snapshots.
- Local `.ass` Hormozi subtitles, FFmpeg `9:16` / `cinema_blur` rendering, local Kokoro-82M voiceover + SFX/music bed, and YouTube Data API v3 upload & scheduling.
- **Mandatory independent publishing gates:** Rights verification, duplicate checks, usage permissions, and policy compliance must never be overridden by a high viral score.

---

## 4. Independent Core Architecture

SideHustle Core is built as a reusable intelligence layer under `src/core/` so future workspaces can share it without duplicating code:

1. **Executive Brain:** Goal parsing, step decomposition, tool/model routing, execution monitoring, failure recovery, reporting.
2. **Memory Brain:** Structured SQLite memory + semantic vector retrieval (`nomic-embed-text`), separated per workspace/project.
3. **Skill Brain:** Typed skill registry (name, description, input/output schemas, dependencies, permission level, timeout, limits, recovery). LLMs never execute arbitrary shell commands without application-level validation.
4. **Learning Brain:** Prediction vs. actual outcome tracking, error pattern detection, isolated A/B experiments, evidence-based promotion with rollback.
5. **Creative & Multimodal Brain:** Specialist model routing for image, audio, video, and document understanding.

---

## 5. Initial Local AI Strategy & Model Routing

- **Primary Local Model:** `qwen3:4b` (4,096 token context initially; never default to 8B without idle resource justification).
  - Responsibilities: clip classification, topic extraction, routine summaries, metadata, first-pass scoring, basic planning, structured JSON, lightweight tool selection.
- **Embedding Model:** `nomic-embed-text` (semantic memory & document retrieval; do not keep loaded simultaneously with chat model by default).
- **Cloud Models:** Gemini API (+ Groq proxy failsafe) for complex reasoning, difficult planning, complex code/debugging, or low-confidence local responses.
- **Routing Policy:** Application-defined scoring rules & JSON schemas control routing based on task complexity, local availability, resource headroom, operating mode, priority, confidence, and API availability.

---

## 6. Resource Management & Operating Modes

See [CORE_RESOURCE_POLICY.md](./CORE_RESOURCE_POLICY.md) for exact thresholds:
- **RAM Guard:** Keep `>= 6.0 GB` available for Windows; pause heavy work if below 6.0 GB.
- **VRAM Guard:** Target `<= 4.0–4.5 GB` VRAM usage on RTX 3050 6 GB (`>= 1.5 GB` headroom).
- **Concurrency:** Max 1 loaded local model, 1 local inference request, 1 heavy background task at a time; unload with `keep_alive: 0` when appropriate.
- **Three Modes:** `Eco` (default lightweight monitoring), `Balanced` (normal work, pause heavy jobs when user active), `Performance` (idle-only batch processing).
- **Fail-Closed:** A failed resource check must never silently grant permission to proceed.

---

## 7. Future Workspaces (Extensible Design)

Workspaces isolate goals, memory, skills, config, queues, and metrics while sharing `src/core/`.
- **Workspace 1 (Active):** `youtube_sidehustle` (SideHustle Shorts automation).
- **Future Workspace (3+ years, design-ready only):** `sidequest` — documenting robotics, crafts, DIY, and creative builds via project-image understanding, build timelines, shot suggestions, scripts, and videos. *Do not implement now.*

---

## 8. Future-Session Protocol

When asked **"Continue SideHustle Core"**:
1. Read `docs/CORE_MASTER_PLAN.md`, `docs/CORE_ROADMAP.md`, and `docs/CORE_PROGRESS.md`.
2. Inspect the relevant current code.
3. Resume from the next incomplete milestone without repeating completed work.
4. Work in small, testable increments; run tests; update `docs/CORE_PROGRESS.md` and `docs/CORE_ROADMAP.md`.


---

## Emotional Connection and Subscriber Growth Engine (Implemented)

- **Objective:** Improve subscriber conversion, likes, comments, and shares by discovering content that creates genuine emotional connection and relatability rather than optimizing exclusively for raw views.
- **Content Pillars (Initial Testing Allocations):**
  - `Relatable real-life situations and emotions`: **35%**
  - `Movie storytelling, character analysis and meaningful scenes`: **25%**
  - `Creator and podcast moments`: **20%**
  - `Gaming, internet culture, technology and experimental content`: **20%**
- **Modules:** `src/evaluation/emotional_growth.py` (`EmotionalGrowthEngine`), `src/analytics/growth_db.py` (`get_engagement_rates_summary`), `src/analytics/channel_insights.py` (`Relatable Life & Emotions`), `agent.py` (human-approval editorial/rights gate before auto-upload).


---

## Balanced Content Intelligence, Occasional Monologues & Persistent Audience Learning

- **Channel Identity:** Diverse, engaging multi-genre channel (entertainment, relatable life experiences, psychology/observations, movie analysis, gaming/internet culture, tech/AI/business, occasional thinking monologues, creator/podcast moments, experimental). Never forced into a motivational-quote identity.
- **Decoupled Topics & Formats (`src/evaluation/content_intelligence.py`):** Independent 10-format registry (`FORMAT_REGISTRY`), adaptive diversity selector (prevents back-to-back format/category repetition, caps occasional monologues), and 11-dimension `score_audience_connection()` with mandatory copyright/policy gates.
- **Persistent Learning Repository (`src/analytics/learning_repo.py`):** Records per-video experiment metadata (`published_experiments`), structured discoveries (`learning_discoveries`: `observed_fact`, `statistical_pattern`, `ai_hypothesis`, `confirmed_finding`, preserving failed experiments), privacy-safe aggregate comment theme insights (`comment_theme_insights`), periodic learning reports, and CSV/Parquet exports (`logs/exports/`) for future data science.


---

## Master Roadmap Update: YouTube Channel Growth, Audience Intelligence & Continuous Optimization

- **Core Principle:** Grow views, subscribers, likes, comments, shares, returning viewers, and long-term monetization readiness without optimizing exclusively for raw views or rigid genre percentages.
- **Modules:** `src/analytics/growth_analyzer.py` (`ChannelGrowthAnalyzer`, `HOOK_LIBRARY`, `YPP_THRESHOLDS`), `src/analytics/learning_repo.py`, `src/evaluation/content_intelligence.py`, `src/evaluation/emotional_growth.py`, and `GET /api/growth/analyzer`.
