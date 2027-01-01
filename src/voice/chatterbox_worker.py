"""Isolated Chatterbox TTS worker executed inside `.venv_chatterbox`.

Loads ChatterboxMultilingualTTS (or ChatterboxTTS), synthesizes chunked
audio with authorized male voice conditioning, reports VRAM/latency metrics,
and exits so 100% of GPU VRAM is released immediately after generation.
"""

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path


def normalize_for_tts(text: str, language_id: str) -> str:
    """Normalizes common acronyms/abbreviations for clean TTS pronunciation without changing meaning."""
    if language_id != "en":
        return text
    replacements = [
        (r"\bAI\b", "A.I."),
        (r"\bAPI\b", "A.P.I."),
        (r"\bGPU\b", "G.P.U."),
        (r"\bCPU\b", "C.P.U."),
        (r"\bCEO\b", "C.E.O."),
        (r"\bUSA\b", "U.S.A."),
        (r"\bGTA\b", "G.T.A."),
        (r"\bVRAM\b", "V-RAM"),
        (r"\bvs\.?\b", "versus"),
    ]
    out = text
    for pat, rep in replacements:
        out = re.sub(pat, rep, out)
    return out


EMPHASIS_WORDS = (
    "until", "suddenly", "realized", "truth", "secret", "freeze", "froze",
    "shocked", "dropped", "nobody", "never", "ever", "twist", "warning",
    "whispered", "changed everything", "disappeared", "caught", "stared",
    "mistake", "silence", "alone", "finally", "impossible", "wait",
)


def compute_beat_pause(chunk: str, base_pause: float) -> float:
    """Computes a natural storyteller breath pause after a sentence/beat."""
    c = (chunk or "").strip()
    low = c.lower()
    mult = 1.0
    if c.endswith("?"):
        mult = 1.45
    elif c.endswith("...") or "..." in c[-6:] or "—" in c:
        mult = 1.40
    elif c.endswith("!"):
        mult = 1.25
    elif len(c.split()) <= 7:
        mult = 1.30
    if any(w in low for w in ("until", "twist", "truth", "suddenly", "never", "nobody", "secret", "realized")):
        mult = max(mult, 1.35)
    return round(min(1.15, max(0.22, base_pause * mult)), 3)


def compute_chunk_emphasis(chunk: str, base_exag: float, base_cfg: float) -> tuple[float, float]:
    """Dynamically raises expressiveness on hooks, questions, short punchlines, and twist beats."""
    c = (chunk or "").strip()
    low = c.lower()
    exag = base_exag
    cfg = base_cfg
    if c.endswith("?") or c.endswith("!"):
        exag += 0.12
        cfg -= 0.05
    if any(w in low for w in EMPHASIS_WORDS):
        exag += 0.10
        cfg -= 0.04
    if len(c.split()) <= 7:
        exag += 0.08
    exag = round(min(0.85, max(0.35, exag)), 3)
    cfg = round(min(0.75, max(0.28, cfg)), 3)
    return exag, cfg


def split_chunks(text: str, max_chars: int = 150):
    sentences = [s.strip() for s in re.split(r"(?<=[.!?।])\s+", text.strip()) if s.strip()]
    chunks = []
    cur = ""
    for s in sentences:
        # Keep short punchy lines standalone so they get their own pause & emphasis!
        if cur and (len(cur) + 1 + len(s) > max_chars or len(s.split()) <= 7 or cur.endswith(("?", "!", "..."))):
            chunks.append(cur)
            cur = s
        else:
            cur = f"{cur} {s}".strip() if cur else s
    if cur:
        chunks.append(cur)
    return chunks or [text.strip()]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--payload-json", required=True)
    args = parser.parse_args()

    payload = json.loads(Path(args.payload_json).read_text(encoding="utf-8"))
    if payload.get("cache_dir"):
        os.environ["HF_HOME"] = str(payload["cache_dir"])
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

    import numpy as np
    import soundfile as sf
    import torch

    req_device = payload.get("device", "auto")
    if req_device == "auto":
        device = "cuda" if torch.cuda.is_available() else "cpu"
    else:
        device = req_device
        if device == "cuda" and not torch.cuda.is_available():
            device = "cpu"

    text = str(payload["text"]).strip()
    language_id = str(payload.get("language_id", "en"))
    audio_prompt_path = payload.get("audio_prompt_path")
    if not audio_prompt_path or not Path(audio_prompt_path).exists():
        raise FileNotFoundError(
            f"Authorized male reference audio missing: {audio_prompt_path}. "
            "Refusing to fall back to an unknown default voice."
        )

    exaggeration = float(payload.get("exaggeration", 0.46))
    cfg_weight = float(payload.get("cfg_weight", 0.52))
    temperature = float(payload.get("temperature", 0.72))
    default_rp = 1.2 if language_id == "en" else 1.8
    repetition_penalty = float(payload.get("repetition_penalty", default_rp))
    pause_sec = float(payload.get("chunk_pause_sec", 0.22))
    output_wav = Path(payload["output_wav"])
    output_wav.parent.mkdir(parents=True, exist_ok=True)

    t0 = time.time()
    import perth
    if getattr(perth, "PerthImplicitWatermarker", None) is None:
        perth.PerthImplicitWatermarker = perth.DummyWatermarker

    use_english_dedicated = (language_id == "en" and bool(payload.get("use_english_dedicated", True)))
    if use_english_dedicated:
        from chatterbox.tts import ChatterboxTTS
        model = ChatterboxTTS.from_pretrained(device=device)
    else:
        from chatterbox.mtl_tts import ChatterboxMultilingualTTS
        model = ChatterboxMultilingualTTS.from_pretrained(device=device)
    load_sec = time.time() - t0

    clean_text = normalize_for_tts(text, language_id)
    chunks = split_chunks(clean_text, max_chars=int(payload.get("max_chunk_chars", 150)))
    audio_parts = []
    sr = int(getattr(model, "sr", 24000))

    rng = np.random.default_rng(7)
    t1 = time.time()
    for idx, chunk in enumerate(chunks):
        c_exag, c_cfg = compute_chunk_emphasis(chunk, exaggeration, cfg_weight)
        if use_english_dedicated:
            wav = model.generate(
                chunk,
                audio_prompt_path=str(Path(audio_prompt_path).resolve()),
                exaggeration=c_exag,
                cfg_weight=c_cfg,
                temperature=temperature,
                repetition_penalty=repetition_penalty,
            )
        else:
            wav = model.generate(
                chunk,
                language_id=language_id,
                audio_prompt_path=str(Path(audio_prompt_path).resolve()),
                exaggeration=c_exag,
                cfg_weight=c_cfg,
                temperature=temperature,
                repetition_penalty=repetition_penalty,
            )
        arr = wav.squeeze().detach().cpu().numpy().astype(np.float32)
        if len(arr) > 0:
            fade_n = min(int(sr * 0.018), len(arr) // 4)
            if fade_n > 1:
                arr[:fade_n] *= np.linspace(0.0, 1.0, fade_n, dtype=np.float32)
                arr[-fade_n:] *= np.linspace(1.0, 0.0, fade_n, dtype=np.float32)
            audio_parts.append(arr)
            if idx < len(chunks) - 1:
                # Dynamic storyteller breath pause with subtle -58 dBFS mic room tone
                beat_pause = compute_beat_pause(chunk, pause_sec)
                pause_n = int(sr * beat_pause)
                audio_parts.append(rng.normal(0.0, 0.0012, pause_n).astype(np.float32))

    # 180ms trailing silence pad prevents AAC/MP4 end truncation
    audio_parts.append(np.zeros(int(sr * 0.18), dtype=np.float32))
    full_audio = np.concatenate(audio_parts) if audio_parts else np.zeros(sr, dtype=np.float32)
    peak = float(np.max(np.abs(full_audio))) if len(full_audio) > 0 else 0.0
    if peak > 1e-4:
        full_audio = (full_audio / peak) * 0.89

    sf.write(str(output_wav.resolve()), full_audio, sr)
    gen_sec = time.time() - t1

    peak_vram_mb = (
        round(torch.cuda.max_memory_allocated() / (1024 ** 2), 1)
        if device == "cuda" and torch.cuda.is_available()
        else 0.0
    )

    del model
    if device == "cuda" and torch.cuda.is_available():
        torch.cuda.empty_cache()

    result = {
        "status": "success",
        "device": device,
        "language_id": language_id,
        "output_wav": str(output_wav.resolve()),
        "duration_sec": round(len(full_audio) / sr, 3),
        "sample_rate": sr,
        "chunks": len(chunks),
        "load_sec": round(load_sec, 2),
        "gen_sec": round(gen_sec, 2),
        "peak_vram_mb": peak_vram_mb,
    }
    print("CHATTERBOX_RESULT_JSON:" + json.dumps(result))


if __name__ == "__main__":
    main()
