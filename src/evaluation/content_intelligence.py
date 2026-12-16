"""Balanced Content Intelligence, Independent Format Registry & Occasional Monologues.

Decouples CONTENT TOPICS from PRESENTATION FORMATS, enforces portfolio diversity,
supports occasional low-distraction thinking monologues, and evaluates 11 independent
audience-connection dimensions without forcing every video to be emotional or motivational.
"""

import json
import random
from typing import Any, Dict, List, Optional

from src.utils.logger import logger

FORMAT_REGISTRY: Dict[str, Dict[str, Any]] = {
    "short_commentary": {
        "label": "Short commentary",
        "visual_style": "clip_with_narration",
        "occasional_only": False,
    },
    "relatable_storytelling": {
        "label": "Relatable real-life storytelling",
        "visual_style": "cinema_or_ambient",
        "occasional_only": False,
    },
    "thinking_monologue": {
        "label": "Occasional long-form or extended monologue",
        "visual_style": "low_distraction_gameplay_or_ambient",
        "occasional_only": True,
        "max_recent_share": 0.15,
    },
    "movie_scene_analysis": {
        "label": "Movie scene analysis and commentary",
        "visual_style": "cinema_blur",
        "occasional_only": False,
        "requires_rights_gate": True,
    },
    "podcast_creator_moments": {
        "label": "Podcast and creator moments",
        "visual_style": "cinema_blur",
        "occasional_only": False,
    },
    "gaming_commentary": {
        "label": "Gaming commentary",
        "visual_style": "center",
        "occasional_only": False,
    },
    "educational_explainer": {
        "label": "Educational explainer",
        "visual_style": "cinema_or_diagram",
        "occasional_only": False,
    },
    "tech_internet_culture": {
        "label": "Technology and internet culture",
        "visual_style": "center",
        "occasional_only": False,
    },
    "entertainment_humor": {
        "label": "Entertainment and humorous clips",
        "visual_style": "center",
        "occasional_only": False,
    },
    "experimental_storytelling": {
        "label": "Experimental storytelling",
        "visual_style": "hybrid",
        "occasional_only": True,
        "max_recent_share": 0.20,
    },
}

DEFAULT_TOPICS: List[Dict[str, str]] = [
    {"topic": "Unexpected funny creator & gaming stream reactions", "category": "Entertainment & Gaming"},
    {"topic": "Why smart people procrastinate on meaningful goals", "category": "Human Psychology & Observations"},
    {"topic": "New AI & tech breakthroughs changing everyday work", "category": "Technology, AI & Business"},
    {"topic": "Candid podcast debates on ambition, friendships & choices", "category": "Creator & Podcast Moments"},
    {"topic": "Iconic movie character decisions & hidden lessons", "category": "Movie & Character Analysis"},
    {"topic": "Quiet everyday experiences everyone recognizes", "category": "Relatable Life Experiences"},
]


class ContentIntelligenceEngine:
    """Manages independent topic/format selection, portfolio diversity, monologues, and 11-dim scoring."""

    @staticmethod
    def list_formats() -> List[str]:
        return list(FORMAT_REGISTRY.keys())

    @staticmethod
    def select_diverse_topic_and_format(
        recent_history: Optional[List[Dict[str, Any]]] = None,
        candidate_topics: Optional[List[Dict[str, str]]] = None,
        exploration_rate: float = 0.20,
        seed: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Selects a (topic, format) pair while enforcing diversity constraints:
        - Never repeats the immediately preceding format or category when alternatives exist.
        - Keeps occasional formats (e.g. thinking_monologue) below their max_recent_share.
        - Balances proven formats with controlled exploration.
        """
        history = recent_history or []
        topics = candidate_topics or DEFAULT_TOPICS
        rng = random.Random(seed)

        last_format = history[0].get("presentation_format") if history else None
        last_cat = history[0].get("content_category") if history else None

        recent_formats = [h.get("presentation_format") for h in history[:10] if h.get("presentation_format")]
        monologue_ratio = (
            recent_formats.count("thinking_monologue") / len(recent_formats) if recent_formats else 0.0
        )

        # Pick topic avoiding immediate category repetition
        eligible_topics = [t for t in topics if t.get("category") != last_cat] or topics
        chosen_topic = rng.choice(eligible_topics)

        # Pick format independently from topic
        eligible_formats: List[str] = []
        for fmt_key, meta in FORMAT_REGISTRY.items():
            if fmt_key == last_format and len(FORMAT_REGISTRY) > 1:
                continue
            if fmt_key == "thinking_monologue" and monologue_ratio >= meta.get("max_recent_share", 0.15):
                continue
            eligible_formats.append(fmt_key)

        if not eligible_formats:
            eligible_formats = [k for k in FORMAT_REGISTRY.keys() if k != "thinking_monologue"]

        is_exploration = rng.random() < exploration_rate
        if is_exploration:
            chosen_format = rng.choice(eligible_formats)
        else:
            non_occasional = [f for f in eligible_formats if not FORMAT_REGISTRY[f].get("occasional_only")]
            chosen_format = rng.choice(non_occasional or eligible_formats)

        return {
            "topic": chosen_topic["topic"],
            "content_category": chosen_topic["category"],
            "presentation_format": chosen_format,
            "format_meta": FORMAT_REGISTRY[chosen_format],
            "is_exploration": is_exploration,
        }

    @staticmethod
    def build_thinking_monologue(
        topic: str,
        theme: str = "human_observation",
        background_visual_type: str = "licensed_gameplay",
        use_local_llm: bool = True,
    ) -> Dict[str, Any]:
        """
        Generates an occasional reflective monologue script designed for natural male narration
        over low-distraction background footage. Ends naturally without forced like/subscribe CTAs.
        """
        script = (
            f"Have you ever noticed how {topic.lower()} rarely looks dramatic while it's happening? "
            "In the moment, it just feels like an ordinary Tuesday—one small decision, one quiet hesitation. "
            "Months later, you look back and realize that ordinary moment was the actual turning point."
        )
        provider = "deterministic_fallback"

        if use_local_llm:
            try:
                from src.core.model_router import ModelRouter
                prompt = (
                    "Write a thoughtful, natural 55-85 word spoken monologue for a male narrator over calm background gameplay.\n"
                    "RULES: Conversational, grounded observation or story; NO generic motivational quotes, "
                    "NO 'like and subscribe' CTA, natural ending.\n"
                    f"Topic: {topic}\nTheme: {theme}"
                )
                raw, prov = ModelRouter().route_and_generate(
                    prompt=prompt,
                    task_complexity="research",
                    json_mode="text",
                    temperature=0.5,
                )
                if raw and len(raw.split()) >= 25:
                    script = raw.strip()
                    provider = prov
            except Exception as err:
                logger.debug(f"[ContentIntelligence] Monologue local LLM fallback used: {err}")

        return {
            "presentation_format": "thinking_monologue",
            "topic": topic,
            "theme": theme,
            "background_visual_type": background_visual_type,
            "narration_is_primary": True,
            "low_distraction_visuals": True,
            "script": script,
            "provider": provider,
        }

    @staticmethod
    def score_audience_connection(
        *,
        relatability: float = 0.0,
        emotional_connection: float = 0.0,
        curiosity: float = 0.0,
        entertainment_value: float = 0.0,
        shareability: float = 0.0,
        discussion_potential: float = 0.0,
        subscriber_conversion_potential: float = 0.0,
        audience_fit: float = 0.0,
        originality: float = 0.0,
        series_potential: float = 0.0,
        retention_potential: float = 0.0,
        rights_verified: bool = True,
        policy_compliant: bool = True,
    ) -> Dict[str, Any]:
        """
        Evaluates all 11 independent audience-connection dimensions.
        A video does NOT need to score high on every dimension (e.g. a funny gaming clip
        with high entertainment + curiosity + retention can still be strong without serious emotion).
        Mandatory copyright & policy gates remain strict blockers.
        """
        dims = {
            "relatability": float(relatability),
            "emotional_connection": float(emotional_connection),
            "curiosity": float(curiosity),
            "entertainment_value": float(entertainment_value),
            "shareability": float(shareability),
            "discussion_potential": float(discussion_potential),
            "subscriber_conversion_potential": float(subscriber_conversion_potential),
            "audience_fit": float(audience_fit),
            "originality": float(originality),
            "series_potential": float(series_potential),
            "retention_potential": float(retention_potential),
        }

        # Peak-strength + core-fit scoring: rewards standout value in ANY primary appeal dimension
        peak_appeal = max(
            dims["entertainment_value"],
            dims["emotional_connection"],
            dims["curiosity"],
            dims["relatability"],
        )
        score = round(
            (peak_appeal * 0.25)
            + (dims["retention_potential"] * 0.18)
            + (dims["audience_fit"] * 0.15)
            + (dims["originality"] * 0.15)
            + (dims["subscriber_conversion_potential"] * 0.12)
            + (dims["shareability"] * 0.05)
            + (dims["discussion_potential"] * 0.05)
            + (dims["series_potential"] * 0.05),
            1,
        )

        gate_failures: List[str] = []
        if not rights_verified:
            gate_failures.append("Rights/permissions unverified")
        if not policy_compliant:
            gate_failures.append("Platform policy compliance check failed")
        if dims["originality"] < 50.0:
            gate_failures.append(f"Originality below floor ({dims['originality']} < 50)")

        return {
            "audience_connection_score": score,
            "dimensions": dims,
            "gates_passed": len(gate_failures) == 0,
            "gate_failures": gate_failures,
        }
