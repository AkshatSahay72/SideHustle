"""Generates 3 real local Demo Shorts + 1 real local Demo Long-Form video in `output/`.

Strictly LOCAL (`upload_after_render=False`) — never uploads to YouTube.
Uses the full upgraded pipeline:
- AdaptiveStyleEngine + VideoRenderer (audio-peak punch-in zooms + -1.5 dB limiter)
- Deterministic CPU burned-in caption dedup + sanitized local VLM
- VideoQAAgent post-render inspection
- LongFormResearchAgent dossier -> chaptered 16:9 explainer video
"""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import List

from PIL import Image, ImageDraw, ImageFont

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from agent import AutoClipperAgent
from src.intelligence.longform_research import LongFormResearchAgent
from src.media_foundation.video_qa import VideoQAAgent
from src.utils.config import LOGS_DIR, OUTPUT_DIR, TEMP_DIR
from src.utils.logger import logger

DEMO_SHORT_TOPICS = [
    ("tech_podcast", "Lex Fridman podcast AI future insights"),
    ("comedy_irl", "stand up comedy crowd work funny moments"),
    ("gaming", "CaseOh funny horror gaming stream highlights"),
]


def _load_font(size: int) -> ImageFont.ImageFont:
    for p in (
        r"C:\Windows\Fonts\segoeuib.ttf",
        r"C:\Windows\Fonts\arialbd.ttf",
        r"C:\Windows\Fonts\arial.ttf",
    ):
        if Path(p).exists():
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                pass
    return ImageFont.load_default()


def _clean_display(text: str) -> str:
    s = html.unescape(re.sub(r"<[^>]+>", " ", str(text or "")))
    s = s.replace("\xa0", " ").replace("&nbsp", " ")
    return re.sub(r"\s+", " ", s).strip()


def _make_slide(path: Path, title: str, body: str, badge: str, idx: int, total: int, source_line: str = "") -> None:
    title = _clean_display(title)
    body = _clean_display(body)
    badge = _clean_display(badge)
    source_line = _clean_display(source_line)

    w, h = 1280, 720
    palettes = [
        ((10, 14, 24), (37, 99, 235), (14, 30, 62)),     # electric blue
        ((16, 12, 24), (168, 85, 247), (44, 18, 68)),    # violet
        ((10, 18, 22), (20, 184, 166), (12, 48, 46)),    # teal
        ((20, 12, 16), (239, 68, 68), (58, 16, 22)),     # crimson alert
        ((18, 15, 10), (245, 158, 11), (56, 38, 12)),    # amber
    ]
    bg_dark, accent, glow = palettes[idx % len(palettes)]

    img = Image.new("RGB", (w, h), bg_dark)
    draw = ImageDraw.Draw(img)

    # Diagonal ambient glow stripes for visual depth (no flat dead black slide)
    for step in range(0, 420, 28):
        alpha_blend = max(0.0, 1.0 - step / 420.0) * 0.45
        c = tuple(int(bg_dark[i] + (glow[i] - bg_dark[i]) * alpha_blend) for i in range(3))
        draw.ellipse([w - 480 + step // 2, -160 + step // 2, w + 180 - step // 2, 520 - step // 2], fill=c)

    # Accent vertical bar + clean dark card container
    draw.rectangle([0, 0, w, 6], fill=accent)
    draw.rounded_rectangle([68, 66, w - 68, h - 82], radius=18, fill=(14, 16, 22), outline=(48, 52, 66), width=2)
    draw.rectangle([68, 108, 76, h - 124], fill=accent)

    f_wm = _load_font(170)
    f_badge = _load_font(20)
    f_title = _load_font(48)
    f_body = _load_font(29)
    f_foot = _load_font(18)

    # Watermark chapter index on right
    draw.text((w - 290, 96), f"0{idx + 1}", fill=(26, 30, 40), font=f_wm)

    # Badge pill
    badge_up = badge.upper()
    bw = max(150, len(badge_up) * 14 + 36)
    draw.rounded_rectangle([112, 108, 112 + bw, 148], radius=8, fill=accent)
    draw.text((130, 116), badge_up, fill=(255, 255, 255), font=f_badge)

    # Headline (bold, crisp, wrapped)
    y = 186
    for ln in textwrap.wrap(title, width=32)[:2]:
        draw.text((112, y), ln, fill=(250, 250, 252), font=f_title)
        y += 62

    y += 12
    draw.line([112, y, w - 112, y], fill=accent, width=3)
    y += 30

    # Body bullets / clean sentences
    for ln in textwrap.wrap(body, width=54)[:6]:
        draw.text((112, y), ln, fill=(208, 214, 226), font=f_body)
        y += 44

    if source_line:
        draw.text((112, h - 124), f"VERIFIED SOURCES: {source_line[:75]}", fill=(138, 148, 168), font=f_foot)

    # Bottom progress bar + chapter indicator
    prog_w = int(((idx + 1) / max(1, total)) * (w - 136))
    draw.rectangle([68, h - 50, w - 68, h - 42], fill=(32, 36, 46))
    draw.rectangle([68, h - 50, 68 + prog_w, h - 42], fill=accent)
    draw.text((68, h - 34), f"SIDEHUSTLE 2027 BRIEFING  •  CHAPTER {idx + 1} OF {total}", fill=(130, 138, 155), font=f_foot)

    img.save(path, "PNG")


def _generate_longform_demo() -> dict:
    print("\n=== GENERATING 1 DEMO LONG-FORM VIDEO (16:9) ===", flush=True)
    # Build dossier using verified urgent news + Wikipedia context
    urgent_items = []
    un_path = LOGS_DIR / "urgent_news_queue.json"
    if un_path.exists():
        try:
            loaded = json.loads(un_path.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                urgent_items = loaded[:4]
        except Exception:
            pass

    extra_sources = [
        {
            "source_name": ",".join(u.get("corroborating_sources") or ["world_news"]),
            "source_tier": "established_news",
            "title": str(u.get("title") or ""),
            "url": str((u.get("urls") or [""])[0]),
            "summary": str(u.get("summary") or u.get("title") or "")[:240],
            "published_at": str(u.get("detected_at") or ""),
        }
        for u in urgent_items
    ]
    dossier = LongFormResearchAgent().build_research_dossier(
        topic="Major World Developments & Trade Shifts 2027",
        fetch_external=False,
        extra_sources=extra_sources,
        persist=True,
    )

    claims = dossier.get("claims") or []
    slides_spec = [
        (
            "opening hook",
            "What Happened in the World Right Now (2027 Briefing)",
            "Verified multi-source roundup built directly from SideHustle's corroborated urgent-news queue.",
        ),
    ]
    for i, clm in enumerate(claims[:4], start=1):
        slides_spec.append((
            f"verified report {i}",
            (clm.get("source") or "Corroborated Source").replace(",", " + ").title(),
            clm.get("claim") or "",
        ))
    slides_spec.append((
        "key takeaway",
        "Why These Shifts Matter Next",
        "Every headline shown was cross-verified across 2+ independent news feeds before entering this briefing. SideHustle tracks updates automatically.",
    ))

    # Synthesize narration audio per slide via Chatterbox (or safe silent pad fallback)
    lf_work = TEMP_DIR / "demo_longform"
    lf_work.mkdir(parents=True, exist_ok=True)
    seg_paths: List[Path] = []
    use_tts = True
    v_engine = None
    try:
        from src.voice.voiceover import VoiceoverEngine
        v_engine = VoiceoverEngine()
    except Exception as e:
        print(f"[LF-DEMO] Voiceover unavailable, using silent tone bed: {e}", flush=True)
        use_tts = False

    for idx, (badge, title, body) in enumerate(slides_spec):
        slide_png = lf_work / f"slide_{idx}.png"
        src_hint = "Multi-source RSS" if idx == 0 else ("Corroborated Feeds" if idx < len(slides_spec) - 1 else "SideHustle Research Agent")
        _make_slide(slide_png, title, body, badge, idx, len(slides_spec), source_line=src_hint)
        wav_path = lf_work / f"nar_{idx}.wav"
        seg_mp4 = lf_work / f"seg_{idx}.mp4"
        spoken = _clean_display(f"{title}. {body}")

        dur = 12.0
        if use_tts and v_engine is not None:
            try:
                v_engine.generate_hook_voiceover(
                    text=spoken[:260],
                    output_wav=str(wav_path),
                    voice="Natural",
                    emotion_tone="informative",
                    narration_preset="Natural",
                    topic=_clean_display(title),
                    category="news",
                )
            except Exception as te:
                print(f"[LF-DEMO] TTS failed on slide {idx} ({te}); falling back to soft audio.", flush=True)

        # Dynamic Ken Burns zoom + clean fade in/out so no slide ever feels frozen or boring
        if wav_path.exists() and wav_path.stat().st_size > 1024:
            pr = subprocess.run(
                ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(wav_path)],
                capture_output=True, text=True, timeout=10,
            )
            if pr.returncode == 0 and pr.stdout.strip():
                dur = max(5.0, float(pr.stdout.strip()) + 0.6)
            n_frames = max(24, int(round(dur * 24)))
            fade_out_st = max(0.2, round(dur - 0.35, 2))
            vf = (
                f"scale=1408:792,"
                f"zoompan=z='min(zoom+0.0007,1.08)':d={n_frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1280x720:fps=24,"
                f"fade=t=in:st=0:d=0.35,fade=t=out:st={fade_out_st}:d=0.35,format=yuv420p"
            )
            cmd = [
                "ffmpeg", "-y",
                "-i", str(slide_png),
                "-i", str(wav_path),
                "-f", "lavfi", "-i", f"aevalsrc=0.012*sin(2*PI*110*t)+0.008*sin(2*PI*165*t):d={dur}:s=44100",
                "-t", str(round(dur, 2)),
                "-vf", vf,
                "-filter_complex", "[1:a]aresample=44100,aformat=channel_layouts=stereo[v];[2:a]aformat=channel_layouts=stereo[bg];[v][bg]amix=inputs=2:duration=first:weights='1 0.35',alimiter=limit=0.84:attack=5:release=50[aout]",
                "-map", "0:v", "-map", "[aout]",
                "-c:v", "libx264", "-preset", "veryfast", "-r", "24",
                "-c:a", "aac", "-b:a", "192k",
                "-shortest",
                str(seg_mp4),
            ]
        else:
            n_frames = max(24, int(round(dur * 24)))
            fade_out_st = max(0.2, round(dur - 0.35, 2))
            vf = (
                f"scale=1408:792,"
                f"zoompan=z='min(zoom+0.0007,1.08)':d={n_frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1280x720:fps=24,"
                f"fade=t=in:st=0:d=0.35,fade=t=out:st={fade_out_st}:d=0.35,format=yuv420p"
            )
            cmd = [
                "ffmpeg", "-y",
                "-i", str(slide_png),
                "-f", "lavfi", "-i", f"aevalsrc=0.015*sin(2*PI*110*t):d={dur}:s=44100",
                "-t", str(dur),
                "-vf", vf,
                "-c:v", "libx264", "-preset", "veryfast", "-r", "24",
                "-c:a", "aac", "-b:a", "128k", "-ac", "2",
                "-shortest",
                str(seg_mp4),
            ]
        subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, timeout=120)
        seg_paths.append(seg_mp4)
        print(f"[LF-DEMO] Rendered slide {idx+1}/{len(slides_spec)} ({dur:.1f}s)", flush=True)

    concat_txt = lf_work / "concat.txt"
    concat_txt.write_text("\n".join(f"file '{sp.resolve().as_posix()}'" for sp in seg_paths), encoding="utf-8")
    out_mp4 = OUTPUT_DIR / "demo_longform_2027_briefing.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_txt), "-c", "copy", "-movflags", "+faststart", str(out_mp4)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, timeout=120,
    )
    qa = VideoQAAgent().inspect_rendered_video(
        str(out_mp4),
        expect_captions=False,
        style_profile="news_explainer",
        expected_aspect="16:9",
    )
    # Clean temp working dir
    shutil.rmtree(lf_work, ignore_errors=True)
    print(f"[LF-DEMO] DONE: {out_mp4.name} | QA={qa['verdict']} | dur={qa['metrics'].get('duration_sec')}s | size={qa['metrics'].get('size_mb')} MB", flush=True)
    return {"file": str(out_mp4), "qa": qa}


def main() -> None:
    report = {"shorts": [], "longform": None}
    for idx, (tag, query) in enumerate(DEMO_SHORT_TOPICS, start=1):
        print(f"\n=== GENERATING DEMO SHORT {idx}/3 ({tag}): '{query}' ===", flush=True)
        try:
            agent = AutoClipperAgent(
                query_or_url=query,
                target_clips=1,
                upload_after_render=False,
                relentless_goal_mode=True,
                min_virality_score=55,
            )
            res = agent.run()
            clips = res.get("created_clips") or [] if isinstance(res, dict) else []
            if clips:
                src_p = Path(clips[0]["rendered_clip"])
                if src_p.exists():
                    dest_p = OUTPUT_DIR / f"demo_short_{idx}_{tag}.mp4"
                    shutil.copy2(src_p, dest_p)
                    print(f"[SHORT-{idx}] Saved: {dest_p.name} | score={clips[0].get('virality_score')} | caps_skipped={clips[0].get('has_burned_captions')}", flush=True)
                    report["shorts"].append({"tag": tag, "file": str(dest_p), "title": clips[0].get("title"), "score": clips[0].get("virality_score")})
                else:
                    report["shorts"].append({"tag": tag, "status": "rendered_file_missing"})
            else:
                report["shorts"].append({"tag": tag, "status": "no_clip_created"})
        except Exception as e:
            logger.warning(f"Demo Short {idx} ({tag}) error: {e}")
            report["shorts"].append({"tag": tag, "status": f"error: {str(e)[:120]}"})

    try:
        report["longform"] = _generate_longform_demo()
    except Exception as e:
        logger.warning(f"Demo Long-Form error: {e}")
        report["longform"] = {"status": f"error: {str(e)[:140]}"}

    (LOGS_DIR / "demo_generation_report.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print("\n=== DEMO BATCH COMPLETE ===", flush=True)
    print(json.dumps(report, indent=2, default=str), flush=True)


if __name__ == "__main__":
    main()
