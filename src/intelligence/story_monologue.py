"""Autonomous Gameplay + Curiosity-Gap Story Monologue Pipeline.

Produces:
- 1x ~5-minute 16:9 long-form video with muted VLM-verified background gameplay,
  local voiceover narration, subtle ambient bed, and synced animated captions.
- 2x vertical 9:16 Shorts teasers (`Part 1`, `Part 2`) cut cleanly at cliffhanger
  sentence boundaries to drive viewers back to the full long-form video.

Strictly local-first:
- Story sourcing: Reddit public JSON (strict NSFW/policy safety filter) + local LLM (`qwen3:4b` via `generate_llm_response`).
- Visual verification: `LocalVisualAnalyzer.verify_video_matches_query()` (CPU motion/brightness + local Ollama VLM).
- Voiceover: `VoiceoverEngine` (Kokoro-82M ONNX, chunked for 5-min reliability).
- Captions: `SubtitleGenerator` (.ass animated active-word highlighting).
- QA Gate: `VideoQAAgent`.
"""

from __future__ import annotations

import html
import json
import re
import subprocess
import time
import uuid
from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

from src.media_foundation.local_visual_analyzer import LocalVisualAnalyzer
from src.media_foundation.video_qa import VideoQAAgent
from src.intelligence.story_tuner import StoryResponseTuner
from src.subtitles.generator import SubtitleGenerator, format_ass_time
from src.utils.config import LOGS_DIR, OUTPUT_DIR, TEMP_DIR
from src.utils.llm_client import generate_llm_response, strip_json_fences
from src.utils.logger import logger
from src.voice.chatterbox_service import SPOKEN_WRITING_RULES, strip_pause_markers

STORY_LOG_PATH = LOGS_DIR / "story_monologues.json"

DEFAULT_GAMEPLAY_QUERIES = [
    "minecraft parkour gameplay no copyright 4k",
    "subway surfers gameplay no copyright vertical",
    "gta 5 mega ramp no copyright gameplay",
    "forza horizon 5 free roam no copyright gameplay",
]

SAFE_SUBREDDITS = [
    "confession",
    "tifu",
    "TrueOffMyChest",
    "UnresolvedMysteries",
    "todayilearned",
]

UNSAFE_CONTENT_PATTERNS = re.compile(
    r"\b("
    r"nsfw|porn|sex|nude|naked|erotic|explicit|fetish|incest|rape|sexual assault|"
    r"suicide|self[- ]harm|kill myself|murder|gore|dismember|behead|torture|"
    r"drug dealer|heroin|meth|cocaine|overdose|terrorist|bomb"
    r")\b",
    re.IGNORECASE,
)

CURIOSITY_KEYWORDS = (
    "twist", "secret", "found out", "never told", "mistake", "unexpected",
    "realized", "caught", "truth", "happened next", "disappeared", "locked",
    "note", "voicemail", "message", "forgot", "confronted", "changed everything",
)


def _clean_text(text: str) -> str:
    s = html.unescape(re.sub(r"<[^>]+>", " ", str(text or "")))
    s = s.replace("\xa0", " ").replace("&nbsp", " ").replace("\r", " ")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _ffprobe_duration(path: Path) -> float:
    try:
        pr = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(path.resolve())],
            capture_output=True, text=True, timeout=15,
        )
        if pr.returncode == 0 and pr.stdout.strip():
            return max(0.0, float(pr.stdout.strip()))
    except Exception:
        pass
    return 0.0


def _escape_ass_text(text: str) -> str:
    return (text or "").replace("\\", "").replace("{", "(").replace("}", ")")


def _is_safe_story_text(text: str) -> bool:
    if not text or len(text.strip()) < 20:
        return False
    return UNSAFE_CONTENT_PATTERNS.search(text) is None


@dataclass
class StoryChapter:
    index: int
    heading: str
    narration: str


@dataclass
class StoryScript:
    story_id: str
    title: str
    style: str
    hook_line: str
    source_type: str  # "reddit_adapted" | "llm_original" | "curated_fallback"
    source_ref: str
    chapters: List[StoryChapter] = field(default_factory=list)
    part1_hook: str = ""
    part2_hook: str = ""
    cta_line: str = "Watch the full 5-minute story on the channel to hear how it ends."
    corroborating_sources: List[str] = field(default_factory=list)
    corroborating_urls: List[str] = field(default_factory=list)

    @property
    def full_narration(self) -> str:
        return " ".join(c.narration.strip() for c in self.chapters if c.narration.strip())

    @property
    def word_count(self) -> int:
        return len(self.full_narration.split())


class StoryMonologueEngine:
    """End-to-end Reddit/LLM story monologue + VLM-verified muted gameplay generator."""

    def __init__(
        self,
        output_dir: Optional[Path] = None,
        temp_dir: Optional[Path] = None,
        visual_analyzer: Optional[LocalVisualAnalyzer] = None,
    ):
        self.output_dir = Path(output_dir or OUTPUT_DIR)
        self.temp_dir = Path(temp_dir or TEMP_DIR) / "story_monologue"
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.temp_dir.mkdir(parents=True, exist_ok=True)
        self.visual = visual_analyzer or LocalVisualAnalyzer()
        self.qa = VideoQAAgent()
        self.tuner = StoryResponseTuner()

    # ------------------------------------------------------------------
    # 1. Reddit Story Discovery (Policy-Safe, Curiosity-Scored)
    # ------------------------------------------------------------------
    def fetch_reddit_stories(
        self,
        subreddits: Optional[List[str]] = None,
        limit_per_sub: int = 8,
        timeout_sec: int = 10,
    ) -> List[Dict[str, Any]]:
        """Fetches safe, non-NSFW curiosity-gap stories from public Reddit JSON feeds."""
        subs = subreddits or SAFE_SUBREDDITS
        headers = {"User-Agent": "SideHustleContentBot/1.0 (educational research; polite rate)"}
        candidates: List[Dict[str, Any]] = []

        for sub in subs:
            url = f"https://www.reddit.com/r/{sub}/top.json?t=week&limit={limit_per_sub}"
            try:
                resp = requests.get(url, headers=headers, timeout=timeout_sec)
                if resp.status_code != 200:
                    continue
                children = (resp.json().get("data") or {}).get("children") or []
                for ch in children:
                    d = ch.get("data") or {}
                    if d.get("over_18") or d.get("stickied") or d.get("removed_by_category"):
                        continue
                    title = _clean_text(d.get("title") or "")
                    body = _clean_text(d.get("selftext") or "")
                    if len(title) < 20 or len(body) < 180:
                        continue
                    combined = f"{title} {body}"
                    if not _is_safe_story_text(combined):
                        continue
                    upvotes = int(d.get("ups") or 0)
                    curiosity_hits = sum(1 for kw in CURIOSITY_KEYWORDS if kw in combined.lower())
                    score = round(min(100.0, 25.0 + curiosity_hits * 11.0 + min(30.0, upvotes / 150.0)), 1)
                    candidates.append({
                        "subreddit": sub,
                        "title": title[:160],
                        "summary": body[:900],
                        "upvotes": upvotes,
                        "url": f"https://reddit.com{d.get('permalink', '')}",
                        "curiosity_score": score,
                    })
            except Exception as e:
                logger.debug(f"[StoryMonologue] Reddit r/{sub} fetch skipped: {e}")

        candidates.sort(key=lambda x: x["curiosity_score"], reverse=True)
        return candidates[:12]

    # ------------------------------------------------------------------
    # 2. LLM Story Generation (~5-Min Narrative with Cliffhangers)
    # ------------------------------------------------------------------
    @staticmethod
    def _fallback_story(style: str = "spicy_story") -> StoryScript:
        sid = f"st_{uuid.uuid4().hex[:8]}"
        if style == "motivation":
            return StoryScript(
                story_id=sid,
                title="The Quiet Night I Almost Quit — And What Changed Everything",
                style="motivation",
                hook_line="At 2:14 AM I sat staring at a blank screen, one click away from deleting two years of work.",
                source_type="curated_fallback",
                source_ref="internal:motivation_arc",
                part1_hook="PART 1 • THE NIGHT I ALMOST QUIT",
                part2_hook="PART 2 • THE 60-SECOND RULE THAT SAVED IT",
                chapters=[
                    StoryChapter(
                        1,
                        "The Breaking Point",
                        "At 2:14 AM I sat staring at a blank screen, one click away from deleting two years of work. "
                        "Nobody talks about the middle part of building something real. Everyone claps for the launch day photo, "
                        "and everyone shares the overnight success quote, but almost nobody shows the eleven quiet months where "
                        "you check your numbers at midnight and realize nothing moved. That night my laptop fan sounded like a jet engine. "
                        "My friends had already stopped asking how the project was going, because they could tell from my voice "
                        "that I was exhausted. I even drafted the polite message explaining why I was stepping away to be practical.",
                    ),
                    StoryChapter(
                        2,
                        "The Unexpected Message",
                        "Right before I closed the tab, a single notification popped up from a stranger I had never met. "
                        "It was only four sentences long. He said he had stumbled across an unfinished idea I posted six months earlier, "
                        "tried it with his small team, and asked if I was still building the next version. "
                        "I froze, because I genuinely thought nobody was watching. For months I had convinced myself that silence meant failure. "
                        "In reality, silence just meant the work was quietly compounding out of my sight. "
                        "Have you ever felt like giving up right before someone finally noticed what you were making?",
                    ),
                    StoryChapter(
                        3,
                        "The Trap of Constant Proof",
                        "That question hit harder than I expected. I realized my biggest mistake wasn't a lack of talent or time. "
                        "It was demanding instant proof from a slow process. Every time I tried to start something meaningful, "
                        "I gave myself about three weeks to see applause before mentally checking out. "
                        "Think about how absurd that is. You wouldn't plant a tree, dig it up every Friday to check the roots, "
                        "and blame the soil when nothing grows. Yet that is exactly what we do with our skills, our habits, "
                        "and our biggest ambitions. We trade years of momentum just to avoid a few weeks of uncertainty.",
                    ),
                    StoryChapter(
                        4,
                        "The 60-Second Reset",
                        "So I made one ridiculously simple rule the very next morning. Whenever my brain told me to quit "
                        "or start over, I wasn't allowed to make that decision while tired. I had to sit down, set a timer, "
                        "and execute just one tiny brick for sixty seconds before judging anything. "
                        "Most days, that single minute turned into twenty. Twenty turned into an hour. "
                        "No dramatic movie montage. No fake five AM cold-plunge speech. Just boring, stubborn consistency "
                        "stacked one ordinary Tuesday after another until the results finally became impossible to ignore.",
                    ),
                    StoryChapter(
                        5,
                        "What Happened Six Months Later",
                        "Six months after that 2:14 AM night, the very project I almost deleted paid my rent for the first time. "
                        "Not because I suddenly became smarter, and not because some magic hack dropped from the sky. "
                        "It happened because I refused to walk out during the quiet chapter before the twist. "
                        "If you are standing inside that quiet chapter right now, don't rewrite the whole book just because "
                        "this page feels slow. Keep the timer simple, show up tomorrow, and let time do the heavy lifting. "
                        "Watch what happens when you give yourself permission to outlast your own doubt.",
                    ),
                ],
            )

        return StoryScript(
            story_id=sid,
            title="The Sticky Note Inside My New Apartment That Changed Everything",
            style="spicy_story",
            hook_line="When I moved into my cheapest apartment ever, I found a folded sticky note taped under the kitchen drawer.",
            source_type="curated_fallback",
            source_ref="internal:curiosity_twist",
            part1_hook="PART 1 • THE NOTE UNDER THE DRAWER",
            part2_hook="PART 2 • WHO LEFT THE SECOND KEY?",
            chapters=[
                StoryChapter(
                    1,
                    "The Note Under the Drawer",
                    "When I moved into my cheapest apartment ever, I found a folded sticky note taped under the kitchen drawer. "
                    "It had only nine words written in rushed blue ink: Do not answer the intercom after eleven PM. Ever. "
                    "At first I laughed it off as a classic prank left by the previous tenant. The rent was insanely low for that neighborhood, "
                    "the windows actually faced a quiet courtyard, and after two months of couch surfing I wasn't about to let a spooky Post-it "
                    "ruin a good deal. I tossed the note into my junk drawer, unpacked my dishes, and forgot all about it. "
                    "Until my very first Friday night in the building.",
                ),
                StoryChapter(
                    2,
                    "11:09 PM on the Intercom",
                    "At exactly 11:09 PM, the old brass intercom on my wall buzzed twice. Not a normal long ring, just two crisp taps. "
                    "Then silence. A minute later, two more taps. My phone showed zero texts from friends, and I hadn't ordered food. "
                    "I walked over to the window and peered down at the front entrance, expecting to see a confused delivery driver. "
                    "Instead, the sidewalk was completely empty. The streetlight flickered against wet pavement, and not a single car was parked outside. "
                    "That was the exact moment my stomach dropped, because I realized whoever buzzed my apartment was already standing inside the lobby.",
                ),
                StoryChapter(
                    3,
                    "The Second Discovery",
                    "I didn't press the talk button. Instead, I grabbed a flashlight and went back to that kitchen drawer "
                    "where I had thrown the sticky note. When I pulled the drawer all the way off its wooden tracks, "
                    "something small and metallic clattered onto the tile. It was a tiny brass mailbox key wrapped in masking tape, "
                    "with a second message scribbled on the back: Ask Mrs. Alvarez in 2B about the night mail. "
                    "I barely slept two hours that night. At eight the next morning, I stood in the hallway holding that tiny key "
                    "and knocked on apartment 2B, half expecting someone to tell me I was losing my mind.",
                ),
                StoryChapter(
                    4,
                    "What Mrs. Alvarez Revealed",
                    "Mrs. Alvarez opened the door wearing a bright yellow cardigan and immediately smiled when she saw the key. "
                    "She didn't look scared at all. In fact, she let out the biggest sigh of relief I've ever heard. "
                    "She told me the previous tenant was a night-shift nurse who had secretly been leaving spare groceries and emergency keys "
                    "for an elderly neighbor upstairs whose memory was fading. Whenever the neighbor got confused late at night, "
                    "he wandered down to the lobby and buzzed unit 3B twice, hoping someone would come sit with him for five minutes. "
                    "The sticky note wasn't warning me about a monster. It was written for the nurse's roommate who kept shouting through the intercom "
                    "and scaring the poor man half to death.",
                ),
                StoryChapter(
                    5,
                    "The Plot Twist Nobody Saw Coming",
                    "The key I found opened the shared storage locker downstairs, where the nurse had left a tidy box of flashlights, "
                    "warm blankets, and a handwritten card explaining how to gently walk Arthur back to his door. "
                    "That Friday at 11:09 PM, the intercom buzzed twice again. This time, I didn't hesitate. I grabbed my jacket, "
                    "rode the elevator down, and met a ninety-year-old retired jazz pianist who just wanted to make sure the piano in the lobby "
                    "was still locked safely for the night. We spent twenty minutes talking about records from the sixties, "
                    "and honestly it turned into my favorite part of the whole week. Sometimes the scariest clue in your life "
                    "is just a mystery waiting for a little bit of kindness. If you got the same sticky note on day one, would you have answered?",
                ),
            ],
        )

    def generate_story_script(
        self,
        *,
        style: str = "spicy_story",
        target_minutes: float = 5.0,
        use_reddit: bool = True,
        topic_hint: str = "",
    ) -> StoryScript:
        """
        Generates a policy-safe, curiosity-gap monologue script (~5 min ≈ 680-780 words)
        structured in 5 chapters so Part 1 and Part 2 Shorts naturally end on cliffhangers.
        Uses local Ollama (`qwen3:4b`) first via `generate_llm_response(task_complexity='research')`.
        """
        tuner_profile = self.tuner.observe_and_tune()
        reddit_seed: Optional[Dict[str, Any]] = None
        verified_news_seed: Optional[Dict[str, Any]] = None

        if style == "verified_news_story":
            verified_news_seed = self.tuner.get_verified_news_seed()
            if not verified_news_seed:
                raise RuntimeError(
                    "No multi-source corroborated breaking news (>=2 distinct outlets & domains) "
                    "passed the anti-fake-news gate. Refusing to generate unverified news story."
                )
            logger.info(
                f"[StoryMonologue] Verified news seed approved ({', '.join(verified_news_seed['sources'])}): "
                f"{verified_news_seed['title'][:80]}"
            )
        elif use_reddit and style != "motivation":
            posts = self.fetch_reddit_stories()
            if posts:
                reddit_seed = posts[0]
                logger.info(f"[StoryMonologue] Picked safe Reddit seed from r/{reddit_seed['subreddit']} (score={reddit_seed['curiosity_score']}): {reddit_seed['title'][:80]}")

        wpm = int(tuner_profile.get("target_words_per_min") or 170)
        target_words = max(500, min(1050, int(round(target_minutes * wpm))))
        tuning_directives = self.tuner.get_prompt_directives(style)

        seed_block = ""
        if verified_news_seed:
            seed_block = (
                f"\nVERIFIED MULTI-SOURCE NEWS SEED (anti-fake-news gate PASSED):\n"
                f"Corroborating Sources: {', '.join(verified_news_seed['sources'])}\n"
                f"Independent Domains: {', '.join(verified_news_seed['domains'])}\n"
                f"Headline: {verified_news_seed['title']}\n"
                f"Verified Summary: {verified_news_seed['summary']}\n"
            )
        elif reddit_seed:
            seed_block = (
                f"\nINSPIRATION SEED (rewrite into a completely original, engaging first-person story — do NOT copy verbatim):\n"
                f"Subreddit: r/{reddit_seed['subreddit']}\n"
                f"Title: {reddit_seed['title']}\n"
                f"Summary: {reddit_seed['summary'][:550]}\n"
            )
        elif topic_hint:
            seed_block = f"\nTOPIC DIRECTION: {topic_hint}\n"

        if style == "motivation":
            style_guidance = "Write an inspiring, grounded, non-cliché personal story about resilience, ambition, and a real turning point."
        elif style == "verified_news_story":
            style_guidance = (
                "Write a gripping, factual, curiosity-driven news explainer monologue based STRICTLY on the corroborated "
                "reports provided below. Cite the verifying outlets naturally. Explain what happened, why it matters, "
                "what officials/reports confirmed, and what viewers should watch next. NEVER speculate or invent unverified facts."
            )
        else:
            style_guidance = "Write a spicy-yet-appropriate, gripping, Reddit-style curiosity-gap story with a strong opening mystery, escalating suspense, a cliffhanger midpoint, and a shocking satisfying twist at the end. Keep it 100% YouTube advertiser-friendly (no NSFW, no gore, no violence)."

        prompt = (
            f"You are a viral YouTube storytelling scriptwriter.\n"
            f"{style_guidance}\n"
            f"{SPOKEN_WRITING_RULES}\n"
            f"{tuning_directives}\n"
            f"{seed_block}\n"
            f"Target total narration length: ~{target_words} words (around {target_minutes:.0f} minutes spoken).\n"
            f"Split the story into EXACTLY 5 chapters so Chapters 1 and 2 can each work as cliffhanger vertical Shorts (Part 1 & Part 2).\n"
            f"Write strictly natural spoken English (no stage directions, no brackets, no emojis, no markdown, no &nbsp;).\n\n"
            f"Return ONLY valid JSON matching this schema:\n"
            f'{{\n'
            f'  "title": "Compelling clickable story title",\n'
            f'  "hook_line": "First sentence hook that creates immediate curiosity",\n'
            f'  "part1_hook": "PART 1 • SHORT 4-6 WORD TEASER",\n'
            f'  "part2_hook": "PART 2 • SHORT 4-6 WORD TEASER",\n'
            f'  "chapters": [\n'
            f'    {{"heading": "Chapter title", "narration": "Each sentence on its own line separated by \\n, ending with | 0.2, | 0.4, or | 0.8 pause guidance"}}\n'
            f'  ]\n'
            f'}}'
        )

        try:
            raw = generate_llm_response(
                prompt=prompt,
                temperature=0.45 if style == "verified_news_story" else 0.75,
                json_mode="object",
                task_complexity="research",
                timeout_sec=90,
            )
            data = json.loads(strip_json_fences(raw))
            chapters_raw = data.get("chapters") or []
            chapters: List[StoryChapter] = []
            for idx, ch in enumerate(chapters_raw[:5], start=1):
                raw_nar = html.unescape(re.sub(r"<[^>]+>", " ", str(ch.get("narration") or ""))).replace("\xa0", " ").replace("\r", "")
                nar = "\n".join(re.sub(r"[ \t]+", " ", ln).strip() for ln in raw_nar.splitlines() if ln.strip())
                plain_nar = strip_pause_markers(nar)
                if len(plain_nar.split()) >= 40 and _is_safe_story_text(plain_nar):
                    chapters.append(StoryChapter(idx, _clean_text(ch.get("heading") or f"Part {idx}"), nar))

            full_check = " ".join(strip_pause_markers(c.narration) for c in chapters)
            if len(chapters) >= 4 and len(full_check.split()) >= 320 and _is_safe_story_text(full_check):
                sid = f"st_{uuid.uuid4().hex[:8]}"
                src_type = (
                    "verified_news_corroborated"
                    if verified_news_seed
                    else ("reddit_adapted" if reddit_seed else "llm_original")
                )
                src_ref = (
                    ",".join(verified_news_seed["sources"])
                    if verified_news_seed
                    else (reddit_seed["url"] if reddit_seed else "llm:local_or_cloud")
                )
                return StoryScript(
                    story_id=sid,
                    title=_clean_text(data.get("title") or "The Story Nobody Expected")[:120],
                    style=style,
                    hook_line=_clean_text(data.get("hook_line") or chapters[0].narration.split(".")[0]),
                    source_type=src_type,
                    source_ref=src_ref,
                    chapters=chapters,
                    part1_hook=_clean_text(data.get("part1_hook") or "PART 1 • WAIT FOR THE TWIST")[:46].upper(),
                    part2_hook=_clean_text(data.get("part2_hook") or "PART 2 • WHAT HAPPENED NEXT")[:46].upper(),
                    corroborating_sources=verified_news_seed["sources"] if verified_news_seed else [],
                    corroborating_urls=verified_news_seed["urls"] if verified_news_seed else [],
                )
        except Exception as e:
            logger.warning(f"[StoryMonologue] LLM script generation failed ({e}); using curated fallback story.")

        if style == "verified_news_story":
            raise RuntimeError("Verified news story generation failed LLM validation; refusing unverified fallback.")
        return self._fallback_story(style=style)

    # ------------------------------------------------------------------
    # 3. Gameplay Search + Download (Muted) + Local VLM Verification
    # ------------------------------------------------------------------
    def fetch_verified_gameplay(
        self,
        *,
        queries: Optional[List[str]] = None,
        min_duration_sec: float = 120.0,
        download_duration_sec: float = 340.0,
        max_candidates: int = 4,
    ) -> Dict[str, Any]:
        """
        Searches YouTube for copyright-safe background gameplay, downloads a muted
        video-only slice, and verifies visually with `LocalVisualAnalyzer.verify_video_matches_query()`.
        """
        import yt_dlp

        q_list = queries or DEFAULT_GAMEPLAY_QUERIES
        search_results: List[Dict[str, Any]] = []

        ydl_search_opts = {
            "quiet": True,
            "no_warnings": True,
            "extract_flat": True,
            "skip_download": True,
        }
        with yt_dlp.YoutubeDL(ydl_search_opts) as ydl:
            for q in q_list[:2]:
                try:
                    info = ydl.extract_info(f"ytsearch6:{q}", download=False)
                    for entry in (info.get("entries") or []):
                        if not entry:
                            continue
                        dur = float(entry.get("duration") or 0.0)
                        title = str(entry.get("title") or "")
                        if dur < min_duration_sec:
                            continue
                        if any(bad in title.lower() for bad in ("reaction", "podcast", "review", "explained", "shorts", "tutorial")):
                            continue
                        search_results.append({
                            "id": entry.get("id"),
                            "url": entry.get("url") or f"https://www.youtube.com/watch?v={entry.get('id')}",
                            "title": title,
                            "duration": dur,
                            "query": q,
                        })
                except Exception as e:
                    logger.debug(f"[StoryMonologue] Gameplay search failed for '{q}': {e}")

        if not search_results:
            return {"ok": False, "error": "No gameplay candidates found via yt-dlp search.", "video_path": None}

        # Deduplicate by video ID
        seen = set()
        unique_candidates = []
        for c in search_results:
            vid = c.get("id")
            if vid and vid not in seen:
                seen.add(vid)
                unique_candidates.append(c)

        attempts = []
        for cand in unique_candidates[:max_candidates]:
            vid = cand["id"]
            out_path = self.temp_dir / f"gameplay_{vid}.mp4"
            raw_path = self.temp_dir / f"gameplay_{vid}_raw.mp4"
            try:
                dl_opts = {
                    "format": "bestvideo[height<=720][ext=mp4]/best[height<=720][ext=mp4]/best[height<=720]",
                    "outtmpl": str(raw_path),
                    "quiet": True,
                    "no_warnings": True,
                    "max_filesize": 220 * 1024 * 1024,
                    "download_ranges": yt_dlp.utils.download_range_func(None, [(0, min(cand["duration"], download_duration_sec))]),
                    "force_keyframes_at_cuts": False,
                }
                logger.info(f"[StoryMonologue] Downloading muted gameplay candidate: {cand['title'][:70]} ({vid})")
                with yt_dlp.YoutubeDL(dl_opts) as ydl:
                    ydl.download([cand["url"]])

                src_file = raw_path if raw_path.exists() else None
                if not src_file:
                    matches = list(self.temp_dir.glob(f"gameplay_{vid}_raw.*"))
                    src_file = matches[0] if matches else None
                if not src_file or src_file.stat().st_size < 50_000:
                    attempts.append({"video_id": vid, "title": cand["title"], "verified": False, "reason": "download_empty"})
                    continue

                # Strip audio track completely so background gameplay is strictly MUTED
                subprocess.run(
                    [
                        "ffmpeg", "-y", "-i", str(src_file),
                        "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
                        "-vf", "scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720,fps=30",
                        "-t", str(int(download_duration_sec)),
                        str(out_path),
                    ],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180,
                )
                src_file.unlink(missing_ok=True)
                if not out_path.exists() or out_path.stat().st_size < 50_000:
                    attempts.append({"video_id": vid, "title": cand["title"], "verified": False, "reason": "mute_transcode_failed"})
                    continue

                # Local VLM + CPU motion visual verification
                ver = self.visual.verify_video_matches_query(
                    str(out_path),
                    expected_kind="gameplay",
                    query_text=cand["query"],
                    num_frames=3,
                )
                attempts.append({"video_id": vid, "title": cand["title"], **ver})
                if ver.get("descriptions"):
                    logger.info(f"[StoryMonologue] VLM saw on {vid}: {' | '.join(ver['descriptions'][:2])[:180]}")
                logger.info(f"[StoryMonologue] VLM verification for {vid}: verified={ver['verified']} ({ver['reason']})")
                if ver["verified"]:
                    return {
                        "ok": True,
                        "video_path": str(out_path),
                        "video_id": vid,
                        "title": cand["title"],
                        "query": cand["query"],
                        "duration_sec": _ffprobe_duration(out_path),
                        "verification": ver,
                        "attempts": attempts,
                    }
                out_path.unlink(missing_ok=True)
            except Exception as e:
                logger.warning(f"[StoryMonologue] Gameplay candidate {vid} failed: {e}")
                attempts.append({"video_id": vid, "title": cand["title"], "verified": False, "reason": str(e)[:160]})
                for fp in (raw_path, out_path):
                    if fp.exists():
                        fp.unlink(missing_ok=True)

        return {"ok": False, "error": "No gameplay candidate passed visual verification.", "video_path": None, "attempts": attempts}

    # ------------------------------------------------------------------
    # 4. Chunked Local TTS (User's Cloned Chatterbox Voice) + Timestamps
    # ------------------------------------------------------------------
    def _synthesize_chapters_with_timestamps(
        self,
        chapters: List[StoryChapter],
        work_dir: Path,
        voice: str = "chatterbox",
    ) -> Tuple[Path, List[Dict[str, Any]], List[Tuple[float, float]]]:
        """
        Synthesizes each chapter locally using the user's approved cloned voice via
        `ChatterboxAdaptiveNarrator` (`assets/voice_references/male_english_reference.wav`),
        measures exact chapter durations via `ffprobe`, concatenates into one master WAV,
        and returns: (master_wav_path, word_timestamps, chapter_time_ranges).
        """
        from src.voice.chatterbox_service import ChatterboxAdaptiveNarrator

        narrator = ChatterboxAdaptiveNarrator()
        chunk_wavs: List[Path] = []
        word_timestamps: List[Dict[str, Any]] = []
        chapter_ranges: List[Tuple[float, float]] = []
        cursor = 0.0
        pause_sec = 0.85

        for ch in chapters:
            ch_start = cursor
            wav_p = work_dir / f"ch{ch.index}_cloned.wav"
            logger.info(f"[StoryMonologue] Synthesizing Chapter {ch.index}/{len(chapters)} with user's cloned Chatterbox voice...")
            res = narrator.synthesize(
                text=ch.narration.strip(),
                output_wav=str(wav_p),
                topic=ch.heading,
                category="emotional_story",
                timeout_sec=420,
            )
            dur = _ffprobe_duration(wav_p)
            if dur <= 0.2:
                raise RuntimeError(f"Chatterbox produced empty audio for chapter {ch.index}: {res}")
            chunk_wavs.append(wav_p)

            # Accurate proportional word timestamps across exact synthesized chapter duration (strip `| pause` markers!)
            words = strip_pause_markers(ch.narration).split()
            if words:
                weights = [max(2, len(re.sub(r"[^a-zA-Z0-9]", "", w))) for w in words]
                tot_w = float(sum(weights))
                w_cur = cursor
                for w, wt in zip(words, weights):
                    w_dur = dur * (wt / tot_w)
                    word_timestamps.append({
                        "word": w,
                        "start": round(w_cur, 3),
                        "end": round(w_cur + w_dur, 3),
                    })
                    w_cur += w_dur
            cursor += dur
            chapter_ranges.append((round(ch_start, 2), round(cursor, 2)))

            # Short breath pause between chapters
            cursor += pause_sec
            sil_p = work_dir / f"ch{ch.index}_pause.wav"
            subprocess.run(
                ["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono", "-t", str(pause_sec), str(sil_p)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15,
            )
            if sil_p.exists():
                chunk_wavs.append(sil_p)

        if not chunk_wavs:
            raise RuntimeError("No Chatterbox voiceover audio chunks were synthesized.")

        concat_txt = work_dir / "voice_concat.txt"
        concat_txt.write_text("\n".join(f"file '{p.resolve().as_posix()}'" for p in chunk_wavs), encoding="utf-8")
        master_wav = work_dir / "master_voice.wav"
        studio_vocal_chain = (
            "volume=-2dB,"
            "highpass=f=85,"
            "lowpass=f=10000,"
            "afftdn=nf=-30:nr=8,"
            "equalizer=f=280:width_type=o:width=1.2:g=-2.5,"
            "equalizer=f=180:width_type=o:width=1.0:g=1.5,"
            "equalizer=f=3200:width_type=o:width=1.2:g=2.5,"
            "equalizer=f=7500:width_type=o:width=1.5:g=-2.0,"
            "acompressor=threshold=-20dB:ratio=2.4:attack=12:release=140:makeup=2,"
            "loudnorm=I=-14:TP=-1.5:LRA=9"
        )
        subprocess.run(
            [
                "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_txt),
                "-af", studio_vocal_chain,
                "-ar", "44100", "-ac", "2",
                str(master_wav),
            ],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120,
        )
        return master_wav, word_timestamps, chapter_ranges

    # ------------------------------------------------------------------
    # 5. Animated ASS Subtitle Builders (16:9 Long-Form & 9:16 Shorts)
    # ------------------------------------------------------------------
    @staticmethod
    def _write_ass_captions(
        out_path: Path,
        words: List[Dict[str, Any]],
        *,
        play_res_x: int = 1280,
        play_res_y: int = 720,
        font_size: int = 44,
        words_per_group: int = 5,
        margin_v: int = 58,
        top_banner: str = "",
        banner_duration: float = 9999.0,
        time_offset: float = 0.0,
        window_start: float = 0.0,
        window_end: Optional[float] = None,
        outro_cta: str = "",
        outro_cta_duration: float = 4.2,
    ) -> Path:
        """Writes crisp animated active-word ASS subtitles for both 16:9 and 9:16 renders."""
        header = (
            "[Script Info]\n"
            "ScriptType: v4.00+\n"
            f"PlayResX: {play_res_x}\n"
            f"PlayResY: {play_res_y}\n"
            "WrapStyle: 0\n\n"
            "[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
            "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
            "Alignment, MarginL, MarginR, MarginV, Encoding\n"
            f"Style: Default,Arial Black,{font_size},&H00FFFFFF,&H0000FFFF,&H00000000,&H99000000,"
            f"-1,0,0,0,100,100,0,0,1,4,2,2,40,40,{margin_v},1\n"
            f"Style: Banner,Arial Black,{max(28, int(font_size * 0.72))},&H0000FFFF,&H0000FFFF,&H00000000,&HCC000000,"
            f"-1,0,0,0,100,100,0,0,3,6,0,8,40,40,70,1\n\n"
            "[Events]\n"
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        )
        filtered = []
        for w in words:
            st, en = float(w["start"]), float(w["end"])
            if en <= window_start:
                continue
            if window_end is not None and st >= window_end:
                break
            filtered.append({
                "word": str(w["word"]),
                "start": max(0.0, st - window_start + time_offset),
                "end": max(0.05, en - window_start + time_offset),
            })

        lines = [header]
        if top_banner:
            b_end = format_ass_time(banner_duration)
            lines.append(f"Dialogue: 2,0:00:00.00,{b_end},Banner,,0,0,0,,{_escape_ass_text(top_banner.upper())}\n")

        for i in range(0, len(filtered), words_per_group):
            grp = filtered[i : i + words_per_group]
            if not grp:
                continue
            for active_idx, active_w in enumerate(grp):
                st = format_ass_time(active_w["start"])
                en = format_ass_time(max(active_w["end"], active_w["start"] + 0.08))
                parts = []
                for j, item in enumerate(grp):
                    txt = _escape_ass_text(item["word"]).upper()
                    if j == active_idx:
                        parts.append(f"{{\\c&H00FFFF&}}{txt}{{\\c&HFFFFFF&}}")
                    else:
                        parts.append(txt)
                lines.append(f"Dialogue: 1,{st},{en},Default,,0,0,0,,{' '.join(parts)}\n")

        if outro_cta:
            total_len = (window_end - window_start) if (window_end is not None and window_end > window_start) else (filtered[-1]["end"] if filtered else 0.0)
            cta_start = max(0.0, total_len - outro_cta_duration)
            cta_end = max(cta_start + 1.5, total_len)
            lines.append(
                f"Dialogue: 3,{format_ass_time(cta_start)},{format_ass_time(cta_end)},Banner,,0,0,0,,{_escape_ass_text(outro_cta.upper())}\n"
            )

        out_path.write_text("".join(lines), encoding="utf-8")
        return out_path

    @staticmethod
    def build_staggered_schedule(
        start_at: Optional[datetime] = None,
        stagger_hours: float = 3.0,
        shorts_count: int = 2,
    ) -> List[Dict[str, str]]:
        """
        Builds a staggered publish schedule so the long-form video and Part 1 / Part 2
        Shorts are NEVER posted all at once. Default gap: 3 hours between uploads.
        """
        base = start_at or (datetime.now(timezone.utc) + timedelta(minutes=30))
        gap = timedelta(hours=max(1.0, float(stagger_hours)))
        slots = [
            {
                "role": "longform",
                "publish_at_utc": base.isoformat(),
                "offset_hours": "0h",
                "note": "Publish full story first so Shorts viewers can immediately click through.",
            }
        ]
        for p in range(1, shorts_count + 1):
            ts = base + gap * p
            slots.append({
                "role": f"short_part_{p}",
                "publish_at_utc": ts.isoformat(),
                "offset_hours": f"+{int(round(stagger_hours * p))}h",
                "note": f"Post Part {p} teaser {int(round(stagger_hours * p))}h after long-form to sustain discovery.",
            })
        return slots

    # ------------------------------------------------------------------
    # 6. Full Production Orchestrator (Long-Form + Part 1 + Part 2)
    # ------------------------------------------------------------------
    def produce_story_package(
        self,
        *,
        style: str = "spicy_story",
        target_minutes: float = 5.0,
        use_reddit: bool = True,
        topic_hint: str = "",
        gameplay_path: Optional[str] = None,
        gameplay_queries: Optional[List[str]] = None,
        make_shorts_parts: bool = True,
        voice: str = "Natural",
        stagger_hours: float = 3.0,
    ) -> Dict[str, Any]:
        """
        Generates a complete story package in `output/`:
        - 16:9 long-form video (~target_minutes)
        - Part 1 & Part 2 vertical 9:16 Shorts teasers (cliffhanger cuts)
        - Local VLM gameplay verification report
        - VideoQA reports for every render
        """
        t0 = time.time()
        script = self.generate_story_script(
            style=style,
            target_minutes=target_minutes,
            use_reddit=use_reddit,
            topic_hint=topic_hint,
        )
        work_dir = self.temp_dir / script.story_id
        work_dir.mkdir(parents=True, exist_ok=True)
        logger.info(f"[StoryMonologue] Script ready: '{script.title}' ({script.word_count} words, {len(script.chapters)} chapters, src={script.source_type})")

        # Step A: Voiceover + exact word timings
        master_wav, word_ts, chapter_ranges = self._synthesize_chapters_with_timestamps(script.chapters, work_dir, voice=voice)
        total_dur = _ffprobe_duration(master_wav)
        logger.info(f"[StoryMonologue] Synthesized master narration: {total_dur:.1f}s ({total_dur/60:.2f} min)")

        # Step B: Get & VLM-verify muted gameplay background
        gp_info: Dict[str, Any]
        if gameplay_path and Path(gameplay_path).exists():
            ver = self.visual.verify_video_matches_query(gameplay_path, expected_kind="gameplay", query_text="gameplay")
            gp_info = {"ok": True, "video_path": gameplay_path, "title": Path(gameplay_path).name, "verification": ver}
        else:
            gp_info = self.fetch_verified_gameplay(
                queries=gameplay_queries,
                min_duration_sec=max(90.0, min(180.0, total_dur * 0.5)),
                download_duration_sec=max(120.0, total_dur + 10.0),
                max_candidates=4,
            )

        if not gp_info.get("ok") or not gp_info.get("video_path"):
            raise RuntimeError(f"Gameplay acquisition/verification failed: {gp_info.get('error')}")
        gp_file = Path(gp_info["video_path"])

        # Step C: Render 16:9 Long-Form Video (~5 min)
        lf_ass = work_dir / "longform.ass"
        self._write_ass_captions(
            lf_ass,
            word_ts,
            play_res_x=1280,
            play_res_y=720,
            font_size=46,
            words_per_group=5,
            margin_v=58,
            top_banner=script.title[:56],
            banner_duration=6.5,
        )
        lf_out = self.output_dir / f"story_longform_{script.story_id}.mp4"
        lf_ass_esc = lf_ass.resolve().as_posix().replace(":", "\\:")

        subprocess.run(
            [
                "ffmpeg", "-y",
                "-stream_loop", "-1", "-i", str(gp_file),
                "-i", str(master_wav),
                "-f", "lavfi", "-i", f"aevalsrc=0.008*sin(2*PI*110*t)+0.005*sin(2*PI*164.8*t):d={total_dur + 1}:s=44100",
                "-t", str(round(total_dur + 0.4, 2)),
                "-vf", f"scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720,drawbox=x=0:y=0:w=iw:h=ih:color=black@0.20:t=fill,ass='{lf_ass_esc}'",
                "-filter_complex", "[1:a]aresample=44100,aformat=channel_layouts=stereo[v];[2:a]aformat=channel_layouts=stereo[bg];[v][bg]amix=inputs=2:duration=first:weights='1 0.25',alimiter=limit=0.84:attack=5:release=50[aout]",
                "-map", "0:v", "-map", "[aout]",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-r", "30",
                "-c:a", "aac", "-b:a", "192k",
                "-shortest",
                str(lf_out),
            ],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=600,
        )
        lf_qa = self.qa.inspect_rendered_video(str(lf_out), ass_subtitle_path=str(lf_ass), expected_aspect="16:9", clip_key=script.story_id, style_profile="story_longform") if lf_out.exists() else {"verdict": "FAIL", "issues": ["render_missing"]}

        # Step D: Render Vertical 9:16 Shorts Teasers (Part 1 & Part 2) with closing CTA
        shorts_out: List[Dict[str, Any]] = []
        shorts_max_sec = float(self.tuner.load_profile().get("shorts_part_max_sec") or 56.0)
        cta_wav = work_dir / "short_outro_cta.wav"
        cta_spoken = "Want to hear how it ends? Watch the full story in the long-form video on my channel."
        cta_dur = 0.0
        if make_shorts_parts and len(chapter_ranges) >= 2:
            try:
                from src.voice.chatterbox_service import ChatterboxAdaptiveNarrator
                ChatterboxAdaptiveNarrator().synthesize(
                    text=cta_spoken,
                    output_wav=str(cta_wav),
                    topic="outro call to action",
                    category="general_creator",
                    timeout_sec=180,
                )
                cta_dur = _ffprobe_duration(cta_wav)
            except Exception as cta_err:
                logger.warning(f"[StoryMonologue] Spoken CTA skipped ({cta_err}); keeping on-screen CTA banner.")
                cta_dur = 0.0

            part_specs = [
                (1, chapter_ranges[0][0], min(chapter_ranges[0][1], chapter_ranges[0][0] + max(15.0, shorts_max_sec - cta_dur - 0.5)), script.part1_hook or "PART 1 • FULL STORY ON CHANNEL"),
                (2, chapter_ranges[1][0], min(chapter_ranges[1][1], chapter_ranges[1][0] + max(15.0, shorts_max_sec - cta_dur - 0.5)), script.part2_hook or "PART 2 • WATCH FULL STORY"),
            ]
            for part_num, p_start, p_end, banner in part_specs:
                seg_dur = max(12.0, p_end - p_start)
                part_wav = work_dir / f"short_part{part_num}_audio.wav"
                if cta_dur > 0.5 and cta_wav.exists():
                    seg_wav = work_dir / f"short_part{part_num}_seg.wav"
                    subprocess.run(
                        ["ffmpeg", "-y", "-ss", str(round(p_start, 2)), "-t", str(round(seg_dur, 2)), "-i", str(master_wav), "-ar", "44100", "-ac", "2", str(seg_wav)],
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
                    )
                    cta_44k = work_dir / "short_outro_cta_44k.wav"
                    if not cta_44k.exists():
                        subprocess.run(
                            ["ffmpeg", "-y", "-i", str(cta_wav), "-ar", "44100", "-ac", "2", str(cta_44k)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
                        )
                    p_txt = work_dir / f"short_part{part_num}_concat.txt"
                    p_txt.write_text(f"file '{seg_wav.resolve().as_posix()}'\nfile '{cta_44k.resolve().as_posix()}'\n", encoding="utf-8")
                    subprocess.run(
                        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(p_txt), "-c:a", "pcm_s16le", str(part_wav)],
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
                    )
                    p_dur = seg_dur + cta_dur
                else:
                    subprocess.run(
                        ["ffmpeg", "-y", "-ss", str(round(p_start, 2)), "-t", str(round(seg_dur, 2)), "-i", str(master_wav), "-ar", "44100", "-ac", "2", str(part_wav)],
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
                    )
                    p_dur = seg_dur

                sh_ass = work_dir / f"short_part{part_num}.ass"
                self._write_ass_captions(
                    sh_ass,
                    word_ts,
                    play_res_x=1080,
                    play_res_y=1920,
                    font_size=68,
                    words_per_group=3,
                    margin_v=360,
                    top_banner=f"{banner}  |  FULL ON CHANNEL",
                    banner_duration=max(4.0, p_dur - 4.2),
                    window_start=p_start,
                    window_end=p_end,
                    outro_cta="FULL STORY ON MY CHANNEL ->",
                    outro_cta_duration=max(3.8, cta_dur + 0.5),
                )
                sh_out = self.output_dir / f"story_part{part_num}_{script.story_id}.mp4"
                sh_ass_esc = sh_ass.resolve().as_posix().replace(":", "\\:")
                gp_offset = (part_num - 1) * 40.0
                subprocess.run(
                    [
                        "ffmpeg", "-y",
                        "-stream_loop", "-1", "-ss", str(gp_offset), "-i", str(gp_file),
                        "-i", str(part_wav),
                        "-t", str(round(p_dur, 2)),
                        "-vf", f"scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,drawbox=x=0:y=0:w=iw:h=ih:color=black@0.18:t=fill,ass='{sh_ass_esc}'",
                        "-af", "alimiter=limit=0.84:attack=5:release=50",
                        "-map", "0:v", "-map", "1:a",
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-r", "30",
                        "-c:a", "aac", "-b:a", "192k",
                        "-shortest",
                        str(sh_out),
                    ],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300,
                )
                sh_qa = self.qa.inspect_rendered_video(str(sh_out), ass_subtitle_path=str(sh_ass), expected_aspect="9:16", clip_key=f"{script.story_id}_p{part_num}", style_profile="story_short_teaser") if sh_out.exists() else {"verdict": "FAIL", "issues": ["render_missing"]}
                shorts_out.append({
                    "part": part_num,
                    "filename": sh_out.name,
                    "path": str(sh_out),
                    "duration_sec": round(_ffprobe_duration(sh_out), 2) if sh_out.exists() else 0.0,
                    "size_mb": round(sh_out.stat().st_size / (1024 * 1024), 2) if sh_out.exists() else 0.0,
                    "banner": banner,
                    "outro_cta": cta_spoken,
                    "qa_verdict": sh_qa.get("verdict"),
                })

        tuner_meta = self.tuner.load_profile()
        package = {
            "story_id": script.story_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "title": script.title,
            "style": script.style,
            "content_tier": "experimental",
            "experiment_track": "experimental_news" if script.style == "verified_news_story" else "experimental_storytime",
            "replaces_default_clips": False,
            "source_type": script.source_type,
            "source_ref": script.source_ref,
            "corroborating_sources": script.corroborating_sources,
            "corroborating_urls": script.corroborating_urls,
            "tuning_version": tuner_meta.get("version", "story_tune_v1"),
            "evidence_tier": tuner_meta.get("evidence_tier", "cold_start"),
            "word_count": script.word_count,
            "chapters": [asdict(c) for c in script.chapters],
            "gameplay": {
                "title": gp_info.get("title"),
                "video_id": gp_info.get("video_id"),
                "verification": gp_info.get("verification"),
            },
            "longform": {
                "filename": lf_out.name,
                "path": str(lf_out),
                "duration_sec": round(_ffprobe_duration(lf_out), 2) if lf_out.exists() else 0.0,
                "size_mb": round(lf_out.stat().st_size / (1024 * 1024), 2) if lf_out.exists() else 0.0,
                "qa_verdict": lf_qa.get("verdict"),
                "qa_issues": lf_qa.get("issues", []),
            },
            "shorts_parts": shorts_out,
            "staggered_publish_schedule": self.build_staggered_schedule(
                stagger_hours=stagger_hours,
                shorts_count=len(shorts_out),
            ),
            "elapsed_sec": round(time.time() - t0, 1),
        }

        self._persist_package(package)
        return package

    @staticmethod
    def _persist_package(package: Dict[str, Any]) -> None:
        items: List[Dict[str, Any]] = []
        if STORY_LOG_PATH.exists():
            try:
                loaded = json.loads(STORY_LOG_PATH.read_text(encoding="utf-8"))
                if isinstance(loaded, list):
                    items = loaded
            except Exception:
                pass
        items.append(package)
        items = items[-50:]
        STORY_LOG_PATH.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")

    @staticmethod
    def list_packages(limit: int = 20) -> List[Dict[str, Any]]:
        if not STORY_LOG_PATH.exists():
            return []
        try:
            loaded = json.loads(STORY_LOG_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                return list(reversed(loaded[-limit:]))
        except Exception:
            pass
        return []
