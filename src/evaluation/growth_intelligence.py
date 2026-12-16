"""Growth Intelligence Evaluators (Features 1-6 & 8)

Integrates cleanly with the existing ViralClassifier, HighlightDetector,
ChannelStrategist, and GrowthDatabase without replacing the core pipeline:
- Feature 1: Audience Identity Scorer (0-100)
- Feature 2: Subscriber Conversion Predictor (structured JSON, labeled estimate)
- Feature 3: Hook Intelligence Upgrade (extends WPM/latency/heatmap metrics)
- Feature 4: Original Commentary Assistant (separates rights from AI originality)
- Feature 5: Series Generator (related ideas & follow-ups persisted to SQLite)
- Feature 6: Engagement Predictor (likes/comments/shares/discussion + natural question)
- Feature 8: Configurable Weighted Composite Scoring (25/20/20/20/10/5) + Gates
"""

import json
from typing import Dict, Any, List, Optional

from src.analytics.growth_db import GrowthDatabase
from src.utils.llm_client import generate_llm_response
from src.utils.logger import logger


class GrowthIntelligenceEvaluator:
    """Computes Growth Intelligence scores with SQLite caching and local-first heuristics."""

    def __init__(self, db: Optional[GrowthDatabase] = None):
        self.db = db or GrowthDatabase()

    # ------------------------------------------------------------------
    # Feature 1: Audience Identity Scorer (Local, 0-100)
    # ------------------------------------------------------------------
    @staticmethod
    def score_audience_identity(
        title: str,
        niche: str,
        topic_context: str,
        channel_niche_leaderboard: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """
        Upgrade B: Audience Intelligence.
        Predicts content pillar, intended viewer profile, audience overlap (learned from analytics),
        niche consistency, channel identity fit, and returning-viewer potential.
        Does not assume different topics always mean different audiences.
        """
        from src.analytics.channel_insights import ALL_ROUNDER_NICHES, classify_niche
        from src.analytics.growth_db import map_niche_to_pillar

        detected_niche = niche if niche in ALL_ROUNDER_NICHES else classify_niche(f"{title} {topic_context}")
        content_pillar = map_niche_to_pillar(detected_niche)
        is_core_niche = detected_niche in ALL_ROUNDER_NICHES

        niche_consistency = 85 if is_core_niche else 68
        # Cross-topic audience overlap: curiosity-driven viewers overlap across creator, tech, and gaming stories
        audience_overlap = 76
        if channel_niche_leaderboard:
            top_niches = [row.get("niche") for row in channel_niche_leaderboard[:3]]
            top_pillars = [map_niche_to_pillar(n) for n in top_niches if n]
            if detected_niche in top_niches:
                audience_overlap = 88
            elif content_pillar in top_pillars:
                audience_overlap = 84
            elif is_core_niche:
                audience_overlap = 78

        blob = f"{title} {topic_context}".lower()
        continuity_markers = ("part", "why", "how", "secret", "truth", "story", "debate", "lesson", "mistake", "react")
        topic_continuity = 82 if any(m in blob for m in continuity_markers) else 70
        follow_up_potential = 84 if any(k in blob for k in ("podcast", "interview", "story", "debate", "breakdown", "advice")) else 70
        channel_identity_fit = 86 if is_core_niche else 70
        returning_viewer_potential = round((audience_overlap * 0.55) + (follow_up_potential * 0.45), 1)

        if content_pillar == "Creator and podcast moments":
            viewer_profile = "Curiosity-driven listeners seeking candid perspectives, debates, and human stories"
        elif content_pillar == "Gaming and internet culture":
            viewer_profile = "Online culture & stream viewers drawn to high-stakes reactions and unexpected moments"
        elif content_pillar == "Tech, AI and business":
            viewer_profile = "Builders and ambitious viewers interested in AI, tech shifts, and real-world lessons"
        else:
            viewer_profile = "Broad Shorts viewers drawn to unexpected perspectives and surprising stories"

        score = round(
            (niche_consistency * 0.25)
            + (audience_overlap * 0.25)
            + (topic_continuity * 0.20)
            + (follow_up_potential * 0.15)
            + (channel_identity_fit * 0.15),
            1,
        )
        return {
            "score": min(100.0, max(0.0, score)),
            "detected_niche": detected_niche,
            "content_pillar": content_pillar,
            "intended_viewer_profile": viewer_profile,
            "niche_consistency": niche_consistency,
            "audience_overlap": audience_overlap,
            "topic_continuity": topic_continuity,
            "follow_up_potential": follow_up_potential,
            "channel_identity": channel_identity_fit,
            "channel_identity_fit": channel_identity_fit,
            "returning_viewer_potential": returning_viewer_potential,
        }

    # ------------------------------------------------------------------
    # Feature 3: Hook Intelligence Upgrade (Local, extends ViralClassifier)
    # ------------------------------------------------------------------
    @staticmethod
    def evaluate_hook_intelligence(
        eval_result: Dict[str, Any],
        hook_caption: str,
        spoken_hook: str,
        title: str,
        has_heatmap_peak: bool = False,
    ) -> Dict[str, Any]:
        """Extends WPM & heatmap metrics with first-frame, 1-3s hook, context clarity, curiosity, alignment, and opening silence."""
        latency = float(eval_result.get("first_word_latency", 0.5))
        w3_count = int(eval_result.get("first_3s_words_count", 0))
        hook_density = float(eval_result.get("hook_density_score", 60))

        # Opening silence penalty
        opening_silence_ok = latency <= 1.0
        silence_score = 95 if latency <= 0.4 else (82 if latency <= 1.0 else max(30, int(90 - latency * 25)))

        # First 1-3s hook
        first_3s_score = round((silence_score * 0.45) + (hook_density * 0.55), 1)

        # First-frame readiness (visual hook caption + immediate vocal/action onset)
        first_frame_quality = 88 if (hook_caption and len(hook_caption.strip()) >= 6 and opening_silence_ok) else 68

        # Context clarity & curiosity
        hook_blob = f"{hook_caption} {spoken_hook} {title}".lower()
        curiosity_words = ("why", "how", "wait", "secret", "nobody", "truth", "never", "actually", "would you", "?")
        curiosity_score = 88 if any(w in hook_blob for w in curiosity_words) else 70
        context_clarity = 85 if (len((spoken_hook or "").split()) >= 6 and len((hook_caption or "").split()) >= 3) else 70

        # Hook-payoff alignment
        hook_payoff_alignment = 86 if (has_heatmap_peak or eval_result.get("composite_score", 0) >= 65) else 72

        overall = round(
            (first_frame_quality * 0.15)
            + (first_3s_score * 0.25)
            + (context_clarity * 0.20)
            + (curiosity_score * 0.15)
            + (hook_payoff_alignment * 0.15)
            + (silence_score * 0.10),
            1,
        )

        # Classify hook type for dashboard leaderboard
        if "?" in hook_blob or any(w in hook_blob for w in ("why", "how", "what if")):
            hook_type = "question_curiosity"
        elif any(w in hook_blob for w in ("emotional", "grief", "cry", "heartbreak", "sacrifice", "goosebumps")):
            hook_type = "emotional_story"
        elif any(w in hook_blob for w in ("wrong", "agree", "debate", "truth", "exposed", "unpopular")):
            hook_type = "debate_contrarian"
        else:
            hook_type = "high_energy_reaction"

        return {
            "score": min(100.0, max(0.0, overall)),
            "hook_type": hook_type,
            "first_frame_quality": first_frame_quality,
            "first_3s_hook": first_3s_score,
            "context_clarity": context_clarity,
            "curiosity": curiosity_score,
            "hook_payoff_alignment": hook_payoff_alignment,
            "opening_silence_sec": round(latency, 2),
            "unnecessary_opening_silence": not opening_silence_ok,
        }

    # ------------------------------------------------------------------
    # Feature 4: Original Commentary Assistant (Rights kept separate!)
    # ------------------------------------------------------------------
    @staticmethod
    def analyze_original_commentary(
        transcript_excerpt: str,
        spoken_hook: str,
        closing_prompt: str,
        has_voiceover: bool = True,
        has_subtitles: bool = True,
        rights_verified: bool = True,
    ) -> Dict[str, Any]:
        """
        Identifies opportunities for meaningful original context/commentary without fabricating facts.
        Keeps rights_verified strictly separate from AI originality scoring.
        """
        words_count = len((transcript_excerpt or "").split())
        has_spoken_intro = bool(spoken_hook and len(spoken_hook.strip().split()) >= 5)
        has_closing_question = bool(closing_prompt and len(closing_prompt.strip().split()) >= 3)

        score = 45.0
        opportunities: List[str] = []
        if has_voiceover and has_spoken_intro:
            score += 25.0
        else:
            opportunities.append("Add a brief original spoken intro framing why this moment matters.")

        if has_closing_question:
            score += 15.0
        else:
            opportunities.append("Add a closing analytical question prompting viewer reflection.")

        if has_subtitles:
            score += 10.0

        if words_count >= 45:
            score += 5.0
        else:
            opportunities.append("Segment has minimal dialogue; add contextual explanation rather than raw re-upload.")

        needs_contribution = score < 65.0
        hybrid_suggestions = {
            "original_opening_hook": spoken_hook.strip() if has_spoken_intro else "Frame why this moment matters in 1 short sentence before the clip starts.",
            "contextual_narration": "Briefly state who is speaking and the stakes using only verified title/transcript context.",
            "meaningful_commentary": "Highlight the unexpected perspective or turning point without inventing quotes or facts.",
            "story_payoff": "Let the clip resolve the core tension naturally without forcing a fixed duration.",
            "natural_follow_up_cta": closing_prompt.strip() if has_closing_question else "Ask a genuine open question tied directly to the topic.",
        }
        return {
            "originality_score": min(100.0, score),
            "needs_original_commentary": needs_contribution,
            "commentary_opportunities": opportunities,
            "hybrid_suggestions": hybrid_suggestions,
            "rights_verified": bool(rights_verified),  # Kept strictly independent of AI originality
        }

    # ------------------------------------------------------------------
    # Features 2 & 6: Subscriber Conversion + Engagement Predictor (Cached LLM)
    # ------------------------------------------------------------------
    def predict_subscriber_and_engagement(
        self,
        title: str,
        niche: str,
        transcript_excerpt: str,
        hook_caption: str,
        has_sufficient_analytics: bool = False,
    ) -> Dict[str, Any]:
        """
        Single cached LLM evaluation returning structured JSON for Subscriber Conversion
        (Feature 2) and Engagement Prediction (Feature 6). Clearly labeled as an estimate
        until sufficient channel analytics data exists.
        """
        cache_key = self.db.make_cache_key(
            "sub_eng_v1",
            f"{niche}|{title}|{hook_caption}|{transcript_excerpt[:350]}",
        )
        cached = self.db.get_cached_eval(cache_key)
        if cached:
            cached["is_estimate"] = not has_sufficient_analytics
            return cached

        prompt = (
            "You are a YouTube Shorts retention & subscriber growth analyst.\n"
            "Evaluate this Short candidate and return ONLY a valid JSON object.\n"
            "RULES:\n"
            "- Do NOT fabricate facts, quotes, or misleading clickbait.\n"
            "- Suggest ONE natural, genuine discussion question (no 'like & subscribe' bait).\n\n"
            f"Niche: {niche}\n"
            f"Title: {title}\n"
            f"Visual Hook: {hook_caption}\n"
            f"Transcript Excerpt: {transcript_excerpt[:500]}\n\n"
            "Required JSON schema:\n"
            "{\n"
            '  "subscriber_potential": 0-100 int,\n'
            '  "audience_alignment": 0-100 int,\n'
            '  "series_potential": 0-100 int,\n'
            '  "return_viewer_potential": 0-100 int,\n'
            '  "reason_to_subscribe": "short 1-sentence reason",\n'
            '  "suggested_follow_up_topics": ["topic 1", "topic 2"],\n'
            '  "like_potential": 0-100 int,\n'
            '  "comment_potential": 0-100 int,\n'
            '  "share_potential": 0-100 int,\n'
            '  "discussion_potential": 0-100 int,\n'
            '  "natural_discussion_question": "one natural discussion question"\n'
            "}"
        )

        result: Dict[str, Any]
        try:
            raw = generate_llm_response(prompt=prompt, temperature=0.3, json_mode="object", task_complexity="routine")
            parsed = json.loads(raw)
            eng_score = round(
                (float(parsed.get("like_potential", 65)) * 0.25)
                + (float(parsed.get("comment_potential", 65)) * 0.30)
                + (float(parsed.get("share_potential", 60)) * 0.20)
                + (float(parsed.get("discussion_potential", 65)) * 0.25),
                1,
            )
            result = {
                "subscriber_potential": float(parsed.get("subscriber_potential", 65)),
                "audience_alignment": float(parsed.get("audience_alignment", 70)),
                "series_potential": float(parsed.get("series_potential", 65)),
                "return_viewer_potential": float(parsed.get("return_viewer_potential", 65)),
                "reason_to_subscribe": str(parsed.get("reason_to_subscribe", "Consistent high-value insights in this niche.")),
                "suggested_follow_up_topics": list(parsed.get("suggested_follow_up_topics", []))[:3],
                "like_potential": float(parsed.get("like_potential", 65)),
                "comment_potential": float(parsed.get("comment_potential", 65)),
                "share_potential": float(parsed.get("share_potential", 60)),
                "discussion_potential": float(parsed.get("discussion_potential", 65)),
                "engagement_score": eng_score,
                "natural_discussion_question": str(parsed.get("natural_discussion_question", "")),
                "is_estimate": not has_sufficient_analytics,
                "estimate_label": "Estimate (insufficient channel analytics)" if not has_sufficient_analytics else "Calibrated",
            }
        except Exception as e:
            logger.warning(f"Growth LLM prediction fallback used: {e}")
            result = {
                "subscriber_potential": 66.0,
                "audience_alignment": 70.0,
                "series_potential": 65.0,
                "return_viewer_potential": 64.0,
                "reason_to_subscribe": "Consistent niche storytelling and curated highlights.",
                "suggested_follow_up_topics": [f"More {niche} breakdowns"],
                "like_potential": 68.0,
                "comment_potential": 66.0,
                "share_potential": 60.0,
                "discussion_potential": 68.0,
                "engagement_score": 65.8,
                "natural_discussion_question": "What is your take on this moment?",
                "is_estimate": True,
                "estimate_label": "Estimate (heuristic fallback)",
            }

        self.db.set_cached_eval(cache_key, "sub_eng_v1", result)
        return result

    # ------------------------------------------------------------------
    # Upgrade A: Growth Score v2 (7 weighted metrics + 4 mandatory gates)
    # ------------------------------------------------------------------
    def compute_growth_composite_score(
        self,
        viral_score: float,
        retention_score: float,
        audience_identity_score: float,
        subscriber_score: float,
        engagement_score: float,
        series_score: float,
        rights_verified: bool = True,
        originality_score: float = 100.0,
        is_duplicate: bool = False,
        permissions_ok: bool = True,
        policy_compliant: bool = True,
        min_originality: float = 55.0,
    ) -> Dict[str, Any]:
        w = self.db.get_weights()
        aud_w = w.get("audience_fit", w.get("audience_identity", 0.15))
        orig_w = w.get("originality", 0.15)
        composite = (
            (viral_score * w["viral"])
            + (retention_score * w["retention"])
            + (audience_identity_score * aud_w)
            + (subscriber_score * w["subscriber"])
            + (originality_score * orig_w)
            + (engagement_score * w["engagement"])
            + (series_score * w["series"])
        )
        composite = round(min(100.0, max(0.0, composite)), 1)

        # Mandatory independent gates — high viral score NEVER overrides failed gates
        gate_failures: List[str] = []
        if not rights_verified:
            gate_failures.append("Unverified usage rights")
        if is_duplicate:
            gate_failures.append("Duplicate content detected")
        if not permissions_ok:
            gate_failures.append("Usage permissions check failed")
        if not policy_compliant:
            gate_failures.append("Policy compliance check failed")
        if originality_score < min_originality:
            gate_failures.append(f"Insufficient original contribution ({originality_score:.0f} < {min_originality:.0f})")

        return {
            "composite_score": composite,
            "weights_used": w,
            "eligible_for_publish": len(gate_failures) == 0,
            "gate_failures": gate_failures,
        }


class SeriesGenerator:
    """Feature 5: Generates and persists follow-up series ideas for strong performers."""

    def __init__(self, db: Optional[GrowthDatabase] = None):
        self.db = db or GrowthDatabase()

    def generate_for_winner(self, video: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        vid = video.get("id")
        if not vid or self.db.has_series_ideas(vid):
            return None

        title = video.get("title", "")
        niche = video.get("niche", "General & Viral")
        views = video.get("views", 0)
        prompt = (
            "You are a YouTube Shorts series producer.\n"
            f"A Short performed well: Title='{title}', Niche='{niche}', Views={views}.\n"
            "Identify why it performed well, generate 3 related follow-up ideas, 2 potential follow-up clips, and a recurring series opportunity.\n"
            "Do NOT fabricate quotes or clickbait.\n"
            "Output ONLY JSON:\n"
            "{\n"
            '  "topic": "core topic",\n'
            '  "why_performed_well": "concise reason it resonated",\n'
            '  "recurring_opportunity": "recurring series format name or angle",\n'
            '  "series_consistency": 0-100 int,\n'
            '  "ideas": ["idea 1", "idea 2", "idea 3"],\n'
            '  "follow_up_clips": ["clip angle 1", "clip angle 2"]\n'
            "}"
        )
        try:
            raw = generate_llm_response(prompt=prompt, temperature=0.5, json_mode="object", task_complexity="routine")
            parsed = json.loads(raw)
            topic = str(parsed.get("topic", title[:45]))
            why_well = str(parsed.get("why_performed_well", "Strong opening curiosity and clear human payoff."))
            recurring = str(parsed.get("recurring_opportunity", f"Weekly {niche} Unexpected Perspectives"))
            consistency = float(parsed.get("series_consistency", 80))
            ideas = [str(x) for x in parsed.get("ideas", [])][:3]
            follow_ups = [str(x) for x in parsed.get("follow_up_clips", [])][:3]
        except Exception as e:
            logger.debug(f"SeriesGenerator heuristic fallback for {vid}: {e}")
            topic = title[:45]
            why_well = "Strong opening curiosity and clear payoff."
            recurring = f"Recurring {niche} Spotlight"
            consistency = 75.0
            ideas = [
                f"Part 2: Deeper perspective on {topic}",
                f"Counter-argument & debate on {niche}",
                f"Key lesson viewers missed in {topic}",
            ]
            follow_ups = [f"Follow-up reaction in {niche}"]

        self.db.save_series_ideas(
            vid, niche, topic, consistency, ideas, follow_ups,
            why_performed_well=why_well, recurring_opportunity=recurring
        )
        return {
            "parent_video_id": vid,
            "niche": niche,
            "topic": topic,
            "why_performed_well": why_well,
            "recurring_opportunity": recurring,
            "series_consistency": consistency,
            "ideas": ideas,
            "follow_up_clips": follow_ups,
        }
