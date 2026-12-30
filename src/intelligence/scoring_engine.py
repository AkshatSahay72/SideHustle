"""15-Dimension Format-Aware Content Scoring Engine (Phase 2).

Evaluates Shorts and Long-Form videos with distinct format-aware weights while
sharing common intelligence. Prevents strong scores in one dimension from concealing
serious weaknesses in another (explicit weakness flags & production recommendations).
"""

from typing import Any, Dict, List, Optional

DIMENSIONS = (
    "view_discovery",
    "retention",
    "engagement",
    "subscriber_conversion",
    "audience_connection",
    "storytelling",
    "emotional_intellectual_payoff",
    "hook_strength",
    "context_completeness",
    "audio_clarity_delivery",
    "visual_quality",
    "editing_potential",
    "platform_suitability",
    "originality_compliance",
    "confidence",
)

FORMAT_WEIGHTS: Dict[str, Dict[str, float]] = {
    "shorts": {
        "view_discovery": 0.10,
        "retention": 0.14,
        "engagement": 0.10,
        "subscriber_conversion": 0.12,
        "audience_connection": 0.08,
        "storytelling": 0.06,
        "emotional_intellectual_payoff": 0.07,
        "hook_strength": 0.11,
        "context_completeness": 0.06,
        "audio_clarity_delivery": 0.04,
        "visual_quality": 0.03,
        "editing_potential": 0.02,
        "platform_suitability": 0.03,
        "originality_compliance": 0.04,
    },
    "long_form": {
        "view_discovery": 0.08,
        "retention": 0.14,
        "engagement": 0.07,
        "subscriber_conversion": 0.12,
        "audience_connection": 0.10,
        "storytelling": 0.12,
        "emotional_intellectual_payoff": 0.10,
        "hook_strength": 0.07,
        "context_completeness": 0.08,
        "audio_clarity_delivery": 0.04,
        "visual_quality": 0.03,
        "editing_potential": 0.01,
        "platform_suitability": 0.01,
        "originality_compliance": 0.03,
    },
}


class MultiDimensionalScorer:
    """Format-aware 15-dimension scorer with anti-concealment weakness flags."""

    def score_candidate(
        self,
        scores: Dict[str, float],
        *,
        content_format: str = "shorts",
        custom_weights: Optional[Dict[str, float]] = None,
    ) -> Dict[str, Any]:
        fmt = "long_form" if content_format.lower() in ("long_form", "longform", "long") else "shorts"
        weights = custom_weights or FORMAT_WEIGHTS[fmt]

        norm: Dict[str, float] = {}
        for d in DIMENSIONS:
            raw = float(scores.get(d, 50.0))
            norm[d] = round(max(0.0, min(100.0, raw)), 2)

        total_w = sum(weights.values()) or 1.0
        composite = sum(norm[k] * (w / total_w) for k, w in weights.items() if k in norm)
        composite = round(max(0.0, min(100.0, composite)), 2)

        # Anti-concealment flags: never let one strong dimension hide a serious weakness
        flags: List[str] = []
        recommendations: List[str] = []
        role = "balanced_growth"

        if norm["originality_compliance"] < 60.0:
            flags.append("compliance_or_originality_risk")
            recommendations.append("Add meaningful original commentary/context or verify permissions before publishing.")
        if norm["view_discovery"] >= 70.0 and norm["context_completeness"] < 50.0:
            flags.append("high_views_poor_context")
            recommendations.append("Expand opening context so viewers understand who/what/why before the payoff.")
        if norm["engagement"] >= 70.0 and norm["subscriber_conversion"] < 45.0:
            flags.append("reach_only_low_sub_conversion")
            role = "reach_oriented"
            recommendations.append("Pair with stronger channel identity or related follow-up topic to convert subscribers.")
        if norm["subscriber_conversion"] >= 70.0 and norm["retention"] < 50.0:
            flags.append("high_sub_potential_weak_retention")
            recommendations.append("Tighten pacing and remove unnecessary opening dead air to keep viewers watching.")
        if fmt == "shorts" and norm["hook_strength"] < 50.0:
            flags.append("weak_shorts_hook")
            recommendations.append("Lead with the core tension, question, or unexpected observation in the first 2 seconds.")
        if fmt == "long_form" and norm["storytelling"] < 55.0:
            flags.append("weak_longform_story_arc")
            recommendations.append("Strengthen segment transitions and payoff structure before committing to long-form edit.")

        return {
            "content_format": fmt,
            "composite_score": composite,
            "confidence": norm["confidence"],
            "dimensions": norm,
            "content_role": role,
            "weakness_flags": flags,
            "recommendations": recommendations,
            "eligible_for_auto_publish": norm["originality_compliance"] >= 60.0 and norm["context_completeness"] >= 35.0,
        }
