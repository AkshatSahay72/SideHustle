"""Emotional Connection and Subscriber Growth Engine.

Modular strategy, storytelling, copyright/editorial gating, and multi-dimensional
scoring module integrated with SideHustle's existing growth intelligence pipeline.
"""

import json
import re
from typing import Any, Dict, List, Optional

from src.utils.logger import logger

EMOTIONAL_PILLAR_ALLOCATIONS: Dict[str, float] = {
    "Relatable real-life situations and emotions": 0.35,
    "Movie storytelling, character analysis and meaningful scenes": 0.25,
    "Creator and podcast moments": 0.20,
    "Gaming, internet culture, technology and experimental content": 0.20,
}

BANNED_CLICHE_PATTERNS = (
    "never give up",
    "believe in yourself",
    "hustle harder",
    "winners never quit",
    "secret psychology trick they hide",
    "99% of people don't know this",
)

COMPILATION_PATTERNS = (
    "top 10 scenes",
    "best movie clips",
    "movie compilation",
    "scene compilation",
    "best moments compilation",
    "montage",
)

MOVIE_KEYWORDS = (
    "movie",
    "cinema",
    "film",
    "character",
    "scene",
    "actor",
    "ending explained",
    "marvel",
    "batman",
    "oppenheimer",
    "interstellar",
)


class EmotionalGrowthEngine:
    """Evaluates emotional resonance, 6-part original storytelling, movie rights, and growth scores."""

    @staticmethod
    def evaluate_topic_resonance(
        topic: str,
        transcript_excerpt: str = "",
        category_hint: str = "",
    ) -> Dict[str, Any]:
        """Classifies emotional theme, pillar, target audience, and why the topic resonates."""
        blob = f"{topic} {category_hint} {transcript_excerpt[:600]}".lower()

        if any(k in blob for k in MOVIE_KEYWORDS):
            pillar = "Movie storytelling, character analysis and meaningful scenes"
            theme = "movie_character_lesson"
            why = "Uses a memorable character decision or scene to unpack a relatable human dilemma."
            audience = "Film and storytelling viewers who enjoy deeper character psychology and meaning."
        elif any(k in blob for k in ("relationship", "friend", "family", "parent", "breakup", "lonely", "heartbreak", "trust")):
            pillar = "Relatable real-life situations and emotions"
            theme = "relationships_family"
            why = "Reflects everyday interpersonal tension or loyalty viewers immediately recognize in their own lives."
            audience = "General Shorts viewers drawn to candid relationship, friendship, and family dynamics."
        elif any(k in blob for k in ("psychology", "anxiety", "burnout", "confidence", "habit", "mindset", "failure", "ambition", "struggle", "regret")):
            pillar = "Relatable real-life situations and emotions"
            theme = "human_psychology_and_growth"
            why = "Names an unspoken internal struggle around ambition, failure, or self-doubt without generic clichés."
            audience = "Young adults and builders navigating personal growth, setbacks, and career pressure."
        elif any(k in blob for k in ("podcast", "interview", "host", "guest", "debate", "creator")):
            pillar = "Creator and podcast moments"
            theme = "emotional_podcast"
            why = "Captures a genuine, unscripted perspective or turning point from a real conversation."
            audience = "Curious podcast listeners looking for candid human stories and sharp perspectives."
        else:
            pillar = "Gaming, internet culture, technology and experimental content"
            theme = "culture_tech_experimental"
            why = "Highlights a surprising human reaction, cultural shift, or tech/gaming moment worth discussing."
            audience = "Internet-native, gaming, and tech viewers who share surprising discoveries."

        return {
            "content_pillar": pillar,
            "emotional_theme": theme,
            "why_it_resonates": why,
            "target_audience": audience,
        }

    @staticmethod
    def evaluate_movie_and_rights_gate(
        title: str,
        source_title: str = "",
        commentary_text: str = "",
        has_licensed_or_original_visuals: bool = False,
        rights_verified: bool = True,
    ) -> Dict[str, Any]:
        """
        Mandatory copyright & editorial gate for movie/third-party content.
        - Blocks simple movie-scene compilations.
        - Never treats cropping, subtitles, filters, or AI narration alone as sufficient transformation.
        - Flags movie/uncertain footage for human approval (never auto-published).
        """
        blob = f"{title} {source_title}".lower()
        is_movie_content = any(k in blob for k in MOVIE_KEYWORDS)
        is_compilation = any(p in blob for p in COMPILATION_PATTERNS)

        commentary_words = len(re.findall(r"\b\w+\b", commentary_text or ""))
        has_meaningful_commentary = commentary_words >= 18

        reasons: List[str] = []
        blocked = False
        requires_human_approval = False

        if is_compilation:
            blocked = True
            reasons.append("Simple movie/scene compilations are blocked by policy.")

        if not rights_verified:
            requires_human_approval = True
            reasons.append("Source rights/licensing not verified; human approval required before publishing.")

        if is_movie_content:
            if not has_meaningful_commentary:
                blocked = True
                reasons.append(
                    "Movie content requires meaningful original commentary/analysis (cropping, subtitles, filters, or AI narration alone are insufficient)."
                )
            if not has_licensed_or_original_visuals:
                requires_human_approval = True
                reasons.append(
                    "Movie footage uses unverified third-party visuals; flagged for human editorial/copyright approval."
                )

        return {
            "is_movie_content": is_movie_content,
            "is_compilation": is_compilation,
            "has_meaningful_commentary": has_meaningful_commentary,
            "blocked": blocked,
            "requires_human_approval": requires_human_approval,
            "auto_publish_allowed": (not blocked) and (not requires_human_approval),
            "reasons": reasons,
        }

    @staticmethod
    def build_original_storytelling_outline(
        topic: str,
        context_text: str = "",
        use_local_llm: bool = True,
    ) -> Dict[str, Any]:
        """
        Builds a 6-part original narrative outline:
        1. Relatable opening hook
        2. Emotional or situational connection
        3. Meaningful story, scene, or example
        4. Original commentary or interpretation
        5. Satisfying conclusion
        6. Natural discussion prompt
        """
        outline = {
            "relatable_opening_hook": f"Most people don't realize why '{topic[:55]}' hits so close to home.",
            "emotional_connection": "It mirrors that quiet moment when effort doesn't match the outcome you expected.",
            "meaningful_story_or_example": (context_text or topic).strip()[:240],
            "original_commentary": "The real shift happens when you separate the external noise from the decision you actually control.",
            "satisfying_conclusion": "That single perspective change is why this moment stays with people long after watching.",
            "natural_discussion_prompt": "Have you ever been in a situation like this, or would you have handled it differently?",
            "provider": "deterministic_fallback",
        }

        if use_local_llm:
            try:
                from src.core.model_router import ModelRouter
                prompt = (
                    "Create a 6-part original YouTube Short storytelling outline in JSON with keys: "
                    "relatable_opening_hook, emotional_connection, meaningful_story_or_example, "
                    "original_commentary, satisfying_conclusion, natural_discussion_prompt.\n"
                    "RULES: No generic motivational quotes, no fabricated psychology statistics, no AI clichés.\n"
                    f"Topic: {topic}\nContext: {context_text[:500]}"
                )
                raw, provider = ModelRouter().route_and_generate(
                    prompt=prompt,
                    task_complexity="research",
                    json_mode="object",
                    temperature=0.4,
                )
                parsed = json.loads(raw)
                if isinstance(parsed, dict) and parsed.get("relatable_opening_hook"):
                    for k in outline:
                        if k in parsed and isinstance(parsed[k], str) and parsed[k].strip():
                            outline[k] = parsed[k].strip()
                    outline["provider"] = provider
            except Exception as err:
                logger.debug(f"[EmotionalGrowth] Local storytelling outline fallback used: {err}")

        # Strip banned generic clichés if any slipped in
        combined = " ".join(str(v) for v in outline.values()).lower()
        outline["cliche_free"] = not any(c in combined for c in BANNED_CLICHE_PATTERNS)
        return outline

    @staticmethod
    def score_emotional_growth(
        *,
        emotional_relatability: float,
        emotional_impact: float,
        shareability: float,
        comment_discussion_potential: float,
        subscriber_conversion_potential: float,
        audience_fit: float,
        originality_storytelling_quality: float,
        series_potential: float,
        view_potential: float,
        retention_potential: float,
        rights_gate: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Computes balanced Growth Score combining emotional connection, subscriber conversion,
        originality, views, and retention. High predicted views cannot override failed gates.
        """
        composite = round(
            (emotional_relatability * 0.14)
            + (emotional_impact * 0.12)
            + (shareability * 0.08)
            + (comment_discussion_potential * 0.08)
            + (subscriber_conversion_potential * 0.14)
            + (audience_fit * 0.12)
            + (originality_storytelling_quality * 0.14)
            + (series_potential * 0.04)
            + (view_potential * 0.07)
            + (retention_potential * 0.07),
            1,
        )

        gate_failures: List[str] = []
        if originality_storytelling_quality < 65.0:
            gate_failures.append(f"Originality/storytelling quality too low ({originality_storytelling_quality} < 65)")
        if audience_fit < 55.0:
            gate_failures.append(f"Audience fit too weak ({audience_fit} < 55)")
        if rights_gate:
            if rights_gate.get("blocked"):
                gate_failures.extend(rights_gate.get("reasons") or ["Blocked by copyright/editorial gate"])
            elif rights_gate.get("requires_human_approval"):
                gate_failures.append("Flagged for human approval before publishing")

        return {
            "emotional_growth_score": composite,
            "dimensions": {
                "emotional_relatability": emotional_relatability,
                "emotional_impact": emotional_impact,
                "shareability": shareability,
                "comment_discussion_potential": comment_discussion_potential,
                "subscriber_conversion_potential": subscriber_conversion_potential,
                "audience_fit": audience_fit,
                "originality_storytelling_quality": originality_storytelling_quality,
                "series_potential": series_potential,
                "view_potential": view_potential,
                "retention_potential": retention_potential,
            },
            "gates_passed": len(gate_failures) == 0,
            "gate_failures": gate_failures,
        }
