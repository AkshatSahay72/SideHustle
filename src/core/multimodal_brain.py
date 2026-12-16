"""SideHustle Core — Creative & Multimodal Brain (Phase 5)

Routes document, image, audio, and video understanding to lightweight local
tools (ffprobe, PIL, faster-whisper) and specialist models via ModelRouter,
respecting 6 GB VRAM and 24 GB RAM limits.
"""

import json
import subprocess
from pathlib import Path
from typing import Dict, Any, Optional

from src.core.resource_manager import ResourceManager
from src.core.model_router import ModelRouter
from src.utils.config import GEMINI_API_KEY
from src.utils.logger import logger


class MultimodalBrain:
    """Specialist router for document, image, audio, and video inspection."""

    def __init__(
        self,
        resource_manager: Optional[ResourceManager] = None,
        model_router: Optional[ModelRouter] = None,
    ):
        self.rm = resource_manager or ResourceManager()
        self.mr = model_router or ModelRouter(self.rm)

    def analyze_document(self, file_path: str, question: str = "Summarize key points.") -> Dict[str, Any]:
        p = Path(file_path)
        if not p.exists():
            return {"status": "error", "error": f"Document not found: {file_path}"}
        text = p.read_text(encoding="utf-8", errors="ignore")[:6000]
        prompt = (
            f"Document ({p.name}):\n{text}\n\n"
            f"Task: {question}\n"
            "Return ONLY a JSON object: {\"summary\": \"...\", \"key_points\": [\"...\"]}"
        )
        raw, provider = self.mr.route_and_generate(prompt, task_complexity="routine", json_mode="object")
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = {"summary": raw[:400], "key_points": []}
        return {"status": "success", "modality": "document", "provider": provider, "analysis": parsed}

    def inspect_image(self, file_path: str, prompt: str = "Describe this image concisely.") -> Dict[str, Any]:
        p = Path(file_path)
        if not p.exists():
            return {"status": "error", "error": f"Image not found: {file_path}"}
        meta: Dict[str, Any] = {"file": p.name, "size_bytes": p.stat().st_size}
        try:
            from PIL import Image
            with Image.open(p) as im:
                meta["width"], meta["height"] = im.size
                meta["format"] = im.format
        except Exception:
            pass

        vision_summary = None
        if GEMINI_API_KEY:
            try:
                from google import genai
                from google.genai import types
                client = genai.Client(api_key=GEMINI_API_KEY)
                data = p.read_bytes()
                mime = "image/png" if p.suffix.lower() == ".png" else "image/jpeg"
                resp = client.models.generate_content(
                    model="gemini-3.1-flash-lite",
                    contents=[types.Part.from_bytes(data=data, mime_type=mime), prompt],
                )
                if resp and resp.text:
                    vision_summary = resp.text.strip()
            except Exception as e:
                logger.debug(f"[MultimodalBrain] Vision fallback metadata-only: {e}")

        return {"status": "success", "modality": "image", "metadata": meta, "vision_summary": vision_summary}

    def inspect_media(self, file_path: str) -> Dict[str, Any]:
        """Inspects audio or video streams locally via ffprobe with zero VRAM overhead."""
        p = Path(file_path)
        if not p.exists():
            return {"status": "error", "error": f"Media file not found: {file_path}"}
        try:
            res = subprocess.run(
                ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", str(p.resolve())],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if res.returncode == 0 and res.stdout.strip():
                info = json.loads(res.stdout)
                fmt = info.get("format", {})
                streams = info.get("streams", [])
                return {
                    "status": "success",
                    "modality": "video" if any(s.get("codec_type") == "video" for s in streams) else "audio",
                    "duration_sec": round(float(fmt.get("duration", 0.0)), 2),
                    "size_bytes": int(fmt.get("size", p.stat().st_size)),
                    "streams": [
                        {"type": s.get("codec_type"), "codec": s.get("codec_name"), "width": s.get("width"), "height": s.get("height")}
                        for s in streams
                    ],
                }
        except Exception as e:
            return {"status": "error", "error": str(e)}
        return {"status": "error", "error": "ffprobe failed"}
