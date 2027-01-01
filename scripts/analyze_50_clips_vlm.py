"""Resumable Deep Local VLM Visual Analysis for 50 Real YouTube Shorts.

Zero cloud vision APIs — uses local FFmpeg, PIL/NumPy, and Ollama `moondream:latest`
(`keep_alive: 0` so VRAM always releases immediately).
- Saves incrementally to `logs/vlm_50_clips_analysis.json` after EVERY clip.
- Deletes downloaded temp `.mp4` and `.jpg` files immediately after scanning.
- Generates `docs/audits/2027-01-01/VLM_50_CLIPS_DEEP_VISUAL_REPORT.md` on completion.
"""

from __future__ import annotations

import base64
import json
import re
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import requests
from PIL import Image

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from src.core.model_router import OLLAMA_BASE_URL
from src.utils.config import LOGS_DIR, TEMP_DIR

CORPUS_FILE = LOGS_DIR / "viral_benchmark_corpus.json"
OUT_JSON = LOGS_DIR / "vlm_50_clips_analysis.json"
OUT_REPORT = ROOT_DIR / "docs" / "audits" / "2027-01-01" / "VLM_50_CLIPS_DEEP_VISUAL_REPORT.md"
WORK_DIR = TEMP_DIR / "vlm_batch"
MODEL_NAME = "moondream:latest"


def _load_results() -> List[Dict[str, Any]]:
    if OUT_JSON.exists():
        try:
            d = json.loads(OUT_JSON.read_text(encoding="utf-8"))
            if isinstance(d, list):
                return d
        except Exception:
            pass
    return []


def _save_results(rows: List[Dict[str, Any]]) -> None:
    OUT_JSON.write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")


def _download_short(url: str, video_id: str) -> Optional[Path]:
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    out_tpl = str(WORK_DIR / f"{video_id}.%(ext)s")
    cmd = [
        sys.executable, "-m", "yt_dlp",
        "-f", "bv*[height<=720][ext=mp4]+ba[ext=m4a]/b[height<=720][ext=mp4]/b[height<=720]",
        "--merge-output-format", "mp4",
        "--no-playlist",
        "--socket-timeout", "20",
        "--retries", "2",
        "-o", out_tpl,
        url,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if res.returncode != 0:
        return None
    matches = list(WORK_DIR.glob(f"{video_id}.*"))
    mp4s = [m for m in matches if m.suffix.lower() in (".mp4", ".mkv", ".webm")]
    return mp4s[0] if mp4s else None


def _ffprobe_info(path: Path) -> Dict[str, Any]:
    pr = subprocess.run(
        ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", str(path.resolve())],
        capture_output=True, text=True, timeout=20,
    )
    if pr.returncode != 0 or not pr.stdout.strip():
        return {}
    info = json.loads(pr.stdout)
    dur = float((info.get("format") or {}).get("duration") or 0.0)
    w, h, fps = 0, 0, 0.0
    for s in info.get("streams") or []:
        if s.get("codec_type") == "video":
            w = int(s.get("width") or 0)
            h = int(s.get("height") or 0)
            rfps = str(s.get("r_frame_rate") or "0/1")
            if "/" in rfps:
                a, b = rfps.split("/", 1)
                fps = round(float(a) / max(1.0, float(b)), 2)
            break
    return {"duration_sec": round(dur, 2), "width": w, "height": h, "fps": fps}


def _ffmpeg_scene_and_audio(path: Path, dur: float) -> Dict[str, Any]:
    scenes: List[float] = []
    black_dur = 0.0
    sc = subprocess.run(
        ["ffmpeg", "-i", str(path.resolve()), "-vf", "select='gt(scene,0.30)',showinfo,blackdetect=d=0.5:pix_th=0.10", "-an", "-f", "null", "-"],
        capture_output=True, text=True, timeout=90,
    )
    stderr = sc.stderr or ""
    for m in re.finditer(r"pts_time:([0-9]+\.?[0-9]*)", stderr):
        scenes.append(round(float(m.group(1)), 2))
    for m in re.finditer(r"black_duration:\s*([0-9]+\.?[0-9]*)", stderr):
        black_dur += float(m.group(1))

    mean_db, max_db = None, None
    vd = subprocess.run(
        ["ffmpeg", "-i", str(path.resolve()), "-af", "volumedetect", "-vn", "-f", "null", "-"],
        capture_output=True, text=True, timeout=60,
    )
    mm = re.search(r"mean_volume:\s*([-\d.]+)\s*dB", vd.stderr or "")
    mx = re.search(r"max_volume:\s*([-\d.]+)\s*dB", vd.stderr or "")
    if mm:
        mean_db = float(mm.group(1))
    if mx:
        max_db = float(mx.group(1))

    cpm = round((len(scenes) / dur) * 60.0, 2) if dur > 0 else 0.0
    return {
        "scene_cuts": len(scenes),
        "cuts_per_min": cpm,
        "black_duration_sec": round(black_dur, 2),
        "mean_volume_db": mean_db,
        "max_volume_db": max_db,
    }


def _ask_vlm(frame_path: Path, prompt: str) -> str:
    b64 = base64.b64encode(frame_path.read_bytes()).decode("ascii")
    try:
        r = requests.post(
            f"{OLLAMA_BASE_URL.rstrip('/')}/api/generate",
            json={"model": MODEL_NAME, "prompt": prompt, "images": [b64], "stream": False, "keep_alive": 0},
            timeout=60,
        )
        if r.status_code == 200:
            return (r.json().get("response") or "").strip().replace("\n", " ")
    except Exception:
        pass
    return ""


def _analyze_frames(path: Path, video_id: str, dur: float) -> Dict[str, Any]:
    fractions = (0.10, 0.35, 0.65, 0.90)
    descriptions: List[Dict[str, Any]] = []
    brightness_vals: List[float] = []
    saturation_vals: List[float] = []
    caption_votes = 0
    caption_checked = 0

    for idx, frac in enumerate(fractions):
        t_sec = round(max(0.2, min(dur - 0.2, dur * frac)), 2) if dur > 0.5 else 0.2
        fp = WORK_DIR / f"{video_id}_f{idx}.jpg"
        try:
            subprocess.run(
                ["ffmpeg", "-y", "-ss", str(t_sec), "-i", str(path.resolve()), "-vframes", "1", "-q:v", "5", str(fp)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15,
            )
            if not fp.exists():
                continue
            with Image.open(fp) as im:
                rgb = np.asarray(im.convert("RGB"), dtype=np.float32)
                gray = np.asarray(im.convert("L"), dtype=np.float32)
                brightness_vals.append(float(np.mean(gray)))
                hsv = np.asarray(im.convert("HSV"), dtype=np.float32)
                saturation_vals.append(float(np.mean(hsv[:, :, 1])))

            scene_txt = _ask_vlm(fp, "Describe what is visible in this video frame in one short sentence.")
            cap_txt = ""
            if idx in (1, 2):
                cap_txt = _ask_vlm(fp, "Are there large subtitles or captions overlaid on the bottom half of this image? Answer only yes or no.")
                if cap_txt:
                    caption_checked += 1
                    low = cap_txt.lower()
                    if low.startswith("yes") or ("yes" in low[:8] and "no" not in low[:8]):
                        caption_votes += 1

            descriptions.append({"t_sec": t_sec, "description": scene_txt, "caption_check": cap_txt})
        finally:
            fp.unlink(missing_ok=True)

    return {
        "frames": descriptions,
        "avg_brightness": round(statistics.mean(brightness_vals), 1) if brightness_vals else None,
        "avg_saturation": round(statistics.mean(saturation_vals), 1) if saturation_vals else None,
        "has_burned_captions": (caption_checked > 0 and caption_votes >= 1),
        "caption_votes": f"{caption_votes}/{caption_checked}",
    }


def _write_report(results: List[Dict[str, Any]]) -> None:
    OUT_REPORT.parent.mkdir(parents=True, exist_ok=True)
    ok_rows = [r for r in results if r.get("status") == "ok"]
    viral = [r for r in ok_rows if r.get("classification") == "viral"]
    non_viral = [r for r in ok_rows if r.get("classification") != "viral"]

    def avg_str(items, key):
        vals = [float(x[key]) for x in items if isinstance(x.get(key), (int, float))]
        if not vals:
            return "n/a"
        return f"{statistics.mean(vals):.2f} (med {statistics.median(vals):.2f}, n={len(vals)})"

    v_cap = sum(1 for r in viral if r.get("has_burned_captions"))
    nv_cap = sum(1 for r in non_viral if r.get("has_burned_captions"))

    lines = [
        "# Deep Local VLM Visual Analysis — 50 YouTube Shorts",
        f"**Generated:** `{datetime.now(timezone.utc).isoformat()}` | **Model:** `{MODEL_NAME}` (local only, zero cloud vision)",
        f"**Completed:** `{len(ok_rows)}` ok / `{len(results)}` attempted (`{len(viral)}` viral, `{len(non_viral)}` non-viral)",
        "",
        "## Visual & Audio Editing Comparison (Viral vs Non-Viral)",
        "| Metric | Viral | Non-Viral |",
        "|---|---|---|",
        f"| Cuts / Min | {avg_str(viral, 'cuts_per_min')} | {avg_str(non_viral, 'cuts_per_min')} |",
        f"| Avg Brightness (0–255) | {avg_str(viral, 'avg_brightness')} | {avg_str(non_viral, 'avg_brightness')} |",
        f"| Avg Saturation (0–255) | {avg_str(viral, 'avg_saturation')} | {avg_str(non_viral, 'avg_saturation')} |",
        f"| Mean Volume (dB) | {avg_str(viral, 'mean_volume_db')} | {avg_str(non_viral, 'mean_volume_db')} |",
        f"| Max Volume (dB) | {avg_str(viral, 'max_volume_db')} | {avg_str(non_viral, 'max_volume_db')} |",
        f"| Burned-in Captions (%) | {v_cap}/{len(viral)} ({(100*v_cap/max(1,len(viral))):.1f}%) | {nv_cap}/{len(non_viral)} ({(100*nv_cap/max(1,len(non_viral))):.1f}%) |",
        "",
        "## Per-Clip Sample Observations",
    ]
    for r in ok_rows[:25]:
        descs = " | ".join(f["description"][:70] for f in (r.get("frames") or []) if f.get("description"))
        lines.append(
            f"- **[{r['classification']}]** `{r['id']}` ({r.get('cuts_per_min')} cuts/min, cap={r.get('has_burned_captions')}, "
            f"br={r.get('avg_brightness')}): {r.get('title', '')[:55]} — _{descs[:160]}_"
        )
    OUT_REPORT.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    corpus = json.loads(CORPUS_FILE.read_text(encoding="utf-8"))[:50]
    results = _load_results()
    done_ids = {r.get("id") for r in results}

    print(f"[VLM-50] Starting resumable batch: {len(done_ids)}/{len(corpus)} already done.", flush=True)
    for idx, item in enumerate(corpus, 1):
        vid = str(item.get("id") or "")
        url = str(item.get("url") or "")
        if not vid or not url or vid in done_ids:
            continue

        t0 = time.time()
        print(f"[VLM-50] ({idx}/50) Downloading & scanning {vid} ({item.get('classification')})...", flush=True)
        mp4_path: Optional[Path] = None
        try:
            mp4_path = _download_short(url, vid)
            if not mp4_path or not mp4_path.exists():
                results.append({"id": vid, "title": item.get("title", ""), "classification": item.get("classification", ""), "status": "download_failed"})
                _save_results(results)
                continue

            info = _ffprobe_info(mp4_path)
            dur = float(info.get("duration_sec") or 0.0)
            if dur < 3.0:
                results.append({"id": vid, "title": item.get("title", ""), "classification": item.get("classification", ""), "status": "invalid_duration"})
                _save_results(results)
                continue

            av = _ffmpeg_scene_and_audio(mp4_path, dur)
            vis = _analyze_frames(mp4_path, vid, dur)
            elapsed = round(time.time() - t0, 1)

            row = {
                "id": vid,
                "title": item.get("title", ""),
                "classification": item.get("classification", ""),
                "view_count": item.get("view_count"),
                "wpm": item.get("wpm"),
                "status": "ok",
                "elapsed_sec": elapsed,
                **info,
                **av,
                **vis,
            }
            results.append(row)
            _save_results(results)
            print(f"[VLM-50] ({idx}/50) DONE {vid} in {elapsed}s | cuts/min={av['cuts_per_min']} | cap={vis['has_burned_captions']} | br={vis['avg_brightness']}", flush=True)
        except Exception as e:
            results.append({"id": vid, "title": item.get("title", ""), "classification": item.get("classification", ""), "status": f"error: {str(e)[:120]}"})
            _save_results(results)
            print(f"[VLM-50] ({idx}/50) ERROR {vid}: {e}", flush=True)
        finally:
            if mp4_path and mp4_path.exists():
                mp4_path.unlink(missing_ok=True)
            # Clean any leftover partial files for this id
            for extra in WORK_DIR.glob(f"{vid}.*"):
                extra.unlink(missing_ok=True)

        # Keep report updated every 5 clips
        if idx % 5 == 0:
            _write_report(results)

    _write_report(results)
    print(f"[VLM-50] COMPLETE! Report written to {OUT_REPORT}", flush=True)


if __name__ == "__main__":
    main()
