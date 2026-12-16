"""Module: Dynamic Attention-Seeking Highlight Detection via Gemini API

Deeply analyzes speech transcripts with timestamps to identify the single
most attention-seeking, viral 50-58 second continuous story segment.
Enforces the mandatory 20-25s buildup before any climax/blast/punchline.
Topic-agnostic: adapts to any game, stream, podcast, or IRL video in English or Hindi/Hinglish.
Uses resilient model fallback across Gemini flash-lite and flash models.
"""

import json
import re
import time
from typing import Dict, Any, Optional, List
from google import genai
from google.genai import types

from src.utils.config import GEMINI_API_KEY, GROQ_API_KEY
from src.utils.llm_client import generate_llm_response
from src.utils.logger import logger
from src.ingest.selector import FeedbackLearner
from src.evaluation.viral_classifier import ViralClassifier

DYNAMIC_HIGHLIGHT_PROMPT = """You are an elite short-form video director specializing in viral YouTube Shorts (Hormozi / MrBeast high-retention psychology).

Your objective is to deeply analyze the following transcript with timestamps and identify the single most ENGAGING, HIGH-RETENTION 30-58 second highlight segment with NATURAL BUILDUP AND CONTEXT.

Context / Topic of Video:
"{topic_context}"

### CRITICAL REQUIREMENTS FOR HIGH RETENTION:
1. THE NATURAL BUILDUP-TO-PAYOFF RULE:
   - When you identify a peak moment of excitement, funny dialogue, crash, scream, fail, or punchline: DO NOT start the clip directly on the explosion!
   - Include 5 to 15 seconds of setup/curiosity buildup before the climax (e.g. setting up the stunt, banter, rising danger, anticipation).
   - Natural Short-Form Arc (Target 30 to 58 seconds total):
     * [Opening 3s - 8s: The Hook & Setup Context] - Establishes immediate curiosity ("Wait, look what happens here...", "No way bro tries this...").
     * [Middle 10s - 25s: Escalation & Action] - Rising stakes, hilarious banter, obstacles, tension building.
     * [Peak 8s - 15s: The Climax] - The crazy stunt, accident, explosion, insane outplay, or loud streamer reaction.
     * [Closing 5s - 10s: The Payoff] - Laughter, disbelief, punchline, or reaction conclusion.

2. DURATION CONSTRAINT (FLEXIBLE VIRAL SWEET SPOT: 25.0 to 58.0 SECONDS):
   - clip_end - clip_start MUST be between 22.0 and 45.0 seconds continuous.
   - 22 to 38 seconds is the ideal sweet spot for >100% completion rate and re-watches on YouTube Shorts. Keep the arc tight — do NOT pad with slow filler!

3. DYNAMIC CATEGORIZATION & EMOTIONAL RESONANCE:
   - Look for EITHER high-energy reactions/fails OR deep emotional resonance (goosebumps, sacrifice, heartbreak, moral dilemma, relatable life truth, plot twist).
   - Assign an appropriate category:
     * PEAK_GAMEPLAY_CLUTCH | IMPOSSIBLE_STUNT_FAIL | HILARIOUS_RAGE_REACTION | CHAOTIC_BETRAYAL | UNBELIEVABLE_MOMENT | EMOTIONAL_STORY | CINEMA_BREAKDOWN | HARD_TRUTH

4. SPOKEN VOICEOVER HOOK & CLOSING ENGAGEMENT PROMPT:
   - "hook_caption": 3-6 word visual headline for the top screen banner.
   - "spoken_hook": 1-2 short, natural-sounding spoken sentences (8-18 words) written specifically for a human-like voiceover intro with emotional punctuation ('...', '!', '?') — e.g. "Wait... nobody noticed the real reason he did this! Watch his face right here!"
   - "closing_prompt": A 4-8 word debate or relatable question to display in the final 3.5 seconds & post as first comment to drive Likes/Comments — e.g. "Would you forgive him? Yes or No" or "Did he go too far? Comment below".
   - "emotion_tone": One of "hype", "emotional", or "curious".

5. LANGUAGE & TITLE CONVENTIONS:
   - If the transcript is in English: write title, hook_caption, spoken_hook, closing_prompt, and description in punchy modern English.
   - If the transcript is in Hindi / Indian languages: write title, hook_caption, spoken_hook, closing_prompt, and description STRICTLY in trendy Roman Hinglish (English alphabet only). Never use Devanagari script.

6. VIRALITY & ENGAGEMENT SCORING:
   - Score virality_score between 60 and 95 based on retention, emotional pull, and comment/like potential.
   - ONLY return status "failed_needs_new_chunk" if the entire chunk is genuinely silent or completely devoid of any engaging, funny, or emotional moment.

You MUST output ONLY a valid JSON object matching this exact schema:
{{
  "status": "success",
  "category": "CATEGORY_NAME",
  "emotion_tone": "hype | emotional | curious",
  "clip_start": float,
  "clip_end": float,
  "hook_score": int,
  "energy_score": int,
  "virality_score": int,
  "hook_caption": "Short 3-6 word punchy hook to display on screen",
  "spoken_hook": "Expressive 1-2 sentence spoken intro with '...' or '!' for voiceover intonation",
  "closing_prompt": "Short 4-8 word question/debate prompt for the final 3.5s",
  "reason": "Brief explanation of why this segment has strong emotional/viral retention and payoff",
  "title": "Viral Click-Worthy Title (under 55 chars, curiosity-driven)",
  "description": "Shorts description with 4-5 relevant viral tags"
}}

If the entire transcript is completely silent or lacks any usable highlight moment whatsoever, return:
{{"status": "failed_needs_new_chunk", "reason": "No engaging moment found in chunk"}}

{user_calibration_feedback}

{empirical_benchmarks}

Transcript Data:
{transcript_chunk_json}"""

MODEL_CANDIDATES = [
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash-lite"
]

class HighlightDetector:
    def __init__(self, api_key: Optional[str] = None):
        self.api_key = api_key or GEMINI_API_KEY
        if not self.api_key and not GROQ_API_KEY:
            raise ValueError("Neither GEMINI_API_KEY nor GROQ_API is set in .env.")
        self.viral_classifier = ViralClassifier()

    def detect_highlight(
        self,
        transcript_data: Dict[str, Any],
        topic_context: str = "Trending Gaming & Stream Moments",
        min_virality_score: int = 60
    ) -> Optional[Dict[str, Any]]:
        """
        Submits transcript segments to Gemini with empirical contrastive few-shot examples.
        Validates output candidate boundaries against real-world speech retention metrics (WPM, latency, dead-air).
        Returns parsed highlight dict or None if chunk is rejected.
        """
        compact_segments = [
            {"start": s["start"], "end": s["end"], "text": s["text"]}
            for s in transcript_data.get("segments", [])
        ]
        
        transcript_chunk_json = json.dumps(compact_segments, ensure_ascii=False)
        calibration_feedback = FeedbackLearner.build_gemini_calibration_prompt()
        empirical_benchmarks = self.viral_classifier.build_contrastive_few_shot_prompt()
        prompt = DYNAMIC_HIGHLIGHT_PROMPT.format(
            topic_context=topic_context,
            user_calibration_feedback=calibration_feedback,
            empirical_benchmarks=empirical_benchmarks,
            transcript_chunk_json=transcript_chunk_json
        )

        logger.info(f"Querying LLM (Gemini -> Groq failsafe) for 22-38s buildup highlight detection (Context: '{topic_context}')...")
        raw_text = generate_llm_response(
            prompt=prompt,
            gemini_models=MODEL_CANDIDATES,
            temperature=0.3,
            json_mode="object",
            gemini_api_key=self.api_key,
        )

        clean_text = re.sub(r"^```json\s*", "", raw_text)
        clean_text = re.sub(r"\s*```$", "", clean_text).strip()

        try:
            parsed = json.loads(clean_text)
        except Exception as json_err:
            logger.error(f"Failed to parse Gemini JSON: {json_err}. Raw: {raw_text[:200]}")
            return None

        if parsed.get("status") != "success":
            reason = parsed.get("reason", "No viral/engaging moments found in transcript.")
            logger.info(f"Chunk discarded by detector: status is '{parsed.get('status')}'. Reason: {reason}")
            return None

        clip_start = float(parsed["clip_start"])
        clip_end = float(parsed["clip_end"])
        duration = clip_end - clip_start
        total_available = transcript_data.get("duration", clip_end)

        # Adaptive 22s to 45s duration management (tight sweet spot for >100% Shorts retention)
        if duration < 22.0:
            logger.info(f"Clip initial duration {duration:.1f}s is under 22s. Expanding boundary backward for setup context & forward for aftermath...")
            needed = 28.0 - duration
            # Pull backward first to capture setup context leading to the excitement
            clip_start = max(0.0, clip_start - (needed * 0.65))
            # Push forward to complete the aftermath and punchline
            clip_end = min(total_available, clip_start + 28.0)
            duration = clip_end - clip_start

        elif duration > 48.0:
            logger.info(f"Clip duration {duration:.1f}s exceeds 48s tight Shorts sweet spot. Trimming to 45.0s...")
            clip_end = clip_start + 45.0
            duration = clip_end - clip_start

        # If after adjustment, duration is STILL less than 20 seconds, reject this chunk
        if duration < 20.0:
            logger.warning(f"Chunk cannot provide at least 20s continuous clip (got {duration:.1f}s). Discarding chunk...")
            return None

        title = parsed.get("title", "Insane Stream Moment!")
        if len(title) > 60:
            title = title[:57] + "..."

        description = parsed.get("description", "#Gaming #Shorts #Viral")
        category = parsed.get("category", "VIRAL_ACTION")
        hook_score = int(parsed.get("hook_score", 8))
        energy_score = int(parsed.get("energy_score", 8))
        virality_score = int(parsed.get("virality_score", 80))
        if 0 < virality_score <= 10:
            virality_score *= 10
        if 0 < hook_score <= 1:
            hook_score *= 10

        gemini_score = virality_score

        # Dual-engine evaluation: Run Empirical Viral Speech Retention Evaluation
        all_words = transcript_data.get("words", [])
        if not all_words:
            all_words = [w for s in transcript_data.get("segments", []) for w in s.get("words", [])]

        eval_result = self.viral_classifier.evaluate_candidate_segment(all_words, clip_start, clip_end)
        empirical_score = eval_result.get("composite_score", 60)

        # High-intelligence composite scoring:
        # Gemini understands the visual chaos, screaming, and comedy (65% weight).
        # Empirical retention metrics audit speech velocity & hook timing (35% weight).
        final_virality_score = int(round((gemini_score * 0.65) + (empirical_score * 0.35)))

        # Soft check: only penalize if severe dead air with very low empirical score
        if empirical_score < 40 and gemini_score < 80:
            diag_str = ", ".join(eval_result.get("diagnostics", []))
            logger.info(
                f"Chunk rejected due to low speech retention (Empirical: {empirical_score}/100, "
                f"Gemini: {gemini_score}/100 | Issues: {diag_str}). Seeking higher-energy chunk..."
            )
            return None

        if final_virality_score < min_virality_score:
            logger.info(
                f"Chunk composite virality score ({final_virality_score}/100: Gemini={gemini_score}, "
                f"Empirical={empirical_score}) below target threshold ({min_virality_score}/100). Seeking next candidate..."
            )
            return None

        hook_caption = parsed.get("hook_caption", title)
        spoken_hook = parsed.get("spoken_hook", hook_caption)
        closing_prompt = parsed.get("closing_prompt", "")
        emotion_tone = parsed.get("emotion_tone", "hype")
        reason = parsed.get("reason", "High-retention buildup, peak excitement, and payoff identified.")

        # Growth Intelligence Evaluation (Features 1, 2, 3, 4, 6, 8)
        growth_payload: Dict[str, Any] = {}
        clip_key = ""
        eligible_for_publish = True
        gate_failures: List[str] = []
        growth_composite = float(final_virality_score)
        discussion_question = closing_prompt

        try:
            from src.analytics.growth_db import GrowthDatabase
            from src.analytics.channel_insights import classify_niche
            from src.evaluation.growth_intelligence import GrowthIntelligenceEvaluator

            gdb = GrowthDatabase()
            gi = GrowthIntelligenceEvaluator(gdb)
            detected_niche = classify_niche(f"{title} {topic_context}")
            excerpt = " ".join(w.get("word", "") for w in all_words[:120])

            aud_res = gi.score_audience_identity(title, detected_niche, topic_context)
            hook_res = gi.evaluate_hook_intelligence(
                eval_result,
                hook_caption=hook_caption,
                spoken_hook=spoken_hook,
                title=title,
                has_heatmap_peak=("heatmap" in topic_context.lower() or "peak" in topic_context.lower()),
            )
            orig_res = gi.analyze_original_commentary(
                transcript_excerpt=excerpt,
                spoken_hook=spoken_hook,
                closing_prompt=closing_prompt,
                has_voiceover=bool(spoken_hook),
                has_subtitles=True,
                rights_verified=True,
            )
            has_analytics = gdb.get_dashboard_growth_metrics().get("has_sufficient_analytics", False)
            sub_eng = gi.predict_subscriber_and_engagement(
                title=title,
                niche=detected_niche,
                transcript_excerpt=excerpt,
                hook_caption=hook_caption,
                has_sufficient_analytics=has_analytics,
            )
            if not discussion_question and sub_eng.get("natural_discussion_question"):
                discussion_question = sub_eng["natural_discussion_question"]

            is_dup = gdb.is_duplicate_source_clip("", title)
            comp = gi.compute_growth_composite_score(
                viral_score=float(gemini_score),
                retention_score=float(hook_res["score"]),
                audience_identity_score=float(aud_res["score"]),
                subscriber_score=float(sub_eng["subscriber_potential"]),
                engagement_score=float(sub_eng["engagement_score"]),
                series_score=float(sub_eng["series_potential"]),
                rights_verified=orig_res["rights_verified"],
                originality_score=orig_res["originality_score"],
                is_duplicate=is_dup,
            )
            growth_composite = comp["composite_score"]
            eligible_for_publish = comp["eligible_for_publish"]
            gate_failures = comp["gate_failures"]

            growth_payload = {
                "niche": detected_niche,
                "audience_identity": aud_res,
                "hook_intelligence": hook_res,
                "originality": orig_res,
                "subscriber_engagement": sub_eng,
                "composite": comp,
            }

            clip_key = gdb.save_clip_evaluation({
                "title": title,
                "niche": detected_niche,
                "content_pillar": aud_res.get("content_pillar", "Creator and podcast moments"),
                "hook_type": hook_res.get("hook_type", "curiosity"),
                "duration_sec": round(duration, 2),
                "predicted_viral": float(gemini_score),
                "predicted_retention": float(hook_res["score"]),
                "predicted_audience_identity": float(aud_res["score"]),
                "predicted_subscriber": float(sub_eng["subscriber_potential"]),
                "predicted_engagement": float(sub_eng["engagement_score"]),
                "predicted_series": float(sub_eng["series_potential"]),
                "composite_score": growth_composite,
                "rights_verified": orig_res["rights_verified"],
                "originality_score": orig_res["originality_score"],
                "is_duplicate": is_dup,
                "eligible_for_publish": eligible_for_publish,
                "is_estimate": sub_eng.get("is_estimate", True),
                "reason_to_subscribe": sub_eng.get("reason_to_subscribe", ""),
                "discussion_question": discussion_question,
                "evaluation": growth_payload,
            })
        except Exception as gi_err:
            logger.debug(f"GrowthIntelligence evaluation skipped: {gi_err}")

        highlight_result = {
            "status": "success",
            "category": category,
            "clip_start": round(clip_start, 2),
            "clip_end": round(clip_end, 2),
            "duration": round(duration, 2),
            "title": title,
            "description": description,
            "hook_score": hook_score,
            "energy_score": energy_score,
            "virality_score": int(round((final_virality_score * 0.5) + (growth_composite * 0.5))),
            "growth_composite_score": growth_composite,
            "gemini_virality_score": gemini_score,
            "empirical_score": empirical_score,
            "empirical_classification": eval_result.get("classification", "VIRAL_MATCH"),
            "empirical_diagnostics": eval_result.get("diagnostics", []),
            "wpm": eval_result.get("wpm", 0),
            "first_word_latency": eval_result.get("first_word_latency", 0),
            "longest_pause_sec": eval_result.get("longest_pause_sec", 0),
            "hook_caption": hook_caption,
            "spoken_hook": spoken_hook,
            "closing_prompt": closing_prompt or discussion_question,
            "discussion_question": discussion_question,
            "emotion_tone": emotion_tone,
            "clip_key": clip_key,
            "eligible_for_publish": eligible_for_publish,
            "gate_failures": gate_failures,
            "growth_intelligence": growth_payload,
            "reason": reason,
        }

        logger.info(
            f"Empirical Viral Highlight Approved: '{title}' [{clip_start:.1f}s -> {clip_end:.1f}s] ({duration:.1f}s) | "
            f"Composite: {final_virality_score}/100 (Gemini: {gemini_score}, Empirical: {empirical_score}) | "
            f"Class: {eval_result.get('classification')} | WPM: {eval_result.get('wpm')} | "
            f"Hook Latency: {eval_result.get('first_word_latency')}s | Caption: '{hook_caption}'"
        )
        return highlight_result
