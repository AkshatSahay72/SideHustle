"""Unified LLM Client with Automatic Gemini -> Groq Failsafe

Tries Google Gemini Flash-Lite models first; if any quota, outage (503), timeout,
or SDK error occurs (or if GEMINI_API_KEY is missing), seamlessly fails over to
Groq's OpenAI-compatible API using GROQ_API from .env.
"""

import re
import time
import requests
from typing import List, Optional

from src.utils.config import GEMINI_API_KEY, GROQ_API_KEY
from src.utils.logger import logger

DEFAULT_GEMINI_MODELS = [
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash-lite",
]

GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"
DEFAULT_GROQ_MODELS = [
    "openai/gpt-oss-120b",
    "qwen/qwen3.8-27b",
    "openai/gpt-oss-20b",
]


def strip_json_fences(text: str) -> str:
    """Strips markdown ```json ... ``` wrappers if present."""
    cleaned = (text or "").strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def generate_llm_response(
    prompt: str,
    gemini_models: Optional[List[str]] = None,
    groq_models: Optional[List[str]] = None,
    temperature: float = 0.3,
    json_mode: str = "object",
    gemini_api_key: Optional[str] = None,
    groq_api_key: Optional[str] = None,
    timeout_sec: int = 45,
    task_complexity: str = "complex",
) -> str:
    """
    Generates a text/JSON response:
    - If task_complexity in ('routine', 'research') and SideHustle Core ResourceManager permits
      local inference, tries local Ollama (qwen3:4b) first (0 cloud tokens), then fails over
      to Gemini -> Groq only if local Ollama fails or is unavailable.
    - Otherwise tries Gemini first, then fails over to Groq.
    """
    if task_complexity in ("routine", "research"):
        try:
            from src.core.resource_manager import ResourceManager
            from src.core.model_router import ModelRouter
            rm = ResourceManager()
            can_local, _ = rm.can_run_local_llm(allow_eco_on_demand=True)
            if can_local:
                mr = ModelRouter(rm)
                ol = mr.get_ollama_status()
                if ol.get("reachable") and ol.get("has_qwen3_4b"):
                    return mr._call_ollama_chat(
                        prompt=prompt,
                        temperature=temperature,
                        json_mode=json_mode,
                        timeout_sec=120 if task_complexity == "research" else 90,
                    )
        except Exception as local_err:
            logger.debug(f"[LLMClient] Local qwen3:4b skipped ({local_err}); using cloud.")

    g_key = gemini_api_key if gemini_api_key is not None else GEMINI_API_KEY
    q_key = groq_api_key if groq_api_key is not None else GROQ_API_KEY
    g_models = gemini_models or DEFAULT_GEMINI_MODELS
    q_models = groq_models or DEFAULT_GROQ_MODELS

    last_error: Optional[Exception] = None

    # 1. Primary: Google Gemini
    if g_key:
        try:
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=g_key)
            cfg_kwargs = {"temperature": temperature}
            if json_mode in ("object", "array"):
                cfg_kwargs["response_mime_type"] = "application/json"

            for model_name in g_models:
                try:
                    time.sleep(0.5)
                    resp = client.models.generate_content(
                        model=model_name,
                        contents=prompt,
                        config=types.GenerateContentConfig(**cfg_kwargs),
                    )
                    if resp and resp.text and resp.text.strip():
                        logger.info(f"LLM response generated via Gemini ({model_name}).")
                        return strip_json_fences(resp.text) if json_mode != "text" else resp.text.strip()
                except Exception as model_err:
                    logger.warning(f"Gemini model {model_name} failed: {model_err}")
                    last_error = model_err
                    time.sleep(1.0)
        except Exception as client_err:
            logger.warning(f"Gemini client initialization failed: {client_err}")
            last_error = client_err

    # 2. Failsafe Proxy: Groq OpenAI-compatible API
    if q_key:
        logger.warning(f"Failing over to Groq proxy LLM (reason: {last_error or 'GEMINI_API_KEY missing'})...")
        headers = {
            "Authorization": f"Bearer {q_key}",
            "Content-Type": "application/json",
        }
        sys_msg = "You are a precise AI assistant."
        if json_mode == "object":
            sys_msg = "You are a precise JSON generator. Output ONLY a single valid JSON object with no markdown or commentary."
        elif json_mode == "array":
            sys_msg = "You are a precise JSON generator. Output ONLY a single valid JSON array with no markdown or commentary."

        for q_model in q_models:
            try:
                payload = {
                    "model": q_model,
                    "messages": [
                        {"role": "system", "content": sys_msg},
                        {"role": "user", "content": prompt},
                    ],
                    "temperature": temperature,
                }
                if json_mode == "object":
                    payload["response_format"] = {"type": "json_object"}

                r = requests.post(GROQ_API_URL, headers=headers, json=payload, timeout=timeout_sec)
                if r.status_code == 200:
                    data = r.json()
                    content = data["choices"][0]["message"]["content"]
                    if content and content.strip():
                        logger.info(f"LLM response generated via Groq failsafe ({q_model}).")
                        return strip_json_fences(content) if json_mode != "text" else content.strip()
                else:
                    raise RuntimeError(f"Groq HTTP {r.status_code}: {r.text[:200]}")
            except Exception as q_err:
                logger.warning(f"Groq model {q_model} failed: {q_err}")
                last_error = q_err
                time.sleep(1.0)

    raise RuntimeError(f"All LLM providers (Gemini & Groq) failed. Last error: {last_error}")
