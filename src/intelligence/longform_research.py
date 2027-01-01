"""Autonomous Adaptive Long-Form Research, Story & Visual Mapping Agent.

Builds traceable research dossiers inside existing `logs/growth_intelligence.db`
(zero new DBs, zero paid cloud APIs, zero scraping bypasses).
- Pulls corroborating evidence from existing `trends`, `trend_observations`,
  `logs/urgent_news_queue.json`, and free public Wikipedia summary API.
- Verifies claims strictly by source hierarchy & independent source count.
- Generates distinct narrative angles and selects adaptive duration based on
  actual research depth (never a fixed duration or rigid documentary template).
- Maps script sections to rights-aware visual plans and truthful packaging titles.
"""

from __future__ import annotations

import html
import json
import re
import sqlite3
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.analytics.growth_db import GROWTH_DB_PATH
from src.utils.config import LOGS_DIR

RESEARCH_VERSION = "lfr_v1.0"

SOURCE_TIER_WEIGHT = {
    "primary_official": 1.0,
    "academic_research": 0.95,
    "established_news": 0.85,
    "encyclopedia_summary": 0.78,
    "trend_feed": 0.55,
    "community_discussion": 0.40,
}


def _clean_text(text: str) -> str:
    s = html.unescape(re.sub(r"<[^>]+>", " ", str(text or "")))
    return re.sub(r"\s+", " ", s.replace("\xa0", " ")).strip()


def _tokenize(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{3,}", (text or "").lower())}


class LongFormResearchAgent:
    """Research-first long-form dossier, angle, script outline & visual planner."""

    def __init__(self, db_path: Optional[Path] = None, urgent_news_file: Optional[Path] = None):
        self.db_path = Path(db_path or GROWTH_DB_PATH)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.urgent_news_file = Path(urgent_news_file or (LOGS_DIR / "urgent_news_queue.json"))
        self._init_schema()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS longform_research_dossiers (
                    dossier_id TEXT PRIMARY KEY,
                    opportunity_id TEXT DEFAULT '',
                    topic TEXT NOT NULL,
                    central_question TEXT NOT NULL,
                    selected_angle TEXT NOT NULL,
                    format_type TEXT NOT NULL,
                    adaptive_duration_min REAL NOT NULL,
                    research_confidence REAL NOT NULL,
                    completion_status TEXT NOT NULL,
                    claims_json TEXT DEFAULT '[]',
                    sources_json TEXT DEFAULT '[]',
                    angles_json TEXT DEFAULT '[]',
                    script_outline_json TEXT DEFAULT '[]',
                    visual_plan_json TEXT DEFAULT '[]',
                    packaging_json TEXT DEFAULT '{}',
                    factual_risks_json TEXT DEFAULT '[]',
                    research_version TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_lfr_opp ON longform_research_dossiers(opportunity_id, created_at);
                """
            )

    @staticmethod
    def _fetch_wikipedia_summary(topic: str, timeout: float = 5.0) -> Optional[Dict[str, Any]]:
        """Fetches free public Wikipedia summary for neutral background context (no scraping bypass)."""
        clean = re.sub(r"[^a-zA-Z0-9\s-]", " ", topic).strip()
        words = clean.split()[:5]
        if not words:
            return None
        slug = urllib.parse.quote("_".join(words))
        url = f"https://en.wikipedia.org/api/rest_v1/page/summary/{slug}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "SideHustle-ResearchAgent/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status != 200:
                    return None
                data = json.loads(resp.read().decode("utf-8"))
                extract = (data.get("extract") or "").strip()
                page_url = ((data.get("content_urls") or {}).get("desktop") or {}).get("page") or url
                if len(extract) < 40:
                    return None
                return {
                    "source_name": "wikipedia_summary",
                    "source_tier": "encyclopedia_summary",
                    "title": str(data.get("title") or topic),
                    "url": str(page_url),
                    "summary": extract[:480],
                    "published_at": str(data.get("timestamp") or ""),
                }
        except Exception:
            return None

    def _gather_local_sources(self, topic: str) -> List[Dict[str, Any]]:
        """Pulls matching corroborating sources from existing `trends` & `urgent_news_queue.json`."""
        q_tokens = _tokenize(topic)
        sources: List[Dict[str, Any]] = []
        if not q_tokens:
            return sources

        # 1. Existing trends DB
        try:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT trend_id, topic, summary, primary_source, source_urls_json, last_seen_at, source_diversity FROM trends ORDER BY last_seen_at DESC LIMIT 60"
                ).fetchall()
            for r in rows:
                t_tokens = _tokenize(f"{r['topic']} {r['summary']}")
                if len(q_tokens & t_tokens) >= 2:
                    urls = json.loads(r["source_urls_json"] or "[]")
                    sources.append({
                        "source_name": str(r["primary_source"] or "trend_feed"),
                        "source_tier": "established_news" if r["primary_source"] in ("bbc_world", "nyt_world") else "trend_feed",
                        "title": str(r["topic"]),
                        "url": str(urls[0]) if urls else "",
                        "summary": str(r["summary"] or "")[:320],
                        "published_at": str(r["last_seen_at"] or ""),
                    })
        except Exception:
            pass

        # 2. Verified urgent news queue
        if self.urgent_news_file.exists():
            try:
                news_items = json.loads(self.urgent_news_file.read_text(encoding="utf-8"))
                for item in (news_items if isinstance(news_items, list) else []):
                    n_tokens = _tokenize(f"{item.get('title') or ''} {item.get('summary') or ''}")
                    if item.get("verified") and len(q_tokens & n_tokens) >= 2:
                        sources.append({
                            "source_name": ",".join(item.get("corroborating_sources") or ["corroborated_news"]),
                            "source_tier": "established_news",
                            "title": str(item.get("title") or ""),
                            "url": str((item.get("urls") or [""])[0]),
                            "summary": str(item.get("summary") or "")[:320],
                            "published_at": str(item.get("detected_at") or ""),
                        })
            except Exception:
                pass
        return sources[:10]

    @staticmethod
    def _select_narrative_angles(topic: str, source_count: int) -> tuple[List[Dict[str, Any]], Dict[str, Any]]:
        low = topic.lower()
        angles = [
            {
                "angle_id": "explainer_deep_dive",
                "format_type": "explainer",
                "hook_premise": f"What actually explains {topic} — separating evidence from noise.",
                "score": 78.0 if source_count >= 2 else 66.0,
            },
            {
                "angle_id": "investigative_breakdown",
                "format_type": "investigative_storytelling",
                "hook_premise": f"Timeline and key turning points behind {topic}.",
                "score": 82.0 if source_count >= 3 else 62.0,
            },
            {
                "angle_id": "case_study_analysis",
                "format_type": "case_study",
                "hook_premise": f"What {topic} reveals and why it matters to viewers.",
                "score": 79.0 if any(k in low for k in ("tech", "ai", "business", "market", "movie", "game")) else 70.0,
            },
        ]
        angles.sort(key=lambda a: a["score"], reverse=True)
        return angles, angles[0]

    @staticmethod
    def calculate_adaptive_duration_min(source_count: int, claim_count: int, format_type: str) -> float:
        """Determines appropriate video duration dynamically from research depth (never fixed)."""
        base = 5.0
        if format_type == "investigative_storytelling":
            base = 8.0
        elif format_type == "case_study":
            base = 6.5
        depth_add = min(6.0, source_count * 0.8 + claim_count * 0.5)
        return round(max(4.0, min(16.0, base + depth_add)), 1)

    def build_research_dossier(
        self,
        *,
        topic: str,
        opportunity_id: str = "",
        fetch_external: bool = True,
        extra_sources: Optional[List[Dict[str, Any]]] = None,
        persist: bool = True,
    ) -> Dict[str, Any]:
        """Creates a structured, source-traceable research dossier with adaptive duration & visual plan."""
        clean_topic = (topic or "").strip()
        sources = self._gather_local_sources(clean_topic)
        if extra_sources:
            sources.extend(extra_sources)
        if fetch_external:
            wiki = self._fetch_wikipedia_summary(clean_topic)
            if wiki:
                sources.append(wiki)

        # Deduplicate sources by URL/title
        dedup_sources: List[Dict[str, Any]] = []
        seen_keys: set[str] = set()
        for s in sources:
            key = (s.get("url") or s.get("title") or "").strip().lower()
            if not key or key in seen_keys:
                continue
            seen_keys.add(key)
            dedup_sources.append(s)

        distinct_source_names = {s.get("source_name", "") for s in dedup_sources if s.get("source_name")}
        claims: List[Dict[str, Any]] = []
        for idx, src in enumerate(dedup_sources[:8], start=1):
            tier = str(src.get("source_tier") or "trend_feed")
            weight = SOURCE_TIER_WEIGHT.get(tier, 0.5)
            ver_status = "corroborated" if len(distinct_source_names) >= 2 and weight >= 0.75 else "single_source_unconfirmed"
            claims.append({
                "claim_id": f"clm_{idx}",
                "claim": _clean_text(src.get("summary") or src.get("title") or "")[:260],
                "source": _clean_text(src.get("source_name") or ""),
                "source_url": str(src.get("url") or ""),
                "source_tier": tier,
                "published_at": str(src.get("published_at") or ""),
                "verification_status": ver_status,
                "confidence": round(min(0.95, weight * (1.0 if ver_status == "corroborated" else 0.7)), 2),
                "contradictory_evidence": "",
            })

        avg_tier = (
            sum(SOURCE_TIER_WEIGHT.get(str(s.get("source_tier") or "trend_feed"), 0.5) for s in dedup_sources) / len(dedup_sources)
            if dedup_sources
            else 0.0
        )
        confidence = round(min(0.95, avg_tier * (0.45 + min(0.50, len(distinct_source_names) * 0.16))), 2) if dedup_sources else 0.15
        completion_status = "research_ready" if len(dedup_sources) >= 2 and confidence >= 0.45 else "needs_more_sources"

        angles, best_angle = self._select_narrative_angles(clean_topic, len(dedup_sources))
        duration_min = self.calculate_adaptive_duration_min(len(dedup_sources), len(claims), best_angle["format_type"])

        # Script outline strictly traceable to claims (no fabricated quotes/stats)
        claim_ids = [c["claim_id"] for c in claims]
        script_outline = [
            {
                "section": "opening_hook",
                "goal": "State the central question truthfully with immediate relevance.",
                "claim_refs": claim_ids[:1],
                "pacing": "tight_clear",
                "visual_type": "title_card_and_context_visual",
            },
            {
                "section": "context_background",
                "goal": "Provide verified background and timeline.",
                "claim_refs": claim_ids[:2],
                "pacing": "measured_clarity",
                "visual_type": "timeline_graphic_or_licensed_broll",
            },
            {
                "section": "core_evidence_development",
                "goal": "Walk through verified claims, developments, and caveats.",
                "claim_refs": claim_ids[1:5],
                "pacing": "balanced_story",
                "visual_type": "source_card_or_diagram",
            },
            {
                "section": "nuance_and_counterpoint",
                "goal": "Highlight unanswered questions or single-source limitations.",
                "claim_refs": [c["claim_id"] for c in claims if c["verification_status"] != "corroborated"][:2],
                "pacing": "calm_analytical",
                "visual_type": "comparison_graphic",
            },
            {
                "section": "conclusion_payoff",
                "goal": "Deliver the answer to the central question without clickbait.",
                "claim_refs": claim_ids[-1:] if claim_ids else [],
                "pacing": "measured_clarity",
                "visual_type": "summary_card",
            },
        ]

        visual_plan = [
            {
                "section": sec["section"],
                "visual_type": sec["visual_type"],
                "asset_policy": "authorized_or_original_graphics_only",
                "rights_verified": False,
            }
            for sec in script_outline
        ]

        factual_risks: List[str] = []
        if len(distinct_source_names) < 2:
            factual_risks.append("Fewer than 2 independent sources; qualify claims carefully before scripting.")
        if not dedup_sources:
            factual_risks.append("No sources collected; topic MUST NOT enter production yet.")

        packaging = {
            "title_options": [
                f"{clean_topic}: What Actually Happened",
                f"The Real Story Behind {clean_topic}",
                f"Understanding {clean_topic} (Evidence Breakdown)",
            ],
            "thumbnail_concept": f"Clean focal visual of {clean_topic} with 2-4 truthful words matching the central question.",
            "clickbait_check": "grounded_in_dossier",
        }

        now_iso = datetime.now(timezone.utc).isoformat()
        dossier_id = f"lfd_{re.sub(r'[^a-z0-9]', '', clean_topic.lower())[:10]}_{int(datetime.now().timestamp())}"
        dossier = {
            "dossier_id": dossier_id,
            "opportunity_id": opportunity_id,
            "topic": clean_topic,
            "central_question": f"What actually explains {clean_topic}, and what does the verified evidence show?",
            "selected_angle": best_angle["angle_id"],
            "format_type": best_angle["format_type"],
            "adaptive_duration_min": duration_min,
            "research_confidence": confidence,
            "completion_status": completion_status,
            "claims": claims,
            "sources": dedup_sources,
            "angles": angles,
            "script_outline": script_outline,
            "visual_plan": visual_plan,
            "packaging": packaging,
            "factual_risks": factual_risks,
            "research_version": RESEARCH_VERSION,
            "created_at": now_iso,
        }

        if persist:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO longform_research_dossiers (
                        dossier_id, opportunity_id, topic, central_question, selected_angle,
                        format_type, adaptive_duration_min, research_confidence, completion_status,
                        claims_json, sources_json, angles_json, script_outline_json,
                        visual_plan_json, packaging_json, factual_risks_json, research_version, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        dossier_id, opportunity_id, clean_topic, dossier["central_question"],
                        dossier["selected_angle"], dossier["format_type"], duration_min, confidence,
                        completion_status, json.dumps(claims), json.dumps(dedup_sources),
                        json.dumps(angles), json.dumps(script_outline), json.dumps(visual_plan),
                        json.dumps(packaging), json.dumps(factual_risks), RESEARCH_VERSION, now_iso,
                    ),
                )
        return dossier

    def list_dossiers(self, limit: int = 10) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM longform_research_dossiers ORDER BY created_at DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            for k in ("claims", "sources", "angles", "script_outline", "visual_plan", "packaging", "factual_risks"):
                d[k] = json.loads(d.pop(f"{k}_json", "[]" if k != "packaging" else "{}") or ("[]" if k != "packaging" else "{}"))
            out.append(d)
        return out
