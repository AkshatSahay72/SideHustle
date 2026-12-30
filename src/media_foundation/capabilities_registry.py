"""Reusable Capabilities & Skills Registry (Section 9).

Describes available intelligence and production capabilities with inputs, outputs,
dependencies, resource requirements, reliability, limitations, version, and validation status.
Never executes arbitrary unverified code.
"""

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class CapabilitySpec:
    name: str
    purpose: str
    inputs: List[str]
    outputs: List[str]
    dependencies: List[str]
    resource_tier: str  # light | medium | heavy
    reliability: float
    limitations: str
    version: str = "1.0"
    validation_status: str = "validated"  # validated | experimental | blocked
    module_path: str = ""
    requires_approval: bool = False


class CapabilitiesRegistry:
    """Central catalog queried dynamically by AdaptiveProductionPlanner."""

    def __init__(self):
        self._caps: Dict[str, CapabilitySpec] = {}
        self._register_defaults()

    def register(self, spec: CapabilitySpec):
        self._caps[spec.name] = spec

    def _register_defaults(self):
        defaults = [
            CapabilitySpec(
                name="transcription",
                purpose="Full-source resumable Whisper transcription with word timestamps.",
                inputs=["media_path"],
                outputs=["transcript_segments", "language_changes"],
                dependencies=["faster-whisper", "ffmpeg", "cuda"],
                resource_tier="heavy",
                reliability=0.95,
                limitations="Sequential GPU usage; chunked for long media.",
                version="1.2",
                module_path="src.transcribe.transcriber",
            ),
            CapabilitySpec(
                name="scene_detection",
                purpose="Shot/scene change detection, framing metadata, and cut-point analysis.",
                inputs=["media_path"],
                outputs=["scene_timestamps", "cuts_per_min", "composition"],
                dependencies=["ffmpeg", "ffprobe"],
                resource_tier="medium",
                reliability=0.9,
                limitations="Threshold-based scene detection; selective high-res inspection.",
                version="1.0",
                module_path="src.media_foundation.media_understanding",
            ),
            CapabilitySpec(
                name="audio_timeline",
                purpose="Timestamp-aligned RMS, dynamic range, speech rate, pauses, and vocal events.",
                inputs=["media_path", "transcript_segments"],
                outputs=["audio_features", "event_tags"],
                dependencies=["ffmpeg", "numpy"],
                resource_tier="light",
                reliability=0.94,
                limitations="Supporting evidence only; does not infer identity or emotion.",
                version="1.0",
                module_path="src.discovery.audio_timeline",
            ),
            CapabilitySpec(
                name="semantic_rag",
                purpose="Overlapping transcript chunking and semantic moment retrieval.",
                inputs=["transcript_segments", "query"],
                outputs=["ranked_chunks", "narrative_context"],
                dependencies=["ollama:nomic-embed-text|lexical_fallback"],
                resource_tier="light",
                reliability=0.91,
                limitations="Falls back to lexical similarity when Ollama is offline/Eco.",
                version="1.0",
                module_path="src.discovery.rag_indexer",
            ),
            CapabilitySpec(
                name="clip_discovery",
                purpose="13-dimension multimodal candidate discovery and IoU deduplication.",
                inputs=["source_id", "media_path", "brief"],
                outputs=["candidate_moments"],
                dependencies=["semantic_rag", "audio_timeline", "scene_detection"],
                resource_tier="medium",
                reliability=0.92,
                limitations="Requires recorded permission_basis on every source.",
                version="1.0",
                module_path="src.discovery.candidate_engine",
            ),
            CapabilitySpec(
                name="editing_intelligence",
                purpose="Context-aware Edit Decision List (EDL) creation and 9-point edit quality evaluation.",
                inputs=["candidate_moment", "audio_features", "media_understanding"],
                outputs=["edit_decision_list", "quality_report"],
                dependencies=["ffmpeg"],
                resource_tier="light",
                reliability=0.9,
                limitations="Bounded automatic revision loops to protect laptop resources.",
                version="1.0",
                module_path="src.media_foundation.editing_intelligence",
            ),
            CapabilitySpec(
                name="voice_intelligence",
                purpose="Adaptive narration profile selection and audio quality evaluation.",
                inputs=["script_text", "audience_context"],
                outputs=["voice_profile", "audio_quality_report"],
                dependencies=["chatterbox|kokoro"],
                resource_tier="heavy",
                reliability=0.89,
                limitations="Preserves current production TTS default unless validated.",
                version="1.0",
                module_path="src.media_foundation.voice_intelligence",
            ),
            CapabilitySpec(
                name="captioning",
                purpose="Word-level synchronized Hormozi-style .ass subtitle generation.",
                inputs=["final_audio_words"],
                outputs=["ass_subtitle_path"],
                dependencies=["faster-whisper"],
                resource_tier="light",
                reliability=0.95,
                limitations="Must align against final mixed narration audio.",
                version="1.1",
                module_path="src.subtitles.generator",
            ),
            CapabilitySpec(
                name="rendering",
                purpose="FFmpeg 9:16 vertical or 16:9 long-form assembly and subtitle burning.",
                inputs=["edit_decision_list", "ass_subtitle_path", "voiceover_wav"],
                outputs=["rendered_mp4"],
                dependencies=["ffmpeg"],
                resource_tier="heavy",
                reliability=0.96,
                limitations="Never modifies original source media.",
                version="1.2",
                module_path="src.render.cropper",
            ),
            CapabilitySpec(
                name="quality_evaluation",
                purpose="Pre-publish technical, narrative, and compliance verification gate.",
                inputs=["rendered_mp4", "edit_decision_list"],
                outputs=["quality_report"],
                dependencies=["ffprobe"],
                resource_tier="light",
                reliability=0.93,
                limitations="Flags borderline outputs for human review.",
                version="1.0",
                module_path="src.media_foundation.editing_intelligence",
            ),
            CapabilitySpec(
                name="publishing",
                purpose="Unified channel-coordinated publishing with content_origin attribution.",
                inputs=["rendered_mp4", "metadata", "content_origin"],
                outputs=["youtube_video_id", "published_url"],
                dependencies=["youtube_data_api", "publishing_coordinator"],
                resource_tier="light",
                reliability=0.95,
                limitations="Respects daily/weekly caps, spacing, and channel protection.",
                version="2.0",
                module_path="src.core.publishing_coordinator",
                requires_approval=False,
            ),
        ]
        for spec in defaults:
            self.register(spec)

    def get(self, name: str) -> Optional[CapabilitySpec]:
        return self._caps.get(name)

    def list_capabilities(self, resource_tier: Optional[str] = None) -> List[Dict[str, Any]]:
        items = list(self._caps.values())
        if resource_tier:
            items = [c for c in items if c.resource_tier == resource_tier]
        return [asdict(c) for c in items]

    def select_for_format(self, content_format: str = "shorts", needs_voiceover: bool = True) -> List[Dict[str, Any]]:
        order = [
            "transcription",
            "audio_timeline",
            "scene_detection",
            "semantic_rag",
            "clip_discovery",
            "editing_intelligence",
        ]
        if needs_voiceover:
            order.append("voice_intelligence")
        order.extend(["captioning", "rendering", "quality_evaluation", "publishing"])
        out = []
        for name in order:
            spec = self.get(name)
            if spec and spec.validation_status == "validated":
                out.append(asdict(spec))
        return out
