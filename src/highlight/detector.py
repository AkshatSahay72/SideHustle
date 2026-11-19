"""Module: Attention-Seeking Highlight Detection via Gemini API

Deeply analyzes speech transcripts with timestamps to identify the single
most attention-seeking, viral 30-59 second continuous moment.
Scores candidate windows on Hook Strength, Emotional/Auditory Energy,
and Climax Payoff. Uses resilient model fallback across Gemini flash models.
"""

import json
import re
from typing import Dict, Any, Optional, List
from google import genai
from google.genai import types

from src.utils.config import GEMINI_API_KEY
from src.utils.logger import logger

ATTENTION_SEEKING_PROMPT = """You are an elite short-form video director specializing in viral YouTube Shorts and Instagram Reels (MrBeast / Hormozi retention psychology).

Your objective is to deeply analyze the following transcript with timestamps and identify the single most ENGAGING, HIGH-RETENTION 50-58 second continuous story segment with FULL BUILDUP AND CONTEXT.

### CRITICAL REQUIREMENTS FOR HIGH RETENTION:
1. THE BUILDUP-TO-EXCITEMENT RULE (MANDATORY):
   - When you identify a moment of peak excitement, blast, crash, scream, or punchline: DO NOT START THE CLIP DIRECTLY ON THE BLAST!
   - You MUST include 20-25 seconds of BUILDUP LEADING UP to the excitement (e.g. planning the stunt, driving fast, trash-talking, approaching the danger).
   - Micro-Story Arc (Strictly 50 to 58 seconds total):
     * [0s - 10s: The Hook & Setup Context] - "Wait, look what happens when we jump this...", establishing the stakes.
     * [11s - 35s: The Buildup & Escalation] - Rising tension, obstacles, speed building, screaming panic, close calls.
     * [36s - 48s: The Peak Climax / Blast / Disaster] - The explosion, insane crash, sudden betrayal, loud reaction.
     * [49s - 56s: The Hilarious Aftermath] - Streamer screaming, laughing in disbelief, punchline reaction.
2. DURATION CONSTRAINT (STRICT):
   - clip_end - clip_start MUST be between 50.0 and 58.0 seconds continuous.
   - Never output a short 20-35 second clip. Viewers need the full 50-58s buildup and payoff to stay engaged!
3. UNIQUE CATEGORIZATION:
   - Assign the clip to one of these unique viral categories:
     * POLICE_CHASE_CHAOS (Helicopter chase, 5-star wanted level, roadblocks)
     * IMPOSSIBLE_STUNT_FAIL (Skyscraper jump, bridge stunts, air flips)
     * NEXTGEN_GRAPHICS_PHYSICS (Water physics, hyper-realistic details, crazy physics bugs)
     * MISSION_FAIL_CHAOS (Accidental explosion, betrayal, high stakes heist)
     * FUNNY_BANTER_REACTION (Streamer raging, hysterical laughter, clutch escape)
4. HINGLISH & LANGUAGE CONVENTIONS:
   - If the transcript is in Hindi or mixed Indian languages: output the title, hook_caption, and description STRICTLY in trendy Roman Hinglish (English alphabet like 'Bhai ye kya kar diya', 'Gaadi thuk gayi yaar'). Never use Devanagari script for titles or captions.

You MUST output ONLY a valid JSON object matching this exact schema:
{{
  "status": "success",
  "category": "POLICE_CHASE_CHAOS | IMPOSSIBLE_STUNT_FAIL | NEXTGEN_GRAPHICS_PHYSICS | MISSION_FAIL_CHAOS | FUNNY_BANTER_REACTION",
  "clip_start": float,
  "clip_end": float,
  "hook_score": int,
  "energy_score": int,
  "virality_score": int,
  "hook_caption": "Short 3-6 word attention hook to display on screen",
  "reason": "Brief explanation of the buildup, peak excitement, and payoff in this 50-58s window",
  "title": "Viral Click-Worthy Title (under 55 chars, curiosity-driven)",
  "description": "Shorts description with 4-5 relevant tags (#GTA6 #Shorts #Gaming)"
}}

If the entire transcript is boring, flat, or lacks any continuous 50+ second story with buildup and payoff, return:
{{"status": "failed_needs_new_chunk", "reason": "No continuous 50-58s narrative with buildup and payoff found"}}

Transcript Data:
{transcript_chunk_json}"""

MODEL_CANDIDATES = [
    "gemini-3.8-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash"
]

class HighlightDetector:
    def __init__(self, api_key: Optional[str] = None):
        self.api_key = api_key or GEMINI_API_KEY
        if not self.api_key:
            raise ValueError("GEMINI_API_KEY is not set. Please set it in your .env file.")
        
        self.client = genai.Client(api_key=self.api_key)

    def detect_highlight(self, transcript_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """
        Submits transcript segments to Gemini.
        Returns parsed highlight dict or None if chunk is rejected.
        """
        # Compress segments to save tokens while keeping timestamps and text
        compact_segments = [
            {"start": s["start"], "end": s["end"], "text": s["text"]}
            for s in transcript_data.get("segments", [])
        ]
        
        transcript_chunk_json = json.dumps(compact_segments, ensure_ascii=False)
        prompt = ATTENTION_SEEKING_PROMPT.format(transcript_chunk_json=transcript_chunk_json)

        logger.info("Querying Gemini for attention-seeking viral highlight detection...")
        response = None
        last_error = None

        for model_name in MODEL_CANDIDATES:
            try:
                logger.info(f"Attempting highlight analysis with model: {model_name}...")
                response = self.client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        temperature=0.3,
                    )
                )
                if response and response.text:
                    logger.info(f"Successfully generated highlight analysis with {model_name}.")
                    break
            except Exception as e:
                logger.warning(f"Model {model_name} failed: {e}. Trying fallback model...")
                last_error = e
                continue

        if not response or not response.text:
            raise RuntimeError(f"All Gemini models failed highlight detection. Last error: {last_error}")

        raw_text = response.text.strip()
        logger.info(f"Gemini raw response: {raw_text}")

        # Strip markdown code fences if model included any
        clean_text = re.sub(r"^```json\s*", "", raw_text)
        clean_text = re.sub(r"\s*```$", "", clean_text).strip()

        parsed = json.loads(clean_text)

        if parsed.get("status") != "success":
            reason = parsed.get("reason", "No viral/engaging moments found in transcript.")
            logger.info(f"Chunk discarded by detector: status is '{parsed.get('status')}'. Reason: {reason}")
            return None

        clip_start = float(parsed["clip_start"])
        clip_end = float(parsed["clip_end"])
        duration = clip_end - clip_start
        total_available = transcript_data.get("duration", clip_end)

        # Enforce strict 50s to 58s narrative clip duration with buildup and context
        if duration < 48.0:
            logger.info(f"Clip initial duration {duration:.1f}s is under 48s. Expanding boundary backward for buildup context & forward for aftermath...")
            needed = 54.0 - duration
            # Pull backward first to capture setup context and buildup leading to the excitement
            clip_start = max(0.0, clip_start - (needed * 0.70))
            # Push forward to complete the aftermath and punchline
            clip_end = min(total_available, clip_start + 54.0)
            duration = clip_end - clip_start

            # If still near the end of the file, shift the entire 54s window back
            if duration < 46.0 and total_available >= 50.0:
                clip_end = total_available
                clip_start = max(0.0, total_available - 54.0)
                duration = clip_end - clip_start

        elif duration > 59.0:
            clip_end = clip_start + 57.0
            duration = clip_end - clip_start

        # If after adjustment, duration is STILL less than 45 seconds, reject this chunk!
        if duration < 45.0:
            logger.warning(f"Chunk cannot provide a continuous 50s clip with buildup (got {duration:.1f}s). Discarding chunk...")
            return None

        title = parsed.get("title", "GTA 6 Insane Moment!")
        if len(title) > 60:
            title = title[:57] + "..."

        description = parsed.get("description", "#GTA6 #Gaming #Shorts")
        category = parsed.get("category", "GTA6_ACTION")
        hook_score = int(parsed.get("hook_score", 8))
        energy_score = int(parsed.get("energy_score", 8))
        virality_score = int(parsed.get("virality_score", 85))
        hook_caption = parsed.get("hook_caption", title)
        reason = parsed.get("reason", "High-retention buildup, peak excitement, and payoff identified.")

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
            "virality_score": virality_score,
            "hook_caption": hook_caption,
            "reason": reason,
        }

        logger.info(
            f"Viral Highlight Detected: '{title}' [{clip_start}s -> {clip_end}s] ({duration:.1f}s) | "
            f"Category: {category} | Hook: {hook_score}/10, Virality: {virality_score}/100 | "
            f"Hook Caption: '{hook_caption}'"
        )
        return highlight_result
