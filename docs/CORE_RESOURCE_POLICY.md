# SIDEHUSTLE CORE — HARDWARE & RESOURCE POLICY

## Hardware Targets
- **Total RAM:** 24 GB (`>= 6.0 GB` available RAM must remain free for Windows and user apps).
- **GPU:** NVIDIA RTX 3050 6 GB (`<= 4.5 GB` VRAM target for SideHustle Core; preserve `>= 1.5 GB` headroom).
- **Concurrency:** Max `1` loaded local model, `1` local inference request at a time, `1` heavy background task at a time.
- **Initial Context Window:** `4,096` tokens (`num_ctx=4096`).

## Ollama Environment Controls
```powershell
OLLAMA_MODELS=d:\Coding\Major Project\SideHustle\models\ollama
OLLAMA_MAX_LOADED_MODELS=1
OLLAMA_NUM_PARALLEL=1
OLLAMA_MAX_QUEUE=32
```
- Unload local models after non-conversational batch tasks using `keep_alive: 0` where appropriate.
- Verify real VRAM allocation with `ollama ps` rather than assuming full GPU offload.

## Operating Modes
1. **Eco (Default):** Lightweight monitoring, SQLite ops, memory retrieval, queue management; no unnecessary model loading.
2. **Balanced:** Routine local `qwen3:4b` inference allowed when RAM/VRAM checks pass; pause heavy jobs when user is active; Gemini/Groq for complex tasks.
3. **Performance (Idle-Only):** Batch processing, clip evaluation, larger analysis, and controlled offline experiments; automatically reverts to Eco/Balanced when user resumes activity.

## Fail-Closed Rule
If a resource check fails or cannot read system memory/GPU state, **deny heavy execution** rather than silently proceeding.


---

## Priority Execution Tiers & Hysteresis Policy

- **Light (`light`):** Research, discovery, planning, analytics, DB maintenance. Allowed when `RAM >= 3.0 GB` and `CPU <= 90%` (even during active video playback).
- **Medium (`medium`):** Transcription, clip analysis, script/caption prep. Allowed when `RAM >= 4.5 GB`, `CPU <= 85%`, `VRAM free >= 1400 MB`, `Disk >= 1.5 GB`.
- **Heavy (`heavy`):** Local LLM, TTS, video rendering. Allowed when `RAM >= 6.0 GB`, `CPU <= 80%`, `VRAM free >= 2400 MB`, `GPU temp < 86C`, `Disk >= 1.5 GB` (background-compatible while user watches a series if spare resources are healthy).
- **Hysteresis:** Once a tier pauses, it requires `+0.6 GB` RAM and `-8%` CPU recovery headroom before resuming.

---

## Schedule Profiles & Sequential Heavy Execution

- **`college_schedule` (Default):** Daytime favors light/medium tasks and keeps laptop responsive while studying or watching videos; heavy GPU/rendering tasks run when idle (`>= 120s`) or during the overnight window (`23:00–07:00`).
- **`extended_24_7`:** Enables continuous day-and-night heavy execution whenever RAM/VRAM/thermal guards pass.
- **Sequential Heavy Lock:** Only one heavy workload (`youtube_autopilot`, `vyro_campaigns`, or `core_development`) may hold the GPU/heavy lock at any moment; background light monitoring continues unimpeded.
