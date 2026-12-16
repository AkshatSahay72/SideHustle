"""Vyro Clip Producer (Phase 4).

Reuses existing SideHustle ingestion, transcription, highlight detection, subtitle,
and rendering modules under campaign-specific brief rules with zero personal branding.
Preserves final clip + source slice under output/vyro/<campaign_id>/.
"""

import shutil
import time
from pathlib import Path
from typing import Any, Dict, Optional

from src.highlight.detector import HighlightDetector
from src.ingest.audio_scanner import AudioLoudnessScanner
from src.ingest.downloader import VideoDownloader
from src.ingest.heatmap import HeatmapExtractor
from src.render.cropper import VideoRenderer
from src.subtitles.generator import SubtitleGenerator
from src.transcribe.transcriber import Transcriber
from src.utils.config import OUTPUT_DIR, TEMP_DIR
from src.utils.logger import logger
from src.vyro.db import VyroDatabase

VYRO_OUTPUT_DIR = OUTPUT_DIR / "vyro"
VYRO_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


class VyroClipProducer:
    """Produces campaign-compliant vertical clips reusing SideHustle's local pipeline."""

    def __init__(self, db: Optional[VyroDatabase] = None):
        self.db = db or VyroDatabase()
        self._downloader: Optional[VideoDownloader] = None
        self._transcriber: Optional[Transcriber] = None
        self._detector: Optional[HighlightDetector] = None
        self._renderer: Optional[VideoRenderer] = None

    def _init_tools(self):
        if self._downloader is None:
            self._downloader = VideoDownloader()
        if self._transcriber is None:
            self._transcriber = Transcriber()
        if self._detector is None:
            self._detector = HighlightDetector()
        if self._renderer is None:
            self._renderer = VideoRenderer()

    @staticmethod
    def build_campaign_caption(campaign: Dict[str, Any], hook_title: str) -> str:
        disclosures = campaign.get("disclosures_required") or ["#ad"]
        disc_str = " ".join(str(d).strip() for d in disclosures if str(d).strip())
        reqs = campaign.get("content_requirements") or {}
        tags = reqs.get("required_hashtags") or []
        tag_str = " ".join(str(t).strip() for t in tags if str(t).strip())
        parts = [hook_title.strip(), disc_str, tag_str]
        return " ".join(p for p in parts if p).strip()

    def produce_clip_for_job(self, campaign: Dict[str, Any], job: Dict[str, Any]) -> Dict[str, Any]:
        """Runs local ingest -> transcribe -> highlight -> render -> preserve for a Vyro job."""
        t0 = time.time()
        cid = campaign["campaign_id"]
        job_id = job["job_id"]
        source_url = (job.get("source_url") or "").strip()
        if not source_url:
            urls = campaign.get("source_urls") or []
            if not urls:
                return self.db.transition_job(job_id, "FAILED", last_error="No permitted source_url in campaign brief.") or {}
            source_url = urls[0]

        self._init_tools()
        camp_dir = VYRO_OUTPUT_DIR / cid
        camp_dir.mkdir(parents=True, exist_ok=True)

        try:
            self.db.transition_job(job_id, "SOURCE_READY", source_url=source_url)
            peaks = HeatmapExtractor.extract_peaks(source_url, max_peaks=2)
            if not peaks:
                peaks = AudioLoudnessScanner.find_loudest_peaks(source_url, max_peaks=2)
            peak_ts = int(peaks[0]["start_time"]) if peaks else 60
            win_start = max(0, peak_ts - 45)

            w_info = self._downloader.download_stream_audio(source_url, max_duration_sec=120, start_sec=win_start)
            audio_wav = w_info["audio_path"]
            transcript = self._transcriber.transcribe(audio_wav)

            # Campaign-scoped brief prompt (no personal channel branding)
            brief_context = (
                f"Campaign: {campaign.get('title')} | Brand: {campaign.get('brand_name')}\n"
                f"Brief Rules: {campaign.get('brief_text', '')[:600]}\n"
                f"Do NOT include personal channel intros or unrelated branding."
            )
            highlights = self._detector.find_highlights(
                transcript_data=transcript,
                video_title=f"{campaign.get('title', 'Campaign')} | {brief_context[:160]}",
                min_score=55,
            )
            if not highlights:
                return self.db.schedule_job_retry(job_id, "No highlight met minimum quality threshold.")

            best = highlights[0]
            clip_start = max(0.0, float(best.get("start_sec", 0.0)) + win_start)
            clip_end = max(clip_start + 15.0, float(best.get("end_sec", 40.0)) + win_start)
            duration = round(clip_end - clip_start, 2)

            v_info = self._downloader.download_video_slice(source_url, start_sec=clip_start, end_sec=clip_end)
            raw_slice = v_info["video_path"]
            preserved_source = camp_dir / f"{job_id}_source.mp4"
            shutil.copy2(raw_slice, preserved_source)

            ass_path = TEMP_DIR / f"{job_id}.ass"
            SubtitleGenerator.generate_ass(
                words=transcript.get("words", []),
                output_path=ass_path,
                hook_text=best.get("hook_caption", ""),
                time_offset=float(best.get("start_sec", 0.0)),
                clip_duration=duration,
            )

            final_clip = camp_dir / f"{job_id}_final.mp4"
            self._renderer.render_vertical_short(
                raw_video_path=raw_slice,
                output_path=final_clip,
                ass_subtitle_path=ass_path,
            )

            fhash = self.db.compute_file_hash(str(final_clip))
            if self.db.is_duplicate_file_hash(fhash, exclude_job_id=job_id):
                return self.db.transition_job(job_id, "FAILED", last_error="Duplicate clip file_hash detected.") or {}

            hook_title = str(best.get("title") or campaign.get("title") or "Campaign Clip")
            caption_text = self.build_campaign_caption(campaign, hook_title)
            prod_sec = round(time.time() - t0, 2)

            self.db.transition_job(
                job_id,
                "CLIP_GENERATED",
                clip_path=str(final_clip),
                source_preserved_path=str(preserved_source),
                file_hash=fhash,
                title=hook_title,
                caption_text=caption_text,
                hook_type=str(best.get("hook_type") or "curiosity"),
                clip_duration_sec=duration,
                production_seconds=prod_sec,
            )
            return self.db.transition_job(job_id, "QUALITY_CHECKED") or {}
        except Exception as e:
            logger.error(f"[VyroProducer] Job {job_id} failed: {e}")
            return self.db.schedule_job_retry(job_id, str(e))
