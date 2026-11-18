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

Your objective is to deeply analyze the following transcript with timestamps and identify the single most ATTENTION-SEEKING, HIGH-RETENTION 30-59 second continuous segment.

### ATTENTION-SEEKING EVALUATION CRITERIA:
1. THE 3-SECOND HOOK (0s-4s of the clip):
   - The opening MUST trigger immediate curiosity, shock, disbelief, laughter, or an open question.
   - Example hooks: "Wait what did he just do?!", "Bro you're not gonna survive this...", explosive laugh/scream, unbelievable confession, sudden disaster.
   - STRICTLY AVOID: Slow introductory chatter, streamer saying "uh guys welcome back", thanking subs, dead silence, adjusting mic.
2. AUDITORY & EMOTIONAL MOMENTUM:
   - Identify energy peaks: sudden screaming, hilarious banter, panic, betrayal, plot twist, or loud fail.
   - Pacing must feel continuous and fast without boring filler.
3. CLEAR NARRATIVE & PUNCHLINE PAYOFF:
   - The clip must tell a complete micro-story in 30-59 seconds:
     [Hook / Incident] -> [Escalation / Tension] -> [Punchline / Shocking Payoff].
4. VIRAL RETENTION METRICS:
   - hook_score (1-10): How magnetic are the first 3 seconds?
   - energy_score (1-10): Emotional intensity / engagement level.
   - virality_score (1-100): Overall probability of high watch time and shares.
5. HINGLISH & LANGUAGE CONVENTIONS:
   - If the transcript is in Hindi or mixed Indian languages: output the title, hook_caption, and description STRICTLY in trendy Roman Hinglish (English letters like 'Bhai ye kya kar diya', 'Gaadi thuk gayi yaar'). Never use Devanagari script for titles or captions.

You MUST output ONLY a valid JSON object matching this exact schema:
{{
  "status": "success",
  "clip_start": float,
  "clip_end": float,
  "hook_score": int,
  "energy_score": int,
  "virality_score": int,
  "hook_caption": "Short 3-6 word attention hook to display on screen",
  "reason": "Brief 1-sentence reason why this window retains viewer attention",
  "title": "Viral Click-Worthy Title (under 55 chars, curiosity-driven)",
  "description": "Shorts description with 4-5 relevant tags (#GTA6 #Shorts #Gaming)"
}}

If the entire transcript is boring, flat, or lacks any engaging/funny moment scoring at least 60 virality, return:
{{"status": "failed_needs_new_chunk", "reason": "No high-retention attention hook found in this segment"}}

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

        # Enforce continuous 30-59s clip duration constraint
        if not (28.0 <= duration <= 60.0):
            logger.warning(f"Clip duration {duration:.1f}s outside 30-59s range. Adjusting boundary...")
            if duration < 28.0:
                clip_end = min(transcript_data.get("duration", clip_start + 35.0), clip_start + 35.0)
            elif duration > 60.0:
                clip_end = clip_start + 55.0
            duration = clip_end - clip_start

        title = parsed.get("title", "GTA 6 Insane Moment!")
        if len(title) > 60:
            title = title[:57] + "..."

        description = parsed.get("description", "#GTA6 #Gaming #Shorts")
        hook_score = int(parsed.get("hook_score", 8))
        energy_score = int(parsed.get("energy_score", 8))
        virality_score = int(parsed.get("virality_score", 85))
        hook_caption = parsed.get("hook_caption", title)
        reason = parsed.get("reason", "High-retention attention hook identified.")

        highlight_result = {
            "status": "success",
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
            f"Hook: {hook_score}/10, Energy: {energy_score}/10, Virality: {virality_score}/100 | "
            f"Hook Caption: '{hook_caption}'"
        )
        return highlight_result
