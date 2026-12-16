"""Module: Finetuned Video Selector & Feedback Learner

Learns directly from historical user ratings (ratings.json and RATING_SHEET.md)
to intelligently evaluate, rank, and filter candidate streams BEFORE downloading.
Ensures zero wasted downloads on boring walkthrough intros, clickbait titles, or non-game cutscenes.
"""

import os
import re
import json
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple

from src.utils.config import OUTPUT_DIR, GEMINI_API_KEY
from src.utils.logger import logger

RATINGS_FILE = OUTPUT_DIR / "review_batch" / "ratings.json"

# Explicit penalty keywords derived from user feedback
NEGATIVE_TITLE_PATTERNS = [
    r"\bintro\b",
    r"\bwalkthrough\s*(part\s*1|episode\s*1|ep\s*1|\#1)\b",
    r"\bpart\s*1\s*intro\b",
    r"\bbeginning\b",
    r"\btutorial\b",
    r"\bcutscenes?\b",
    r"\bfull\s*movie\b",
    r"\bgameplay\s*movie\b",
    r"\binstallation\b",
    r"\bsetup\s*guide\b",
    r"\bhow\s*to\s*download\b",
    r"\bbenchmark\b",
    r"\bgraphics\s*comparison\b",
    r"\breview\b",
    r"\bfirst\s*look\b"
]

# High-retention viral keywords favored by viewers and user ratings
POSITIVE_TITLE_PATTERNS = [
    r"\bfunny\b",
    r"\bfunniest\b",
    r"\bchaos\b",
    r"\bchase\b",
    r"\bpolice\b",
    r"\bclutch\b",
    r"\brage\b",
    r"\bstunt\b",
    r"\bfails?\b",
    r"\bmoments?\b",
    r"\binsane\b",
    r"\bhilarious\b",
    r"\blive\s*stream\b",
    r"\blivestream\b",
    r"\bhighlights?\b",
    r"\bblast\b",
    r"\bexplosion\b",
    r"\bescape\b"
]

class FeedbackLearner:
    """Extracts qualitative and quantitative rules from user ratings."""

    @staticmethod
    def load_feedback_data() -> List[Dict[str, Any]]:
        if not RATINGS_FILE.exists():
            return []
        try:
            with open(RATINGS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.warning(f"FeedbackLearner: Could not read ratings.json: {e}")
            return []

    @classmethod
    def get_learned_insights(cls) -> Dict[str, Any]:
        data = cls.load_feedback_data()
        if not data:
            return {
                "total_ratings": 0,
                "high_rated": [],
                "low_rated": [],
                "negative_rules": [
                    "Reject video intros, walkthrough part 1, and opening cutscenes without action.",
                    "Strictly require 50-58s duration with 20-25s buildup before excitement.",
                    "Never use Devanagari script (clean Roman Hinglish or English only)."
                ],
                "positive_rules": [
                    "High-energy gameplay, police chases, hilarious banter, and screaming reactions.",
                    "Micro-story arc: setup -> rising tension -> climax -> punchline/laughter."
                ]
            }

        high_rated = [c for c in data if (c.get("user_rating") or 0) >= 7]
        low_rated = [c for c in data if c.get("user_rating") is not None and c.get("user_rating") <= 5]

        negative_notes = []
        positive_notes = []

        for c in low_rated:
            fb = c.get("user_feedback", "")
            if fb:
                negative_notes.append(f"Rated {c.get('user_rating')}/10: {fb} (Title: '{c.get('title')}')")

        for c in high_rated:
            fb = c.get("user_feedback", "")
            positive_notes.append(f"Rated {c.get('user_rating')}/10: {fb or 'High engagement'} (Title: '{c.get('title')}')")

        return {
            "total_ratings": len([c for c in data if c.get("user_rating") is not None]),
            "high_rated": high_rated,
            "low_rated": low_rated,
            "negative_notes": negative_notes,
            "positive_notes": positive_notes
        }

    @classmethod
    def build_gemini_calibration_prompt(cls) -> str:
        """Constructs a few-shot / feedback calibration section for the Gemini detector prompt."""
        insights = cls.get_learned_insights()
        lines = [
            "### USER CALIBRATION & LEARNED PREFERENCES (FROM PREVIOUS RATINGS):",
            "1. DURATION & BUILDUP (CRITICAL):",
            "   - The user repeatedly rejected clips under 45s as 'too short' or 'sudden things with no buildup'.",
            "   - Every clip MUST be 50 to 58 seconds continuous with 20-25 seconds of clear buildup and tension leading into the peak moment.",
            "2. EXCITEMENT PLACEMENT:",
            "   - When an explosion, crash, clutch, or scream happens, DO NOT start the clip directly on it! Start 20-25s BEFORE it so the audience has context on what is happening.",
            "3. NO BORING INTROS OR CUTSCENES:",
            "   - The user rated non-gameplay cutscenes 2/10 ('no game related'). Discard any segment that is just talking over menus, loading screens, or slow cutscenes.",
            "4. NO DEVANAGARI SCRIPT:",
            "   - User gave 4/10 to captions with Devanagari Hindi. Titles and hook captions MUST be in clean Roman Hinglish (English alphabet) or English."
        ]

        if insights.get("negative_notes"):
            lines.append("Negative Feedback History (AVOID THESE MISTAKES):")
            for n in insights["negative_notes"][:5]:
                lines.append(f"  - {n}")

        if insights.get("positive_notes"):
            lines.append("Positive Feedback History (REPLICATE THESE QUALITIES):")
            for p in insights["positive_notes"][:5]:
                lines.append(f"  - {p}")

        return "\n".join(lines)


class FinetunedVideoSelector:
    """
    Intelligently ranks, scores, and filters candidate YouTube videos discovered by yt-dlp.
    Prevents downloading junk, walkthrough intros, or fake videos.
    """

    def __init__(self, api_key: Optional[str] = None):
        self.api_key = api_key or GEMINI_API_KEY
        self.feedback = FeedbackLearner.get_learned_insights()

    def score_candidate(self, candidate: Dict[str, Any], query: str) -> Tuple[float, str]:
        """
        Computes a 0-100 quality score and reasoning for a candidate video.
        """
        title = candidate.get("title", "").strip()
        title_lower = title.lower()
        uploader = candidate.get("uploader", "").lower()
        duration = candidate.get("duration", 0)
        views = candidate.get("view_count", 0)

        score = 50.0
        reasons = []

        # 1. Negative Filter: Walkthrough Part 1 / Intro / Cutscenes
        for pat in NEGATIVE_TITLE_PATTERNS:
            if re.search(pat, title_lower):
                score -= 45.0
                reasons.append(f"Penalized for intro/walkthrough keyword '{pat}'")
                break

        # 2. Positive Filter: Viral, Funny, Chaos, Chase, Rage keywords
        positive_matches = 0
        for pat in POSITIVE_TITLE_PATTERNS:
            if re.search(pat, title_lower):
                positive_matches += 1

        if positive_matches > 0:
            boost = min(30.0, positive_matches * 10.0)
            score += boost
            reasons.append(f"Boosted (+{boost:.0f}) for viral action keywords ({positive_matches} match)")

        # 2b. Live Stream Boost: Favor running or recently active livestreams with real streamer chat & reactions
        live_status = candidate.get("live_status")
        if live_status in ["is_live", "was_live"] or "live" in title_lower or "livestream" in title_lower or "stream" in title_lower:
            score += 20.0
            reasons.append(f"Boosted (+20): Active/recent live stream ({live_status or 'stream'})")

        # 3. Game specific fidelity:
        query_lower = query.lower()
        if "gta 6" in query_lower or "gta vi" in query_lower:
            # Check if this is explicitly GTA 5 labeled as GTA 6 clickbait
            if ("gta 5" in title_lower or "gta v" in title_lower) and not ("gta 6" in title_lower or "gta vi" in title_lower):
                score -= 30.0
                reasons.append("Penalized: GTA 5 video while user requested GTA 6")

        # 4. Streamer Channel Historical Reputation
        for high in self.feedback.get("high_rated", []):
            streamer_name = high.get("streamer", "").lower()
            if streamer_name and streamer_name in uploader:
                score += 15.0
                reasons.append(f"Boosted: Channel '{uploader}' previously rated highly ({high.get('user_rating')}/10)")
                break

        for low in self.feedback.get("low_rated", []):
            streamer_name = low.get("streamer", "").lower()
            if streamer_name and streamer_name in uploader:
                score -= 20.0
                reasons.append(f"Penalized: Channel '{uploader}' previously rated low ({low.get('user_rating')}/10)")
                break

        # 5. Duration sanity: Sweet spot is 10m - 90m (600s - 5400s)
        if duration > 0:
            if duration < 600:
                score -= 25.0
                reasons.append("Penalized: Video under 10m (likely clipped or low content pool)")
            elif 600 <= duration <= 5400:
                score += 15.0
                reasons.append(f"Boosted (+15): Ideal video/stream duration ({duration // 60}m)")
            elif duration > 12600:  # > 3.5 hours
                score -= 40.0
                reasons.append(f"Penalized (-40): Excessive duration ({duration // 3600}h) leads to slow DASH manifest parsing")

        # 6. View count bonus (scaled logarithmically)
        if views > 500000:
            score += 10.0
        elif views > 100000:
            score += 5.0

        final_score = max(0.0, min(100.0, score))
        return final_score, "; ".join(reasons) if reasons else "Standard candidate"

    def rank_and_filter(
        self,
        candidates: List[Dict[str, Any]],
        query: str,
        target_count: int = 3
    ) -> List[Dict[str, Any]]:
        """
        Ranks candidate streams using heuristic scoring and Gemini validation.
        Returns the top target_count candidates.
        """
        if not candidates:
            return []

        scored_candidates = []
        for c in candidates:
            score, reason = self.score_candidate(c, query)
            c_copy = dict(c)
            c_copy["selector_score"] = round(score, 1)
            c_copy["selector_reason"] = reason
            scored_candidates.append(c_copy)

        # Sort descending by finetuned score
        scored_candidates.sort(key=lambda x: x["selector_score"], reverse=True)

        logger.info(f"FinetunedVideoSelector ranked {len(scored_candidates)} candidates for query '{query}':")
        for i, sc in enumerate(scored_candidates[:5], 1):
            logger.info(f"  #{i} [Score: {sc['selector_score']}/100] '{sc.get('title')}' by {sc.get('uploader')} ({sc['selector_reason']})")

        # Optional: If Gemini API available and multiple high-scoring candidates exist,
        # ask Gemini to pick the single most engaging streams
        if self.api_key and len(scored_candidates) > target_count:
            try:
                top_slice = scored_candidates[:target_count * 2]
                refined = self._gemini_refine_ranking(top_slice, query)
                if refined:
                    return refined[:target_count]
            except Exception as gem_err:
                logger.warning(f"Gemini candidate ranking refinement skipped ({gem_err}). Using heuristic ranking.")

        return scored_candidates[:target_count]

    def _gemini_refine_ranking(self, candidates: List[Dict[str, Any]], query: str) -> Optional[List[Dict[str, Any]]]:
        """Uses Gemini Flash-Lite (with Groq proxy failsafe) to rank top candidates based on title virality."""
        from src.utils.llm_client import generate_llm_response

        items_desc = "\n".join([
            f"- ID: {c.get('id')} | Title: \"{c.get('title')}\" | Channel: {c.get('uploader')} | Duration: {c.get('duration', 0)//60}m"
            for c in candidates
        ])

        prompt = f"""You are an elite short-form video scout.
User search topic: "{query}"

User Preferences based on past ratings:
- REJECT: Walkthrough part 1, introductory tutorials, menu cutscenes, quiet filler.
- FAVOR: Compelling debates, emotional storytelling, funny banter, sharp insights, intense reactions, or high-stakes action.

Candidate Videos:
{items_desc}

Output ONLY a JSON array of video IDs in order from BEST to WORST for creating viral 22-45s shorts:
["id1", "id2", ...]"""

        try:
            raw_resp = generate_llm_response(
                prompt=prompt,
                gemini_models=["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"],
                temperature=0.2,
                json_mode="array",
                gemini_api_key=self.api_key,
                task_complexity="routine",
            )
            if raw_resp:
                ranked_ids = json.loads(raw_resp)
                if isinstance(ranked_ids, list):
                    id_map = {c.get("id"): c for c in candidates}
                    reordered = [id_map[v_id] for v_id in ranked_ids if v_id in id_map]
                    for c in candidates:
                        if c not in reordered:
                            reordered.append(c)
                    logger.info("Successfully refined candidate ranking via LLM.")
                    return reordered
        except Exception as e:
            logger.debug(f"LLM candidate ranking failed: {e}")
        return None

    @staticmethod
    def calculate_optimal_chunk_offset(video_info: Dict[str, Any]) -> Tuple[int, str]:
        """
        Determines the optimal sampling offset (in seconds) to capture peak action
        while avoiding streamer intro talk, sponsor segments, or opening cutscenes.
        """
        total_duration = video_info.get("duration", 0)
        title_lower = video_info.get("title", "").lower()

        if total_duration <= 600:
            return 0, "Short video; sampling from start"

        # Walkthrough or story mode: skip opening 30-40% because of tutorials & cutscenes
        if "walkthrough" in title_lower or "part 1" in title_lower or "story" in title_lower:
            start_sec = int(total_duration * 0.40)
            return start_sec, f"Walkthrough detected: sampling action from 40% ({start_sec//60}m)"

        # Live streams: streamers spend first 20-25 mins chatting with chat / setup
        if "stream" in title_lower or "live" in title_lower:
            if total_duration > 3600:
                start_sec = int(total_duration * 0.35)
                return start_sec, f"Live stream: sampling middle gaming action from 35% ({start_sec//60}m)"
            elif total_duration > 1800:
                start_sec = int(total_duration * 0.30)
                return start_sec, f"Stream: sampling from 30% ({start_sec//60}m)"

        # Standard video (>30m)
        if total_duration > 1800:
            start_sec = int(total_duration * 0.28)
            return start_sec, f"Long video: sampling from 28% ({start_sec//60}m)"
        else:
            start_sec = min(180, int(total_duration * 0.15))
            return start_sec, f"Medium video: skipping intro, sampling from {start_sec}s"
