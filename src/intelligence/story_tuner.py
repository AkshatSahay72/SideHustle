"""Adaptive Story Response Tuner & Multi-Source Verified News Gate.

Closes the feedback loop for gameplay + monologue story videos (`longform` + `Part 1`/`Part 2` Shorts):
1. Observes real performance from `logs/growth_intelligence.db` (`analytics_snapshots`)
   matched against packages in `logs/story_monologues.json` (zero duplicate DBs).
2. Tunes future story scripts dynamically:
   - target word count & Kokoro TTS speed
   - opening hook guidance & chapter pacing
   - style exploration weights (`spicy_story`, `motivation`, `verified_news_story`)
   - custom user tuning notes
3. Enforces a strict ANTI-FAKE-NEWS gate when mixing breaking news into story monologues:
   - Requires `verified=True`, `verification_status="corroborated"`
   - Requires >= 2 DISTINCT independent source names
   - Requires >= 2 DISTINCT URL domains (so two articles on the same site never count twice)
   - Never fabricates or extrapolates beyond corroborated reports.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from src.analytics.growth_db import GROWTH_DB_PATH
from src.utils.config import LOGS_DIR
from src.utils.logger import logger

STORY_LOG_PATH = LOGS_DIR / "story_monologues.json"
STORY_TUNING_PATH = LOGS_DIR / "story_tuning_profile.json"
URGENT_NEWS_PATH = LOGS_DIR / "urgent_news_queue.json"

DEFAULT_TUNING_PROFILE: Dict[str, Any] = {
    "version": "story_tune_v1",
    "updated_at": "",
    "evidence_tier": "cold_start",
    "observed_videos": 0,
    "preferred_style_weights": {
        "spicy_story": 0.52,
        "motivation": 0.36,
        "verified_news_story": 0.12,
    },
    "target_words_per_min": 170,
    "tts_speed": 0.95,
    "shorts_part_max_sec": 56.0,
    "hook_guidance": (
        "Open in the first sentence with a concrete curiosity gap or unexpected detail. "
        "End Chapter 1 and Chapter 2 right before the reveal so Part 1 and Part 2 Shorts drive clicks to the full story."
    ),
    "style_stats": {},
    "user_notes": [],
    "observations": [],
}


def _extract_domain(url: str) -> str:
    try:
        host = (urlparse(url).netloc or "").lower().strip()
        if host.startswith("www."):
            host = host[4:]
        return host
    except Exception:
        return ""


def _headline_key(title: str) -> frozenset[str]:
    stop = {"the", "and", "for", "with", "that", "from", "into", "over", "after", "near", "kills", "killed", "least", "new"}
    words = re.findall(r"[a-z0-9]{4,}", (title or "").lower())
    return frozenset(w for w in words if w not in stop)


class StoryResponseTuner:
    """Observes story-video performance, tunes story generation, and gates verified news."""

    def __init__(
        self,
        *,
        db_path: Optional[Path] = None,
        story_log_path: Optional[Path] = None,
        tuning_path: Optional[Path] = None,
        urgent_news_path: Optional[Path] = None,
    ):
        self.db_path = Path(db_path or GROWTH_DB_PATH)
        self.story_log_path = Path(story_log_path or STORY_LOG_PATH)
        self.tuning_path = Path(tuning_path or STORY_TUNING_PATH)
        self.urgent_news_path = Path(urgent_news_path or URGENT_NEWS_PATH)

    def load_profile(self) -> Dict[str, Any]:
        if self.tuning_path.exists():
            try:
                loaded = json.loads(self.tuning_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    merged = dict(DEFAULT_TUNING_PROFILE)
                    merged.update(loaded)
                    return merged
            except Exception as e:
                logger.debug(f"[StoryTuner] Failed reading profile ({e}); using default.")
        return dict(DEFAULT_TUNING_PROFILE)

    def save_profile(self, profile: Dict[str, Any]) -> Dict[str, Any]:
        profile["updated_at"] = datetime.now(timezone.utc).isoformat()
        self.tuning_path.parent.mkdir(parents=True, exist_ok=True)
        self.tuning_path.write_text(json.dumps(profile, indent=2, ensure_ascii=False), encoding="utf-8")
        return profile

    def add_user_note(self, note: str) -> Dict[str, Any]:
        cleaned = re.sub(r"\s+", " ", (note or "").strip())[:240]
        profile = self.load_profile()
        if cleaned:
            notes = list(profile.get("user_notes") or [])
            notes.append({"text": cleaned, "added_at": datetime.now(timezone.utc).isoformat()})
            profile["user_notes"] = notes[-10:]
        return self.save_profile(profile)

    # ------------------------------------------------------------------
    # 1. Multi-Source Anti-Fake-News Gate
    # ------------------------------------------------------------------
    @staticmethod
    def validate_news_item(item: Dict[str, Any]) -> Dict[str, Any]:
        """Strictly validates that a news item is corroborated across >=2 distinct sources & domains."""
        if not isinstance(item, dict):
            return {"ok": False, "reason": "invalid_record"}
        if not item.get("verified") or str(item.get("verification_status") or "").lower() != "corroborated":
            return {"ok": False, "reason": "not_corroborated"}

        sources = sorted({str(s).strip().lower() for s in (item.get("corroborating_sources") or []) if str(s).strip()})
        urls = [str(u).strip() for u in (item.get("urls") or []) if str(u).strip()]
        domains = sorted({d for d in (_extract_domain(u) for u in urls) if d})

        if len(sources) < 2:
            return {"ok": False, "reason": f"insufficient_sources ({len(sources)}/2)"}
        if len(domains) < 2:
            return {"ok": False, "reason": f"insufficient_independent_domains ({len(domains)}/2)"}

        return {
            "ok": True,
            "sources": sources,
            "domains": domains,
            "urls": urls[:6],
            "title": str(item.get("title") or "").strip(),
            "summary": str(item.get("summary") or "").strip(),
            "trend_id": str(item.get("trend_id") or "").strip(),
            "detected_at": str(item.get("detected_at") or "").strip(),
        }

    def list_verified_news_candidates(self, limit: int = 8) -> List[Dict[str, Any]]:
        """Returns deduplicated, strictly multi-source-verified news items ready for storytelling."""
        if not self.urgent_news_path.exists():
            return []
        try:
            raw_items = json.loads(self.urgent_news_path.read_text(encoding="utf-8"))
            if not isinstance(raw_items, list):
                return []
        except Exception:
            return []

        valid: List[Dict[str, Any]] = []
        seen_keys: List[frozenset[str]] = []
        for item in raw_items:
            chk = self.validate_news_item(item)
            if not chk["ok"]:
                continue
            hk = _headline_key(chk["title"])
            if hk and any(len(hk & sk) >= 2 for sk in seen_keys):
                continue
            seen_keys.append(hk)
            valid.append(chk)
            if len(valid) >= limit:
                break
        return valid

    def get_verified_news_seed(self) -> Optional[Dict[str, Any]]:
        """Returns the top deduplicated multi-source-verified news story, or None if unavailable."""
        items = self.list_verified_news_candidates(limit=1)
        return items[0] if items else None

    # ------------------------------------------------------------------
    # 2. Audience Observation & Adaptive Tuning Loop
    # ------------------------------------------------------------------
    def _load_story_packages(self) -> List[Dict[str, Any]]:
        if not self.story_log_path.exists():
            return []
        try:
            data = json.loads(self.story_log_path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _query_analytics_for_videos(self, video_ids: List[str]) -> Dict[str, Dict[str, float]]:
        """Reads latest snapshot per video_id from `logs/growth_intelligence.db` (read-only)."""
        clean_ids = [v for v in video_ids if v]
        if not clean_ids or not self.db_path.exists():
            return {}
        out: Dict[str, Dict[str, float]] = {}
        try:
            conn = sqlite3.connect(str(self.db_path), timeout=10.0)
            conn.row_factory = sqlite3.Row
            placeholders = ",".join("?" for _ in clean_ids)
            rows = conn.execute(
                f"""
                SELECT video_id, views, likes, comments, shares, subscribers_gained, avg_pct_viewed
                FROM analytics_snapshots
                WHERE video_id IN ({placeholders})
                ORDER BY captured_at ASC
                """,
                clean_ids,
            ).fetchall()
            conn.close()
            for r in rows:
                out[str(r["video_id"])] = {
                    "views": float(r["views"] or 0.0),
                    "likes": float(r["likes"] or 0.0),
                    "comments": float(r["comments"] or 0.0),
                    "shares": float(r["shares"] or 0.0),
                    "subs": float(r["subscribers_gained"] or 0.0),
                    "retention": float(r["avg_pct_viewed"] or 0.0),
                }
        except Exception as e:
            logger.debug(f"[StoryTuner] Analytics read skipped: {e}")
        return out

    def observe_and_tune(self) -> Dict[str, Any]:
        """
        Observes all recorded story packages, joins any YouTube analytics snapshots,
        updates style weights / pacing / hook guidance safely (no overreaction to <3 videos),
        and persists `logs/story_tuning_profile.json`.
        """
        profile = self.load_profile()
        packages = self._load_story_packages()

        vid_ids: List[str] = []
        for p in packages:
            lf_vid = str((p.get("longform") or {}).get("youtube_video_id") or "")
            if lf_vid:
                vid_ids.append(lf_vid)
            for sp in (p.get("shorts_parts") or []):
                sv = str(sp.get("youtube_video_id") or "")
                if sv:
                    vid_ids.append(sv)

        analytics_map = self._query_analytics_for_videos(vid_ids)

        style_buckets: Dict[str, List[Dict[str, float]]] = {}
        observations: List[str] = []
        observed_count = 0

        for p in packages:
            style = str(p.get("style") or "spicy_story")
            metrics_list: List[Dict[str, float]] = []
            lf_vid = str((p.get("longform") or {}).get("youtube_video_id") or "")
            if lf_vid in analytics_map:
                metrics_list.append(analytics_map[lf_vid])
            for sp in (p.get("shorts_parts") or []):
                sv = str(sp.get("youtube_video_id") or "")
                if sv in analytics_map:
                    metrics_list.append(analytics_map[sv])
            if metrics_list:
                observed_count += 1
                style_buckets.setdefault(style, []).extend(metrics_list)

        style_stats: Dict[str, Dict[str, float]] = {}
        for st, rows in style_buckets.items():
            views = sum(r["views"] for r in rows)
            eng = sum(r["likes"] + r["comments"] * 2.0 + r["shares"] * 3.0 for r in rows)
            subs = sum(r["subs"] for r in rows)
            ret_vals = [r["retention"] for r in rows if r["retention"] > 0]
            avg_ret = round(sum(ret_vals) / len(ret_vals), 1) if ret_vals else 0.0
            eng_rate = round((eng / views) * 100.0, 2) if views > 0 else 0.0
            score = round(min(100.0, avg_ret * 0.6 + eng_rate * 4.0 + (subs / max(1.0, views / 1000.0)) * 3.0), 1)
            style_stats[st] = {
                "samples": len(rows),
                "views": round(views, 1),
                "engagement_rate_pct": eng_rate,
                "avg_retention_pct": avg_ret,
                "subs_gained": round(subs, 1),
                "response_score": score,
            }

        # Evidence-based adaptation (avoid overreacting to 1 video)
        if observed_count >= 3 and style_stats:
            evidence_tier = "validated" if observed_count >= 8 else "emerging"
            weights = dict(DEFAULT_TUNING_PROFILE["preferred_style_weights"])
            for st, info in style_stats.items():
                if info["samples"] >= 2:
                    factor = 0.75 + min(0.75, info["response_score"] / 80.0)
                    weights[st] = round(max(0.10, weights.get(st, 0.20) * factor), 3)
            tot = sum(weights.values()) or 1.0
            norm_w = {k: round(v / tot, 3) for k, v in weights.items()}
            # Hard ceiling: news stories stay occasional (never more than 20% of story mix)
            if norm_w.get("verified_news_story", 0.0) > 0.20:
                excess = norm_w["verified_news_story"] - 0.20
                norm_w["verified_news_story"] = 0.20
                norm_w["spicy_story"] = round(norm_w.get("spicy_story", 0.5) + excess * 0.6, 3)
                norm_w["motivation"] = round(norm_w.get("motivation", 0.3) + excess * 0.4, 3)
            profile["preferred_style_weights"] = norm_w

            # Tune pacing from average retention across all observed story videos
            all_rets = [s["avg_retention_pct"] for s in style_stats.values() if s["avg_retention_pct"] > 0]
            if all_rets:
                mean_ret = sum(all_rets) / len(all_rets)
                if mean_ret < 38.0:
                    profile["tts_speed"] = 1.00
                    profile["shorts_part_max_sec"] = 48.0
                    profile["hook_guidance"] = (
                        "Retention was low (<38%): open with the most shocking detail in the first 10 words, "
                        "cut backstory in half, and tighten sentences for faster momentum."
                    )
                    observations.append(f"Mean retention {mean_ret:.1f}% < 38% -> faster pacing (tts_speed=1.00, Shorts<=48s).")
                elif mean_ret >= 55.0:
                    profile["tts_speed"] = 0.94
                    profile["shorts_part_max_sec"] = 56.0
                    profile["hook_guidance"] = (
                        "Strong retention (>=55%): keep the suspenseful storytelling cadence, "
                        "deepen sensory details, and preserve cliffhanger pauses at chapter ends."
                    )
                    observations.append(f"Mean retention {mean_ret:.1f}% >= 55% -> preserve suspenseful pacing (tts_speed=0.94).")
        else:
            evidence_tier = "cold_start"
            observations.append(
                f"{len(packages)} story package(s) generated, {observed_count} with live YouTube analytics yet — "
                "using balanced defaults until >=3 videos have response data."
            )

        profile["observed_videos"] = observed_count
        profile["evidence_tier"] = evidence_tier
        profile["style_stats"] = style_stats
        profile["observations"] = observations
        profile["verified_news_available"] = len(self.list_verified_news_candidates(limit=10))
        return self.save_profile(profile)

    def get_prompt_directives(self, style: str) -> str:
        """Formats current learned response profile + user notes as concise LLM prompt guidance."""
        p = self.load_profile()
        lines = [f"ADAPTIVE TUNING ({p.get('evidence_tier', 'cold_start')}): {p.get('hook_guidance', '')}"]
        if style == "verified_news_story":
            lines.append("STRICT FACTUAL RULE: Use ONLY facts confirmed by the provided corroborating sources. Cite them naturally. Zero speculation or fabricated claims.")
        notes = [n.get("text", "") for n in (p.get("user_notes") or [])[-3:] if n.get("text")]
        if notes:
            lines.append("USER TUNING NOTES: " + " | ".join(notes))
        return "\n".join(lines)
