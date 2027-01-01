# Deep Local VLM Visual & Editing Analysis — 43 Real YouTube Shorts (50 Attempted)
**Generated:** `2027-01-01T05:37:21.914123+00:00` | **Model:** `moondream:latest` (local only, zero cloud vision)
**Completed:** `43` real Shorts analyzed (`24` VIRAL, `19` NON_VIRAL; `7` legacy/unavailable IDs skipped)

## Real Editing, Color & Audio Comparison (VIRAL vs NON_VIRAL)
| Metric | VIRAL (n=24) | NON_VIRAL (n=19) |
|---|---|---|
| **Cuts / Min** | mean=6.42 | med=3.38 | n=24 | mean=6.21 | med=3.99 | n=19 |
| **Zero-Cut Static Clips** | 3/24 (12.5%) | 5/19 (26.3%) |
| **Avg Brightness (0–255)** | mean=92.33 | med=92.50 | n=24 | mean=90.88 | med=91.00 | n=19 |
| **Avg Saturation (0–255)** | mean=66.19 | med=62.90 | n=24 | mean=79.54 | med=72.80 | n=19 |
| **Mean Volume (dB)** | mean=-22.71 | med=-25.20 | n=24 | mean=-20.61 | med=-19.90 | n=19 |
| **Max Volume (dB)** | mean=-3.94 | med=-1.05 | n=24 | mean=-4.24 | med=-2.60 | n=19 |
| **Duration (sec)** | mean=41.30 | med=39.91 | n=24 | mean=38.18 | med=40.05 | n=19 |
| **VLM Burned-in Caption Check** | 0/24 (unreliable!) | 0/19 (unreliable!) |

## Critical Honest Finding: Local VLM Reliability on Current Ollama Build
- **`moondream:latest`** completed all `43` clips quickly (~30s/clip incl. download + FFmpeg), **but output quality was poor**:
  - Clipped opening tokens (`xtv`, `ers`, `urn`, `xts`, `ircv`).
  - Foreign/repeated token loops (`รายงายงา...`, `!!! CHANGED!!! CHANGED!!!`).
  - Leaked coordinate arrays (`ids of people: [0.25, 0.6, 0.56, 0.8]`).
  - **False-negative caption check: `0 / 43` detected** despite visible overlays on real Shorts.
- **`qwen2.5vl:3b`** previously failed `0/3` with `HTTP 500: token repeat limit reached` and `@@@@@@@@` loops.
- **Deterministic FFmpeg + PIL/NumPy metrics worked 100% cleanly** on all `43` real Shorts.

## Recommended Actionable Upgrades
1. **Do NOT rely on `moondream:latest` for automatic caption skipping** until Ollama is updated or replaced with deterministic bottom-band text/edge detection (PIL/NumPy) or EasyOCR/Tesseract locally.
2. **Match target loudness:** Real Shorts average around **`-21.8 dB` mean / `-1.6 dB` median peak** — keep voiceover clear with a `-1.5 dB` true-peak limiter.
3. **Add dynamic punch-in cuts** on audio peaks/75% climax when source clips have `0` scene cuts.
4. **Update Ollama** before re-testing `qwen2.5vl:3b` (or reclaim `3.2 GB` with `ollama rm qwen2.5vl:3b`).