"""CLI Demo Generator: ~5-min Curiosity/Spicy Story (16:9) + Part 1 & Part 2 Shorts (9:16).

Strictly LOCAL (`output/`) — never uploads to YouTube.
Uses:
- Reddit public JSON (NSFW/policy filtered) + local LLM (`qwen3:4b`)
- Muted background gameplay visually verified by local Ollama VLM (`moondream`)
- Local Kokoro-82M chunked narration with exact sentence durations
- Animated Hormozi-style `.ass` captions
- Automated `VideoQAAgent` verification
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from agent import AutoClipperAgent


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate local ~5-min gameplay story demo + Part 1/2 Shorts.")
    parser.add_argument("--style", choices=["spicy_story", "motivation"], default="spicy_story")
    parser.add_argument("--minutes", type=float, default=5.0)
    parser.add_argument("--no-reddit", action="store_true")
    parser.add_argument("--topic", type=str, default="")
    args = parser.parse_args()

    print(
        f"\n=== GENERATING LOCAL {args.minutes:.1f}-MIN {args.style.upper()} DEMO + PART 1 & PART 2 SHORTS ===",
        flush=True,
    )
    agent = AutoClipperAgent(query_or_url=args.style, target_clips=1, upload_after_render=False)
    pkg = agent.run_longform_story_job(
        style=args.style,
        target_minutes=args.minutes,
        use_reddit=not args.no_reddit,
        topic_hint=args.topic,
        make_shorts_parts=True,
    )
    print("\n=== STORY PACKAGE SUMMARY ===", flush=True)
    print(json.dumps(pkg, indent=2, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
