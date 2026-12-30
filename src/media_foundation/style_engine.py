"""Adaptive Visual Style Engine, Audio Director Profile & B-Roll Eligibility (Stages 2-3).

Selects versioned editing style profiles dynamically based on content context,
emotion/energy, and visual source type — never forcing one rigid template.
Enforces strict asset-rights verification for B-roll (never assumes public
footage is free to reuse).
"""

from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Any, Dict, List, Optional

STYLE_ENGINE_VERSION = "style_v1.0"


@dataclass(frozen=True)
class EditingStyleProfile:
    profile_id: str
    version: str
    framing_mode: str            # 'center' | 'cinema_blur'
    caption_style: str           # 'energetic_creator' | 'clean_minimal' | 'storytelling' | 'educational'
    narration_preset: str        # 'Energetic' | 'Natural' | 'Dramatic'
    pacing_profile: str          # 'tight_dynamic' | 'measured_story' | 'balanced_dialogue'
    music_duck_factor: float     # 0.15 .. 0.30
    target_lufs: float           # -14.0 standard for Shorts
    zoom_enabled: bool
    broll_allowed: bool
    supported_signals: tuple[str, ...]


DEFAULT_STYLE_PROFILES: Dict[str, EditingStyleProfile] = {
    "creator_energetic": EditingStyleProfile(
        profile_id="creator_energetic",
        version="1.0",
        framing_mode="center",
        caption_style="energetic_creator",
        narration_preset="Energetic",
        pacing_profile="tight_dynamic",
        music_duck_factor=0.20,
        target_lufs=-14.0,
        zoom_enabled=True,
        broll_allowed=False,
        supported_signals=("gaming", "stream", "hype", "clutch", "reaction", "funny", "comedy"),
    ),
    "podcast_clean": EditingStyleProfile(
        profile_id="podcast_clean",
        version="1.0",
        framing_mode="cinema_blur",
        caption_style="clean_minimal",
        narration_preset="Natural",
        pacing_profile="balanced_dialogue",
        music_duck_factor=0.18,
        target_lufs=-14.0,
        zoom_enabled=True,
        broll_allowed=False,
        supported_signals=("podcast", "interview", "debate", "discussion", "talk"),
    ),
    "story_cinema": EditingStyleProfile(
        profile_id="story_cinema",
        version="1.0",
        framing_mode="cinema_blur",
        caption_style="storytelling",
        narration_preset="Dramatic",
        pacing_profile="measured_story",
        music_duck_factor=0.16,
        target_lufs=-14.5,
        zoom_enabled=True,
        broll_allowed=True,
        supported_signals=("cinema", "movie", "actor", "story", "emotional", "life", "psychology"),
    ),
    "news_explainer": EditingStyleProfile(
        profile_id="news_explainer",
        version="1.0",
        framing_mode="cinema_blur",
        caption_style="educational",
        narration_preset="Natural",
        pacing_profile="measured_story",
        music_duck_factor=0.15,
        target_lufs=-14.0,
        zoom_enabled=False,
        broll_allowed=True,
        supported_signals=("news", "explainer", "science", "tech", "ai", "business", "history"),
    ),
}


class AdaptiveStyleEngine:
    """Selects versioned editing profiles and validates B-roll asset rights."""

    def __init__(self, profiles: Optional[Dict[str, EditingStyleProfile]] = None):
        self.profiles = dict(profiles or DEFAULT_STYLE_PROFILES)

    def list_profiles(self) -> List[Dict[str, Any]]:
        out = []
        for p in self.profiles.values():
            d = asdict(p)
            d["supported_signals"] = list(p.supported_signals)
            out.append(d)
        return out

    def select_profile(
        self,
        *,
        query: str = "",
        title: str = "",
        emotion_tone: str = "hype",
        podcast_mode: bool = False,
        is_news: bool = False,
    ) -> Dict[str, Any]:
        """Selects the best-fit editing style profile deterministically with explainability."""
        blob = f"{query} {title} {emotion_tone}".lower()
        reason = ""
        if is_news or any(k in blob for k in ("news", "breaking", "explainer", "science", "history", "ai ", "tech")):
            chosen = self.profiles["news_explainer"]
            reason = "Matched informational/news/explainer context."
        elif emotion_tone == "emotional" or any(k in blob for k in ("cinema", "movie", "actor", "story", "emotional")):
            chosen = self.profiles["story_cinema"]
            reason = "Matched emotional/storytelling/cinema context."
        elif podcast_mode or any(k in blob for k in ("podcast", "interview", "debate", "discussion")):
            chosen = self.profiles["podcast_clean"]
            reason = "Matched dialogue/podcast/debate context."
        else:
            chosen = self.profiles["creator_energetic"]
            reason = "Default high-energy creator/gaming/reaction context."

        d = asdict(chosen)
        d["supported_signals"] = list(chosen.supported_signals)
        d["selection_reason"] = reason
        d["engine_version"] = STYLE_ENGINE_VERSION
        return d

    @staticmethod
    def check_broll_asset_eligibility(asset: Dict[str, Any]) -> Dict[str, Any]:
        """Strict rights gate: only owned, licensed, or explicitly authorized assets may be used."""
        license_status = str(asset.get("license_status") or "unknown").lower()
        allowed = license_status in ("owned", "licensed", "cc0", "authorized")
        return {
            "eligible": allowed,
            "license_status": license_status,
            "reason": "Authorized asset eligible for B-roll." if allowed else f"Blocked: license_status='{license_status}' is not authorized.",
        }
