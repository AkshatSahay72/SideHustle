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
    """Normalizes symbols, abbreviations, and numbers as spoken without changing meaning."""
    if language_id != "en":
        return text
    replacements = [
        (r"%", " percent"),
        (r"&", " and "),
        (r"\$([0-9]+(?:\.[0-9]+)?)", r"\1 dollars"),
        (r"\bAI\b", "A.I."),
        (r"\bAPI\b", "A.P.I."),
        (r"\bGPU\b", "G.P.U."),
        (r"\bCPU\b", "C.P.U."),
        (r"\bCEO\b", "C.E.O."),
        (r"\bUSA\b", "U.S.A."),
        (r"\bGTA\b", "G.T.A."),
        (r"\bPM\b", "P.M."),
        (r"\bAM\b", "A.M."),
        (r"\bVRAM\b", "V-RAM"),
        (r"\bvs\.?\b", "versus"),
    ]
    out = text
    for pat, rep in replacements:
        out = re.sub(pat, rep, out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    return out


EMPHASIS_WORDS = (
    "until", "suddenly", "realized", "truth", "secret", "freeze", "froze",
    "shocked", "dropped", "nobody", "never", "ever", "twist", "warning",
    "whispered", "changed everything", "disappeared", "caught", "stared",
    "mistake", "silence", "alone", "finally", "impossible", "wait",
)


def compute_beat_pause(chunk: str, base_pause: float) -> float:
    """Punctuation-aware natural storyteller pause (distinct timing per punctuation type)."""
    c = (chunk or "").strip()
    low = c.lower()
    wc = len(c.split())
    if c.endswith("...") or "…" in c[-3:] or c.endswith("—"):
        sec = max(0.68, base_pause * 1.45)
    elif c.endswith("?"):
        sec = max(0.62, base_pause * 1.32)
    elif c.endswith("!"):
        sec = max(0.50, base_pause * 1.08)
    elif c.endswith((",", ";", ":")):
        sec = 0.19
    elif wc <= 6:
        sec = 0.56
    elif any(w in low for w in ("until", "twist", "truth", "suddenly", "realized", "never", "nobody", "secret")):
        sec = max(0.58, base_pause * 1.22)
    else:
        # Regular full stop: scale gently with sentence length (longer sentence -> slightly longer breath)
        sec = min(0.48, max(0.32, 0.30 + min(0.16, wc * 0.008)))
    # Subtle deterministic variation so pauses never sound robotic or constant
    jitter = ((sum(ord(ch) for ch in c[-6:]) % 9) - 4) * 0.012
    return round(min(0.95, max(0.14, sec + jitter)), 3)


def compute_chunk_emphasis(chunk: str, base_exag: float, base_cfg: float) -> tuple[float, float, float]:
    """
    Returns (exaggeration, cfg_weight, gain_db) creating natural contrast:
    ordinary setup lines stay grounded while hooks, questions, punchlines & twist lines lift.
    """
    c = (chunk or "").strip()
    low = c.lower()
    wc = len(c.split())
    is_highlight = False
    exag = max(0.42, base_exag - 0.06)  # Calm baseline so highlights genuinely stand out
    cfg = min(0.60, base_cfg + 0.04)
    gain_db = 0.0

    if c.endswith("?") or c.endswith("!"):
        exag += 0.18
        cfg -= 0.08
        gain_db += 1.0
        is_highlight = True
    if any(w in low for w in EMPHASIS_WORDS):
        exag += 0.14
        cfg -= 0.06
        gain_db += 0.8
        is_highlight = True
    if wc <= 6:
        exag += 0.10
        gain_db += 0.6
        is_highlight = True
    if not is_highlight and wc >= 16:
        # Longer narrative setup: keep conversational and steady
        cfg = min(0.62, cfg + 0.03)

    exag = round(min(0.86, max(0.38, exag)), 3)
    cfg = round(min(0.72, max(0.28, cfg)), 3)
    gain_db = round(min(2.0, max(-0.5, gain_db)), 2)
    return exag, cfg, gain_db


def parse_script_beats(text: str, max_chars: int = 135) -> list[tuple[str, float | None]]:
    """
    Parses natural spoken scripts into `(sentence_text, explicit_pause_sec_or_None)`.
    Supports optional inline pause markers on their own lines:
      At midnight, my phone stayed quiet. | 0.4
      Not a single text. | 0.2
      Until the intercom buzzed twice. | 0.8
    Falls back cleanly to punctuation-aware beat splitting when no `|` markers exist.
    """
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    has_pipe = any(re.search(r"\|\s*[0-9]+(?:\.[0-9]+)?\s*$", ln) for ln in lines)
    if has_pipe:
        out: list[tuple[str, float | None]] = []
        for ln in lines:
            m = re.match(r"^(.*?)\s*\|\s*([0-9]+(?:\.[0-9]+)?)\s*$", ln)
            if m:
                sent = m.group(1).strip()
                pause_val = round(min(1.50, max(0.10, float(m.group(2)))), 3)
                if sent:
                    out.append((sent, pause_val))
            else:
                # Strip stray trailing pipe if malformed
                clean_ln = re.sub(r"\|\s*$", "", ln).strip()
                if clean_ln:
                    out.append((clean_ln, None))
        if out:
            return out

    return [(b, None) for b in split_chunks(text, max_chars=max_chars)]


def split_chunks(text: str, max_chars: int = 135):
    """Splits text into natural spoken beats respecting sentences, ellipses, and clause breaks."""
    # First split on sentence-ending punctuation and explicit ellipsis beats
    raw_beats = [s.strip() for s in re.split(r"(?<=[.!?।])\s+|(?<=\.\.\.)\s+", text.strip()) if s.strip()]
    beats = []
    for rb in raw_beats:
        # Split long sentences (>115 chars) at a natural comma/semicolon/dash pause
        if len(rb) > 115 and any(p in rb for p in (", ", "; ", " — ", " - ")):
            sub = [p.strip() for p in re.split(r"(?<=[,;])\s+|\s+[—-]\s+", rb) if p.strip()]
            buf = ""
            for p in sub:
                if buf and len(buf) + 1 + len(p) > 95:
                    beats.append(buf)
                    buf = p
                else:
                    buf = f"{buf} {p}".strip() if buf else p
            if buf:
                beats.append(buf)
        else:
            beats.append(rb)
    return beats or [text.strip()]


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
    beats = parse_script_beats(clean_text, max_chars=int(payload.get("max_chunk_chars", 135)))
    chunks = [b[0] for b in beats]
    audio_parts = []
    sr = int(getattr(model, "sr", 24000))

    rng = np.random.default_rng(7)
    t1 = time.time()
    for idx, (chunk, explicit_pause) in enumerate(beats):
        c_exag, c_cfg, c_gain_db = compute_chunk_emphasis(chunk, exaggeration, cfg_weight)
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
            # Subtle dynamic lift on highlighted beats so key words naturally stand out
            if abs(c_gain_db) > 0.05:
                arr *= float(10.0 ** (c_gain_db / 20.0))
            fade_n = min(int(sr * 0.024), len(arr) // 4)
            if fade_n > 1:
                arr[:fade_n] *= (0.5 - 0.5 * np.cos(np.linspace(0.0, np.pi, fade_n, dtype=np.float32)))
                arr[-fade_n:] *= (0.5 + 0.5 * np.cos(np.linspace(0.0, np.pi, fade_n, dtype=np.float32)))
            audio_parts.append(arr)
            if idx < len(beats) - 1:
                # Use explicit `| seconds` pause when provided, else punctuation-aware pause (zero spray noise)
                beat_pause = explicit_pause if explicit_pause is not None else compute_beat_pause(chunk, pause_sec)
                pause_n = int(sr * beat_pause)
                audio_parts.append(np.zeros(pause_n, dtype=np.float32))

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
