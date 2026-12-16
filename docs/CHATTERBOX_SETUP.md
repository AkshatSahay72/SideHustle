# Chatterbox Adaptive Male Voiceover — Setup & Reference Guide

## 1. Maintenance Status, License & Isolation
- **Upstream Repository:** `https://github.com/resemble-ai/chatterbox` (MIT License; public open-source research asset — Resemble AI's commercial focus shifted, so do not assume ongoing upstream maintenance).
- **Models:**
  - `ResembleAI/chatterbox` (Chatterbox Multilingual V3, 0.5B parameters, supports `en` and `hi` among 23 languages).
  - `ResembleAI/Chatterbox-Multilingual-hi` (Hindi-focused variant, configurable via `CHATTERBOX_MODEL_VARIANT`).
- **Environment Isolation:** Installed in `.venv_chatterbox` (Python 3.11.9 + `torch==2.6.0+cu124` + `chatterbox-tts==0.1.7`) so main `.venv` dependencies (`faster-whisper`, `kokoro-onnx`, `fastapi`) remain completely untouched.
- **Model Cache:** Stored locally inside `./models/chatterbox_cache/`.

## 2. Authorized Male Voice References (Mandatory)
Chatterbox voice cloning requires **authorized male reference recordings** placed in `assets/voice_references/`:
- `assets/voice_references/male_english_reference.wav` (for English scripts)
- `assets/voice_references/male_hindi_reference.wav` (for Hindi scripts; also preferred for Hinglish)

> **Fail-Closed Policy:** `ChatterboxAdaptiveNarrator.resolve_male_reference()` **never** silently falls back to a female or unverified default voice. If the required reference `.wav` is missing, generation stops with `MissingMaleReferenceError`.

## 3. Configuration (`.env` / `src/utils/config.py`)
- `TTS_ENGINE=kokoro` (default remains `kokoro` until Chatterbox audition samples are approved by the user; set to `chatterbox` once approved).
- `CHATTERBOX_MODEL_VARIANT=multilingual_v3`
- `CHATTERBOX_DEVICE=auto` (`auto`, `cuda`, `cpu`)
- `CHATTERBOX_MAX_VRAM_MB=4500`
- `MALE_ENGLISH_REF_WAV=assets/voice_references/male_english_reference.wav`
- `MALE_HINDI_REF_WAV=assets/voice_references/male_hindi_reference.wav`

## 4. Hardware & Resource Protection
- Runs in a dedicated subprocess (`.venv_chatterbox`) that unloads and exits after each generation, releasing 100% of GPU VRAM before `faster-whisper` runs final-audio caption alignment.
- Checks `ResourceManager` (`vram_free >= 4200 MB` and `ram_avail >= 6.0 GB`) before selecting CUDA; falls back to CPU if constrained and aborts if `emergency_stop` is active.
