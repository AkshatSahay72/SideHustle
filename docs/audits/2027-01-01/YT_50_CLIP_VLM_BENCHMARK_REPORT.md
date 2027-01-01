# 50-Clip YouTube Shorts Analysis, Local VLM Benchmark & News Intelligence Report
**Date:** `2027-01-01` | **Hardware:** Intel i5, 24 GB RAM, NVIDIA RTX 3050 6GB | **Mode:** 100% Local (zero cloud vision APIs)

---

## 1. 50 Real YouTube Shorts Analysis (Audio, Pacing, Hook & Editing)
Source: `logs/viral_benchmark_corpus.json` (first 50 clips: **27 Viral** vs **23 Non-Viral**).

| Metric | Viral (n=27) Mean / Median | Non-Viral (n=23) Mean / Median | Key Editing Takeaway |
|---|---:|---:|---|
| **Views** | `1,716,417` / `135,832` | `407` / `36` | Huge separation |
| **Duration (sec)** | `42.5s` / **`44.3s`** | `39.0s` / `40.9s` | Sweet spot is **`32–52s`** (p25–p75) |
| **Speech Rate (WPM)** | `97.0` / **`85.8`** | `108.1` / `107.0` | **Slightly slower, clearer pacing wins** — let punchlines breathe |
| **First Word Latency** | `1.74s` / **`0.35s`** | `0.81s` / `0.00s` | Visual/audio beat at 0–0.4s works better than rushing speech |
| **First 3s Words** | `6.26` / **`6.0`** | `8.52` / `9.0` | Punchier openings beat cramming words in |
| **First 5s Words** | `10.07` / **`10.0`** | `13.00` / `13.0` | Keep the first 5s crisp & readable |
| **Longest Pause (sec)** | `6.92s` / **`5.10s`** | `6.11s` / `4.49s` | Strategic dramatic pauses outperform non-stop chatter |
| **Pause Ratio** | `0.34` / **`0.32`** | `0.35` / `0.37` | ~30–35% breathing room is healthy |
| **Climax Offset Ratio** | `0.75` / **`0.75`** | `0.74` / `0.75` | Classic setup → buildup → payoff around 75% |
| **Reaction Screams / Peaks** | **`74.1%` (20/27)** | `56.5%` (13/23) | **+17.6% lift** for high-energy audio reaction peaks |

### Our Current Pipeline vs Top 50 Viral Shorts (Concrete Gaps)
1. **Static framing (`0` scene cuts):** In our latest 8 real `local_visual_scans`, **4 out of 8 clips had `0` scene cuts across `31–47s`**. Our renderer only adds a subtle `1.0 → 1.06x` zoom — adding **punch-in cuts on audio energy peaks (`75%` climax & reaction screams)** will make clips feel far more dynamic.
2. **Audio peak / scream weighting:** Viral clips are `+17.6%` more likely to contain reaction energy peaks. Prioritize `AudioLoudnessScanner` peak scoring alongside transcript hooks for comedy/gaming/IRL.
3. **Hook breathing room:** Avoid forcing narration immediately over the first 0.0s of reaction clips; keep opening hook crisp (`<= 6 words` in the first 3s).
4. **Caption readability:** Keep line lengths tight so viewers read effortlessly during 85–100 WPM delivery, and keep burned-in caption deduplication active.

---

## 2. Local VLM Head-to-Head Benchmark (`moondream:latest` vs `qwen2.5vl:3b`)
Tested on real extracted frame from `output/clip_0d7e52b2_g17hFdMT02o.mp4` (`keep_alive: 0`, RTX 3050 6GB).

| Model | Disk Size | Endpoint | Latency | Actual Output | Verdict |
|---|---:|---|---:|---|---|
| **`moondream:latest`** | `1.7 GB` | `/api/generate` (scene) | `4.58s` | `"xtv news channel with a woman and a man on the screen."` | **PASS (minor first-token clip)** |
| **`moondream:latest`** | `1.7 GB` | `/api/generate` (captions) | `5.04s` | `""` (empty) | Weak on OCR/multi-clause prompts |
| **`moondream:latest`** | `1.7 GB` | `/api/generate` (editing) | `3.73s` | `""` (empty) | Weak on layout prompts |
| **`moondream:latest`** | `1.7 GB` | `/api/chat` (combined) | `5.10s` | `"xtv news bulletin with a woman and a man on the screen."` | **Best reliable option** |
| **`qwen2.5vl:3b`** | `3.2 GB` | `/api/generate` (all 3) | `10.4–66.2s` | `HTTP 500: prediction aborted, token repeat limit reached` | **FAIL (0/3)** |
| **`qwen2.5vl:3b`** | `3.2 GB` | `/api/chat` (`repeat_penalty=1.25`) | `13.11s` | `@@@@@@@@@@@@@@@@...` (80 repeated `@` tokens) | **FAIL (broken output)** |

### Important Root-Cause Note
Both `qwen3:4b` (earlier) and `qwen2.5vl:3b` (today) hit **Ollama's `token repeat limit` failure** on this Windows build. **Recommendation:**
- **Keep `moondream:latest` as the active local VLM** (fast `~4.5s`, reliable, low VRAM).
- **Do NOT route production to `qwen2.5vl:3b`** until Ollama is updated or tested with a different quant/vision model.
- Note: `moondream:latest` consistently clips its very first token (`"xtv"` / `"ers"` / `"urn"`). Use it for high-level scene/caption checks, not verbatim captioning.
- You can run `ollama rm qwen2.5vl:3b` anytime to reclaim **3.2 GB** of disk space.

---

## 3. World News Sub-Agent Triage (`logs/urgent_news_queue.json` — 25 Corroborated Items)
Top **high-impact, multi-source corroborated stories** worth turning into timely Shorts/explainers:

| Priority | Sources | Headline | Channel Fit |
|---|---:|---|---|
| **HIGH** | **3 src** | Trump raises US auto tariffs on Canada to 35% + bans Chinese cars | **Business / Tech / Auto** |
| **HIGH** | **3 src** | Iran warns "ready for war" as US weighs strikes — oil surges 7% | **World / Markets explainer** |
| **HIGH** | **2 src** | Massive avalanche in J&K's Gurez (India) — 60–65+ dead | **India breaking news (sensitive, factual tone)** |
| **MEDIUM** | **3 src** | Russia & Ukraine New Year ceasefire / 700 POW exchange | **World news summary** |
| **MEDIUM** | **2 src** | Tamil Nadu seafarer killed in US drone attack near Cuba | **India / Geopolitics** |

### Recommended System Improvements (Next Implementation Steps)
1. **Pin `LocalVisualAnalyzer.detect_local_vlm()`** to prefer `moondream` explicitly so it never accidentally selects broken `qwen2.5vl:3b`!
2. **Add dynamic punch-in zoom cuts** on audio reaction peaks (~75% climax & loud peaks) for static `0-cut` clips (`50%` of recent scans!).
3. **Add News-to-Video trigger** for corroborated `source_count >= 3` stories in `urgent_news_queue.json` fitting core genres (Tech/Business/World/India).
4. **Update Ollama** later before re-testing `qwen2.5vl:3b` or reclaim `3.2 GB` via `ollama rm qwen2.5vl:3b`.
5. **Re-auth `token.json`** with `yt-analytics.readonly` so retention/subscriber metrics unlock for `LearningBrain`.
