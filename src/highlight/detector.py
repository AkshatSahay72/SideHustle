"""Module: Highlight Detection via Gemini API

Analyzes chunk transcript JSON to find a continuous 30-59s viral segment.
Strictly adheres to PRD Section 5 schema and prompts.
Uses resilient model fallback (gemini-3.8-flash -> gemini-3.5-flash-lite -> gemini-3.1-flash-lite).
"""

import json
import re
from typing import Dict, Any, Optional, List
from google import genai
from google.genai import types

from src.utils.config import GEMINI_API_KEY
from src.utils.logger import logger

HIGHLIGHT_PROMPT_TEMPLATE = """You are an expert video editor. Analyze the following transcript chunk to find the most viral, continuous 30-59 second clip. Look for loud reactions or funny fails.
You MUST output ONLY valid JSON using this exact schema. Do not include markdown or conversational text.

Schema:
{{
  "status": "success", 
  "clip_start": float,
  "clip_end": float,
  "title": "string",
  "description": "string"
}}

If no engaging clip exists, output: {{"status": "failed_needs_new_chunk"}}.

Transcript Data: {transcript_chunk_json}"""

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
        prompt = HIGHLIGHT_PROMPT_TEMPLATE.format(transcript_chunk_json=transcript_chunk_json)

        logger.info("Querying Gemini for viral highlight detection...")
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
            logger.info(f"Chunk discarded by detector: status is '{parsed.get('status')}'")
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

        highlight_result = {
            "status": "success",
            "clip_start": round(clip_start, 2),
            "clip_end": round(clip_end, 2),
            "duration": round(duration, 2),
            "title": title,
            "description": description,
        }

        logger.info(f"Highlight detected: {title} [{clip_start}s -> {clip_end}s] ({duration:.1f}s)")
        return highlight_result
