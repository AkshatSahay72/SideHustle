# SIDEHUSTLE CORE — ARCHITECTURE DECISIONS LOG

## ADR-001: Preserve SQLite + Existing YouTube Pipeline
- **Decision:** Keep `logs/growth_intelligence.db` (SQLite) and existing `src/` YouTube modules intact; build SideHustle Core incrementally under `src/core/`.
- **Rationale:** Zero-cost, local-first, already tested with 35+ live snapshots; avoids risky rewrites.

## ADR-002: Zero-Dependency Windows Resource Monitor (`ctypes` + `nvidia-smi`)
- **Decision:** Use `ctypes.windll.kernel32.GlobalMemoryStatusEx` for RAM and `nvidia-smi` for RTX 3050 VRAM/utilization instead of requiring `psutil` installation.
- **Rationale:** Respects software-installation approval policy and works immediately in `.venv`.

## ADR-003: Model Router (`Ollama qwen3:4b` -> `Gemini` -> `Groq`)
- **Decision:** Route routine structured/classification tasks to local `qwen3:4b` (when Ollama + resources permit) and complex reasoning/fallback to Gemini → Groq (`GROQ_API`).
- **Rationale:** Minimizes cloud API dependency while preserving high reasoning quality and uninterrupted execution even before Ollama is installed.

## ADR-004: Fail-Closed Resource Guard
- **Decision:** Any failed or unreadable resource check blocks heavy background execution.
- **Rationale:** Protects Lenovo LOQ responsiveness and prevents silent OOM/VRAM exhaustion.

- **2026-12-16 — Preserve Missing Analytics Metrics as `None`:** `ChannelGrowthAnalyzer` never treats missing YouTube Analytics fields (`returning_viewers`, `stayed_to_watch_pct`, `shares`) as `0`; normalized per-1K rates return `None` when underlying data is unavailable.
- **2026-12-16 — YPP Thresholds vs Approval:** `compute_ypp_progress` tracks official 500-sub/3K-hr/3M-Shorts and 1K-sub/4K-hr/10M-Shorts eligibility thresholds while explicitly noting YouTube's manual/policy originality review.
- **2026-12-16 — Vyro Terms-Compliant Automation Boundary:** Because Vyro (`vyro.com`) provides no public creator API and prohibits unauthorized scraping or bot submissions, campaign discovery uses authorized feeds or assisted JSON/brief imports, India accounts automatically exclude TikTok, and payouts/unusual perpetual licenses require explicit user authorization.
