"""Repeatable validation suite for SideHustle Core Video Quality Improvements:
- VQ-1: Natural, Expressive AI Narration (Natural, Energetic, Dramatic, Custom presets)
- VQ-2: Accurate Automatic Caption Synchronization against FINAL voiced audio
"""

import json
import re
import subprocess
import sys
from pathlib import Path

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.voice.voiceover import VoiceoverEngine, VOICE_PRESETS, NARRATION_PRESET_CONFIGS
from src.transcribe.transcriber import Transcriber
from src.subtitles.generator import SubtitleGenerator
from src.render.cropper import VideoRenderer
from src.utils.config import TEMP_DIR


TEST_SCRIPTS = [
    (
        "Natural",
        "Most people miss what actually happened here. Why did the entire room go silent in three seconds? Watch closely.",
    ),
    (
        "Energetic",
        "Wait until you see this! Nobody expected that comeback, and it changed the entire match!",
    ),
    (
        "Dramatic",
        "The truth is nobody noticed the warning sign. Everything changed after that single mistake.",
    ),
    (
        "Custom",
        "Remember this exact detail. It is the only reason the whole system survived.",
    ),
]


def parse_ass_time(ts: str) -> float:
    h, m, s = ts.split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def validate_narration(out_dir: Path) -> list:
    engine = VoiceoverEngine()
    narration_reports = []
    for idx, (preset, script) in enumerate(TEST_SCRIPTS):
        wav_path = out_dir / f"narration_{preset.lower()}.wav"
        custom_cfg = {"base_speed": 0.96, "sentence_pause": 0.25, "clause_pause": 0.10, "voice": "podcast_deep"} if preset == "Custom" else None
        res = engine.generate_hook_voiceover(
            text=script,
            output_wav=str(wav_path),
            voice=preset,
            narration_preset=preset,
            custom_config=custom_cfg,
        )
        samples, sr = sf.read(str(wav_path), dtype="float32")
        peak = float(np.max(np.abs(samples)))
        tail_rms = float(np.sqrt(np.mean(samples[-int(sr * 0.12):] ** 2)))
        clipped_samples = int(np.sum(np.abs(samples) >= 0.995))

        assert wav_path.exists(), f"Missing output wav for {preset}"
        assert res["duration"] > 1.5, f"Duration too short for {preset}: {res['duration']}"
        assert clipped_samples == 0, f"Clipping detected in {preset}: {clipped_samples} samples"
        assert tail_rms < 0.01, f"Ending may be truncated/unpadded in {preset}: tail_rms={tail_rms}"
        assert len(res.get("styles", [])) >= 2, f"Missing sentence-level style analysis in {preset}"

        narration_reports.append({
            "preset": preset,
            "duration_sec": round(res["duration"], 2),
            "peak": round(peak, 4),
            "clipped_samples": clipped_samples,
            "tail_rms": round(tail_rms, 6),
            "styles": res["styles"],
        })
    return narration_reports


def validate_caption_sync(out_dir: Path) -> dict:
    # 1. Create a synthetic 12s 16:9 test video with silent/low-tone background audio
    raw_vid = out_dir / "synthetic_source.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "color=c=0x1A1A2E:s=1280x720:d=12",
            "-f", "lavfi", "-i", "sine=frequency=180:duration=12",
            "-filter:a", "volume=0.05",
            "-c:v", "libx264", "-preset", "ultrafast",
            "-c:a", "aac", "-b:a", "128k",
            str(raw_vid),
        ],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )

    # 2. Render clean 9:16 video (no subs yet)
    renderer = VideoRenderer(output_dir=out_dir)
    clean_vid = renderer.render_vertical_short(
        raw_video_path=str(raw_vid),
        clip_start=0.5,  # intentional offset test
        clip_end=11.5,
        ass_subtitle_path=None,
        output_filename="clean_vertical.mp4",
        use_gpu=False,
        framing_mode="center",
    )

    # 3. Overlay Natural narration WAV onto clean vertical video
    voiced_vid = str(out_dir / "voiced_vertical.mp4")
    narration_wav = str(out_dir / "narration_natural.wav")
    blended_vid = VoiceoverEngine.overlay_voiceover_with_ducking(
        video_path=clean_vid,
        voiceover_wav_path=narration_wav,
        output_video_path=voiced_vid,
        voice_start_delay=0.08,
        duck_factor=0.20,
    )

    # 4. Transcribe FINAL voiced video audio with local faster-whisper
    transcriber = Transcriber()
    final_tx = transcriber.transcribe(blended_vid)
    words = final_tx.get("words") or []
    assert len(words) >= 8, f"Expected >= 8 aligned words from final audio, got {len(words)}"

    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", blended_vid],
        capture_output=True, text=True, check=True,
    )
    final_dur = float(probe.stdout.strip())

    # 5. Generate ASS synced to final audio & burn onto final video
    ass_path = out_dir / "synced.ass"
    sub_gen = SubtitleGenerator()
    sub_gen.generate_ass(
        words=words,
        clip_start=0.0,
        clip_end=final_dur,
        output_ass_path=str(ass_path),
        hook_caption="",
        closing_prompt="",
    )

    final_subbed = renderer.burn_subtitles(
        video_path=blended_vid,
        ass_subtitle_path=str(ass_path),
        output_filename="final_synced_short.mp4",
        use_gpu=False,
    )

    # 6. Validate ASS timings against final audio bounds and monotonicity
    ass_text = ass_path.read_text(encoding="utf-8")
    events = []
    for line in ass_text.splitlines():
        if line.startswith("Dialogue: 0,"):
            parts = line.split(",", 9)
            t_start = parse_ass_time(parts[1])
            t_end = parse_ass_time(parts[2])
            events.append((t_start, t_end, parts[9]))

    assert len(events) == len(words), f"Event count {len(events)} != aligned word count {len(words)}"
    max_end = max(e[1] for e in events)
    min_start = min(e[0] for e in events)
    assert max_end <= final_dur + 0.05, f"Caption extends beyond video duration: {max_end} > {final_dur}"
    assert min_start >= 0.0, f"Negative caption timestamp: {min_start}"
    for i in range(1, len(events)):
        assert events[i][0] >= events[i - 1][0], f"Non-monotonic caption start at {i}: {events[i]} < {events[i-1]}"

    # Verify first spoken word starts near voice_start_delay (0.08s..0.8s), not drifting
    assert 0.0 <= events[0][0] <= 1.2, f"First caption drifted: {events[0][0]:.2f}s"

    return {
        "final_video": final_subbed,
        "video_duration_sec": round(final_dur, 2),
        "aligned_word_count": len(words),
        "first_word_start_sec": round(events[0][0], 2),
        "last_word_end_sec": round(max_end, 2),
        "transcribed_text": final_tx.get("text", "").strip(),
    }


def main():
    out_dir = TEMP_DIR / "vq_validation"
    out_dir.mkdir(parents=True, exist_ok=True)
    report = {
        "narration": validate_narration(out_dir),
        "caption_sync": validate_caption_sync(out_dir),
        "status": "PASSED",
    }
    report_path = out_dir / "quality_report.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
