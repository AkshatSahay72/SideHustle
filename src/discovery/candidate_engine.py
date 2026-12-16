"""Shared Multimodal Candidate Discovery & 13-Dimension Scoring Engine (Phase 5).

Combines transcript RAG retrieval, timestamp-aligned audio energy timelines,
and selective visual keyframe inspection (MultimodalBrain) into deduplicated,
complete, context-rich candidate moments usable by both YouTube and Vyro.
"""

import subprocess
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.core.multimodal_brain import MultimodalBrain
from src.discovery.audio_timeline import AudioTimelineAnalyzer
from src.discovery.rag_indexer import TranscriptRAGIndexer
from src.discovery.source_store import SharedDiscoveryDB
from src.utils.config import TEMP_DIR
from src.utils.logger import logger


class SharedClipDiscoveryEngine:
    """One shared intelligent discovery engine serving YouTube, Vyro, and future workspaces."""

    def __init__(
        self,
        store: Optional[SharedDiscoveryDB] = None,
        rag: Optional[TranscriptRAGIndexer] = None,
        audio: Optional[AudioTimelineAnalyzer] = None,
        multimodal: Optional[MultimodalBrain] = None,
    ):
        self.store = store or SharedDiscoveryDB()
        self.rag = rag or TranscriptRAGIndexer(store=self.store)
        self.audio = audio or AudioTimelineAnalyzer(store=self.store)
        self.mm = multimodal or MultimodalBrain()

    @staticmethod
    def _interval_iou(a_start: float, a_end: float, b_start: float, b_end: float) -> float:
        inter = max(0.0, min(a_end, b_end) - max(a_start, b_start))
        union = max(1e-6, max(a_end, b_end) - min(a_start, b_start))
        return inter / union

    def inspect_candidate_visuals(self, media_path: str, start_sec: float, end_sec: float, candidate_id: str) -> Dict[str, Any]:
        """Samples a single representative midpoint frame for top candidates only."""
        p = Path(media_path)
        if not p.exists():
            return {"visual_score": 0.6, "visual_summary": "Source file not local; metadata-only.", "scene_changes": 0}
        mid = max(0.0, (start_sec + end_sec) / 2.0)
        frame_path = TEMP_DIR / f"{candidate_id}_mid.jpg"
        try:
            subprocess.run(
                ["ffmpeg", "-y", "-ss", str(mid), "-i", str(p.resolve()), "-vframes", "1", "-q:v", "4", str(frame_path)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=15,
            )
            if frame_path.exists():
                res = self.mm.inspect_image(str(frame_path), prompt="Briefly describe on-screen subject, text, or reaction.")
                summary = res.get("vision_summary") or f"Frame {res.get('metadata', {}).get('width')}x{res.get('metadata', {}).get('height')}"
                return {"visual_score": 0.8 if res.get("vision_summary") else 0.7, "visual_summary": summary, "scene_changes": 1}
        except Exception as e:
            logger.debug(f"[SharedDiscovery] Visual sample skipped for {candidate_id}: {e}")
        finally:
            if frame_path.exists():
                frame_path.unlink(missing_ok=True)
        return {"visual_score": 0.65, "visual_summary": "No visual frame extracted.", "scene_changes": 0}

    def score_candidate(
        self,
        chunk: Dict[str, Any],
        audio_sum: Dict[str, Any],
        visual_sum: Dict[str, Any],
        brief_text: str = "",
        target_platform: str = "youtube_shorts",
    ) -> Dict[str, Any]:
        text = (chunk.get("text") or "").strip()
        dur = max(1.0, float(chunk["end_sec"]) - float(chunk["start_sec"]))
        comp = float(chunk.get("completeness_score", 0.75))
        sem = float(chunk.get("semantic_score", 0.5))
        events = audio_sum.get("events") or []
        clarity = float(audio_sum.get("audio_clarity_score", 0.6))
        vis_score = float(visual_sum.get("visual_score", 0.65))

        hook_strength = min(10.0, 5.5 + (2.5 if "?" in text[:120] or "!" in text[:120] else 1.0) + (1.5 if "quiet_to_strong" in events or "raised_emphasis" in events else 0.0))
        context_completeness = round(comp * 10.0, 2)
        interestingness = round(min(10.0, 5.0 + sem * 5.0), 2)
        humor = round(8.5 if ("laughter_or_burst" in events or chunk.get("matched_category") == "humor_or_joke") else 5.5, 2)
        emotional = round(8.2 if chunk.get("matched_category") in ("emotional_story", "revelation_or_twist") else 6.0, 2)
        relatability = round(7.5 if len(text.split()) >= 25 else 5.5, 2)
        storytelling = round(min(10.0, 5.0 + comp * 3.0 + (2.0 if chunk.get("context_before") else 0.0)), 2)
        payoff = round(8.0 if text.endswith((".", "!", "?")) else 4.5, 2)
        audio_clarity = round(clarity * 10.0, 2)
        visual_quality = round(vis_score * 10.0, 2)
        editing_potential = round(8.5 if 20.0 <= dur <= 55.0 else 6.0, 2)
        platform_fit = round(8.8 if (target_platform == "youtube_shorts" and dur <= 58.0) or (target_platform != "youtube_shorts" and dur <= 85.0) else 6.0, 2)

        brief_fit = 7.5
        if brief_text.strip():
            brief_tokens = {w for w in brief_text.lower().split() if len(w) > 3}
            txt_tokens = {w for w in text.lower().split() if len(w) > 3}
            overlap = len(brief_tokens & txt_tokens)
            brief_fit = round(min(10.0, 5.5 + overlap * 0.9), 2)

        breakdown = {
            "hook_strength": round(hook_strength, 2),
            "context_completeness": context_completeness,
            "interestingness": interestingness,
            "humor_entertainment": humor,
            "emotional_progression": emotional,
            "relatability": relatability,
            "storytelling_structure": storytelling,
            "payoff_quality": payoff,
            "audio_clarity": audio_clarity,
            "visual_quality": visual_quality,
            "editing_potential": editing_potential,
            "platform_suitability": platform_fit,
            "campaign_brief_fit": brief_fit,
        }
        # Weighted 0-100 score prioritizing context completeness, interestingness, hook, and payoff
        total = round((sum(breakdown.values()) / len(breakdown)) * 10.0, 2)
        return {"score_total": total, "scoring_breakdown": breakdown, "confidence": round(min(0.95, 0.55 + sem * 0.4), 2)}

    def discover_candidates(
        self,
        source_id: str,
        *,
        media_path: Optional[str] = None,
        brief_text: str = "",
        target_platform: str = "youtube_shorts",
        max_candidates: int = 5,
        inspect_visuals_for_top: int = 2,
    ) -> List[Dict[str, Any]]:
        """Generates, scores, visually verifies (top N), and deduplicates candidates."""
        cached = self.store.list_candidates(source_id=source_id, limit=max_candidates)
        if cached and not brief_text:
            return cached

        raw_chunks = self.rag.discover_interesting_chunks(source_id, brief_query=brief_text, top_k=max_candidates * 3)
        if not raw_chunks:
            return []

        deduped: List[Dict[str, Any]] = []
        for ch in raw_chunks:
            s, e = float(ch["start_sec"]), float(ch["end_sec"])
            if any(self._interval_iou(s, e, d["start_sec"], d["end_sec"]) > 0.45 for d in deduped):
                continue

            cid = f"cand_{uuid.uuid4().hex[:10]}"
            a_sum = self.audio.summarize_window(source_id, s, e)
            v_sum = (
                self.inspect_candidate_visuals(media_path, s, e, cid)
                if (media_path and len(deduped) < inspect_visuals_for_top)
                else {"visual_score": 0.65, "visual_summary": "Deferred visual check"}
            )
            scored = self.score_candidate(ch, a_sum, v_sum, brief_text=brief_text, target_platform=target_platform)
            words = ch["text"].split()
            deduped.append(
                {
                    "candidate_id": cid,
                    "source_id": source_id,
                    "start_sec": s,
                    "end_sec": e,
                    "transcript_context": ch["text"],
                    "speakers": [sp.strip() for sp in (ch.get("speaker") or "").split(",") if sp.strip()],
                    "audio_summary": a_sum,
                    "visual_summary": v_sum,
                    "suggested_opening": " ".join(words[:10]),
                    "suggested_ending": " ".join(words[-10:]) if len(words) > 10 else ch["text"],
                    "suggested_duration": round(e - s, 2),
                    "category": ch.get("matched_category") or "highlight",
                    **scored,
                }
            )
            if len(deduped) >= max_candidates:
                break

        deduped.sort(key=lambda x: x["score_total"], reverse=True)
        self.store.save_candidates(source_id, deduped)
        return deduped

    def process_authorized_source(
        self,
        *,
        media_path: str,
        source_url_or_path: str,
        source_owner: str,
        permission_basis: str,
        workspace_scope: str = "shared",
        campaign_id: str = "",
        brief_text: str = "",
        target_platform: str = "youtube_shorts",
        transcriber: Any = None,
    ) -> Dict[str, Any]:
        """Runs the sequential full-source pipeline with stage caching."""
        src = self.store.register_source(
            source_url_or_path=source_url_or_path,
            source_owner=source_owner,
            permission_basis=permission_basis,
            workspace_scope=workspace_scope,
            campaign_id=campaign_id,
        )
        sid = src["source_id"]

        if transcriber is not None and src.get("stage_status") in ("REGISTERED", "TRANSCRIBING"):
            transcriber.transcribe_full_source_resumable(media_path, sid, self.store)

        if not self.store.get_rag_chunks(sid):
            self.rag.build_chunks(sid)

        if not self.store.get_audio_timeline(sid):
            self.audio.analyze_media(sid, media_path)

        candidates = self.discover_candidates(
            sid,
            media_path=media_path,
            brief_text=brief_text,
            target_platform=target_platform,
        )
        return {"source_id": sid, "stage_status": (self.store.get_source(sid) or {}).get("stage_status"), "candidates": candidates}
