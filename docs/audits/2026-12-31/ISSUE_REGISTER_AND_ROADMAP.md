# PRIORITIZED ISSUE REGISTER & PROPOSED ROADMAP
**Date:** `2026-12-31` | **Status:** Proposed only — awaiting user review & approval (NO fixes applied)

## Issue Register

| ID | Priority | Component | Problem | Evidence | Recommended Fix | Risk |
|---|---|---|---|---|---|---|
| `ISS-01` | **P0/P1** | Analytics Sync | `avg_pct_viewed`, `subscribers_gained`, `shares` are `NULL` across all `120` latest snapshots | `CHANNEL_LATEST_SNAPSHOTS` query | Audit YouTube Analytics API v2 OAuth scope & backfill query; log explicit API errors instead of storing `NULL` silently | Low |
| `ISS-02` | **P1** | `AdaptiveQuerySelector` | `16/16` live query selections bucketed `proven` (`0` `experimental`, `0` `urgent_news`) | `logs/query_selection_history.json` | Exclude generic stopwords (`podcast`, `stream`, `moments`, `funny`, `clips`) from `matched` overlap; require `>=2` specific tokens | Low |
| `ISS-03` | **P1** | Storage / Pruning | Unbounded growth: `19,559` `analytics_snapshots`, `4,899` `core_task_history`, `4,784` `core_tasks`, `3,450` `core_dev_experiments` | Read-only DB scan | Deduplicate identical snapshots (insert only when metrics change or window hits 24h/7d/28d) + add 30-day retention pruning | Low |
| `ISS-04` | **P1** | `LongFormResearchAgent` / News | `google_news_in` returns `HTTP 429` intermittently; `Artificial intelligence` dry-run had only 1 source (`wikipedia_summary`) | Live RSS & dossier runs | Add secondary reliable public RSS feeds (e.g. Reuters/AP/TechCrunch) & retry backoff | Low |
| `ISS-05` | **P2** | `shared_clip_engine.db` | `8/10` tables empty (`sources`, `transcripts`, `candidate_moments`, etc.) | DB row-count audit | Either wire Shorts ingestion into `shared_clip_engine.db` or document it strictly as visual-cache storage | Medium |
| `ISS-06` | **P2** | `LocalVisualAnalyzer` | `moondream:latest` hallucinates objects on dark stage frames (`"urn of water..."`) | Live pipeline decision log | Upgrade to `qwen2.5vl:3b` (when VRAM allows) or restrict `moondream` to high-confidence caption/scene checks | Low |
| `ISS-07` | **P2** | Legacy JSON | `logs/daily_uploads.json` stopped updating after `2026-12-06` | JSON audit | Deprecate remaining readers in favor of `publishing_jobs` | Low |
| `ISS-08` | **P2** | SQLite Hygiene | `ResourceWarning: unclosed database` across test suite | `unittest` output | Convert legacy `_connect()` helpers to `@contextmanager` calling `conn.close()` | Low |
| `ISS-09` | **P3** | Disk Cleanup | `models/` is `10.5 GB`, `temp/` is `322.68 MB` | Directory scan | Audit unused cached models in `models/` and auto-prune `temp/` files older than 24h | Low |
| `ISS-10` | **P4** | Long-Form Production | Multi-minute video assembler, TTS stitching, and face-tracked reframing not yet built | `longform_videos: 0` | Implement after `ISS-01` & `ISS-02` prove real audience retention signals | High |

## Proposed Implementation Order (Awaiting Approval)
1. **Immediate (P0/P1):** Fix `ISS-01` (YouTube Analytics API retention/subscriber sync) so `LearningBrain` sees real watch-time and sub conversion.
2. **Next (P1):** Fix `ISS-02` (`AdaptiveQuerySelector` stopword filter so `experimental` and `urgent_news` buckets genuinely fire) + `ISS-03` (snapshot deduplication & task pruning).
3. **Reliability (P2):** Fix `ISS-08` (close SQLite connections cleanly), `ISS-04` (news feed diversification), and `ISS-07` (retire stale `daily_uploads.json`).
4. **Validation Milestone:** Collect `>= 15` attributed post-change uploads with completed `7d` analytics windows before evaluating `AdaptiveQuerySelector` lift or building multi-minute long-form video assembly (`ISS-10`).
