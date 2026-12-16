"""SideHustle Core — Model Router & Local Ollama Gateway (Phase 1)

Routes routine structured tasks to local Ollama (qwen3:4b, 4096 ctx, keep_alive=0)
when Ollama is installed and ResourceManager permits, and routes complex reasoning
or fallback requests to Gemini -> Groq via src.utils.llm_client.
"""

import json
import requests
from typing import Dict, Any, Optional, Tuple

from src.core.resource_manager import ResourceManager
from src.utils.llm_client import generate_llm_response, strip_json_fences
from src.utils.logger import logger

OLLAMA_BASE_URL = "http://127.0.0.1:11434"
PRIMARY_LOCAL_MODEL = "qwen3:4b"
EMBEDDING_LOCAL_MODEL = "nomic-embed-text"
DEFAULT_NUM_CTX = 4096


class ModelRouter:
    """Selects between local Ollama (qwen3:4b) and cloud Gemini/Groq failsafe."""

    def __init__(self, resource_manager: Optional[ResourceManager] = None, ollama_url: str = OLLAMA_BASE_URL):
        self.rm = resource_manager or ResourceManager()
        self.ollama_url = ollama_url.rstrip("/")

    def get_ollama_status(self) -> Dict[str, Any]:
        """Inspects whether Ollama daemon is reachable and which target models are installed."""
        try:
            resp = requests.get(f"{self.ollama_url}/api/tags", timeout=1.5, proxies={"http": None, "https": None})
            if resp.status_code != 200:
                return {"reachable": False, "models": [], "has_qwen3_4b": False, "has_nomic_embed": False}
            models = [m.get("name", "") for m in resp.json().get("models", [])]
            return {
                "reachable": True,
                "models": models,
                "has_qwen3_4b": any(m.startswith(PRIMARY_LOCAL_MODEL) for m in models),
                "has_nomic_embed": any(m.startswith(EMBEDDING_LOCAL_MODEL) for m in models),
            }
        except Exception:
            return {"reachable": False, "models": [], "has_qwen3_4b": False, "has_nomic_embed": False}

    def _call_ollama_chat(
        self,
        prompt: str,
        model: str = PRIMARY_LOCAL_MODEL,
        temperature: float = 0.2,
        json_mode: str = "object",
        timeout_sec: int = 90,
    ) -> str:
        sys_msg = "You are a precise AI assistant."
        if json_mode == "object":
            sys_msg = "Output ONLY a single valid JSON object. No markdown, no extra text."
        elif json_mode == "array":
            sys_msg = "Output ONLY a JSON object {\"items\": [...]} containing the requested JSON array."

        payload: Dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": sys_msg},
                {"role": "user", "content": prompt},
            ],
            "stream": False,
            "think": False,  # Fast routine structured inference on qwen3:4b
            "keep_alive": 0,  # Unload cleanly after single task to protect 6GB VRAM
            "options": {
                "num_ctx": DEFAULT_NUM_CTX,
                "num_predict": 1024 if timeout_sec >= 90 else 512,
                "repeat_penalty": 1.15,
                "top_p": 0.9,
                "temperature": temperature,
            },
        }
        if json_mode in ("object", "array"):
            payload["format"] = "json"

        resp = requests.post(f"{self.ollama_url}/api/chat", json=payload, timeout=timeout_sec, proxies={"http": None, "https": None})
        if resp.status_code != 200:
            raise RuntimeError(f"Ollama HTTP {resp.status_code}: {resp.text[:200]}")

        text = resp.json().get("message", {}).get("content", "").strip()
        if not text:
            raise RuntimeError("Ollama returned empty response.")

        if json_mode in ("object", "array"):
            cleaned = strip_json_fences(text)
            parsed = json.loads(cleaned)  # Validate structured output
            if json_mode == "array" and isinstance(parsed, dict):
                # Unwrap {"steps": [...]} or {"items": [...]} if model wrapped the array
                list_vals = [v for v in parsed.values() if isinstance(v, list)]
                if len(list_vals) == 1:
                    parsed = list_vals[0]
                    cleaned = json.dumps(parsed, ensure_ascii=False)
            expected = dict if json_mode == "object" else list
            if not isinstance(parsed, expected):
                raise ValueError(f"Ollama JSON root type mismatch: expected {expected.__name__}")
            return cleaned
        return text

    def route_and_generate(
        self,
        prompt: str,
        task_complexity: str = "routine",
        json_mode: str = "object",
        temperature: float = 0.3,
    ) -> Tuple[str, str]:
        """
        Routes the request and returns (response_text, provider_used).
        Never alters YouTube scoring weights or overrides safety gates.
        """
        if task_complexity in ("routine", "research"):
            can_local, reason = self.rm.can_run_local_llm(allow_eco_on_demand=True)
            if can_local:
                ollama = self.get_ollama_status()
                if ollama["reachable"] and ollama["has_qwen3_4b"]:
                    try:
                        out = self._call_ollama_chat(
                            prompt=prompt,
                            model=PRIMARY_LOCAL_MODEL,
                            temperature=temperature,
                            json_mode=json_mode,
                            timeout_sec=120 if task_complexity == "research" else 90,
                        )
                        return out, f"ollama:{PRIMARY_LOCAL_MODEL}"
                    except Exception as local_err:
                        logger.warning(f"[ModelRouter] Local {PRIMARY_LOCAL_MODEL} failed ({local_err}); routing to cloud.")
            else:
                logger.debug(f"[ModelRouter] Skipping local LLM ({reason}); routing to cloud.")

        out = generate_llm_response(prompt=prompt, temperature=temperature, json_mode=json_mode)
        return out, "cloud:gemini_or_groq"
