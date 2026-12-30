# DATABASE, STORAGE & HARDWARE RESOURCE AUDIT
**Date:** `2026-12-31` | **Mode:** Strictly Read-Only

## SQLite Databases (`logs/*.db`)

| Database | Size | Tables | Notable Row Counts & Health |
|---|---:|---:|---|
| `growth_intelligence.db` | `6,612 KB` | 30 | `analytics_snapshots: 19,559` (**bloat**), `trend_observations: 4,592`, `clip_evaluations: 490`, `llm_eval_cache: 399`, `learning_audit_log: 288`, `trends: 236`, `uploaded_clips: 77`, `publishing_jobs: 77`, `query_attribution: 0`, `video_qa_reports: 0`, `longform_research_dossiers: 0`, `longform_videos: 0`, `comment_theme_insights: 0`, `content_experiments: 0` |
| `core_tasks.db` | `5,660 KB` | 1 | `core_tasks: 4,784` (`4,774` completed, `10` pending — **no pruning**) |
| `core_dev_experiments.db` | `1,556 KB` | 2 | `core_dev_experiments: 3,450` (`3,447` verified_ready, `3` rejected_rollback — **bloat**), `self_learn_notes: 1` |
| `core_memory.db` | `808 KB` | 3 | `core_task_history: 4,899` (**no pruning**), `core_memories: 76`, `core_decisions: 16` |
| `core_learning.db` | `96 KB` | 1 | `learning_experiments: 489` |
| `shared_clip_engine.db` | `96 KB` | 10 | `local_visual_scans: 7`, `visual_keyframes: 21`; remaining 8 tables = **`0` rows** |
| `vyro_pipeline.db` | `76 KB` | 7 | `vyro_campaigns: 1`, `vyro_accounts: 1` (dormant by design) |
| `core_workspaces.db` | `12 KB` | 1 | `workspaces: 4` |

## Key JSON Stores (`logs/*.json`)
- `daily_uploads.json` (`0.5 KB`): **STALE** — last key `2026-12-06`. Authoritative source is `publishing_jobs`.
- `pipeline_decisions.json` (`1.0 KB`): `1` entry (`Karunesh Talwar on Gadar Movie Plot`, repaired to `needs_approval`).
- `query_selection_history.json` (`8.8 KB`): `16` entries (`16/16` bucketed `proven`).
- `urgent_news_queue.json` (`6.0 KB`): `5` corroborated urgent news items.
- `query_selector_shadow_test.json` (`0.5 KB`): `train=82`, `test=36`, `top_k=10`, `engagement_delta=0.0`, `leakage_free=True`.
- `viral_benchmark_corpus.json` (`42.7 KB`): `57` items.
- `daily_report_2026-12-16..31.json`: `14` daily reports generated.

## Hardware & Disk Footprint (Live Read-Only Snapshot)
- **Mode:** `performance` (`extended_24_7`, `is_overnight: true`, `emergency_stop: false`, `heavy_lock_owner: null`)
- **CPU:** `23.2%` | **Power:** AC connected (`98%`)
- **RAM:** `6.62 GB` available / `23.71 GB` total (`72.0%` used)
- **GPU:** `NVIDIA GeForce RTX 3050 6GB Laptop GPU` — `93 / 6144 MB` used (`0.0%` util, `46°C`)
- **Disk Free:** `43.54 GB`
- **Directories:**
  - `models/`: **`10,747.52 MB` (~10.5 GB)**
  - `temp/`: `322.68 MB`
  - `output/`: `12.06 MB`
  - `logs/backups/`: `17.18 MB`

## Security Hygiene
- **Hardcoded secrets in `src/` or `agent.py`:** `[]` (0 hits).
- **`.env` keys present (names only):** `GEMINI_API_KEY`, `TARGET_SEARCH_QUERY`, `MAX_UPLOADS_PER_DAY`, `TEMP_DIR`, `OUTPUT_DIR`, `CHROME_PROFILE_DIR`, `GROQ_API_KEY`.
