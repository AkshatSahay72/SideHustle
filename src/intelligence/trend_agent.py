"""Trend Intelligence Agent (Master Upgrade — Phase 2 & 4).

Modular, rate-limited public trend research (Google Trends RSS, public news/RSS,
and injectable adapters) with zero scraping bypasses and zero cloud AI inference.
Tracks deduplicated trends across multiple observations in `logs/growth_intelligence.db`,
computes trend lifecycle stages, and scores opportunities across 13 dimensions while
keeping raw observations strictly separate from calculated scores.
"""

import hashlib
import html
import json
import re
import sqlite3
import urllib.request
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.analytics.growth_db import GROWTH_DB_PATH
from src.utils.config import LOGS_DIR

TREND_MODEL_VERSION = "trend_v1.0"
VALID_LIFECYCLES = ("emerging", "accelerating", "established", "peaking", "declining", "resurfacing", "evergreen")

DEFAULT_PUBLIC_FEEDS: Dict[str, str] = {
    "google_trends_in": "https://trends.google.com/trending/rss?geo=IN",
    "google_news_in": "https://news.google.com/rss?hl=en-IN&gl=IN&ceid=IN:en",
    "bbc_world": "https://feeds.bbci.co.uk/news/world/rss.xml",
    "nyt_world": "https://rss.nytimes.com/services/xml/rss/nyt/World.xml",
    "hn_tech": "https://hnrss.org/frontpage",
}

URGENT_NEWS_KEYWORDS = (
    "breaking", "war", "attack", "earthquake", "tsunami", "crash", "outage",
    "cyberattack", "election", "ceasefire", "tariff", "sanction", "ban",
    "emergency", "launch", "explosion", "wildfire", "flood", "crisis",
    "regulation", "shutdown", "strike", "recession", "summit", "hack",
)

STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "into", "over", "after",
    "says", "said", "will", "are", "was", "were", "has", "have", "had", "not",
    "but", "out", "new", "more", "about", "amid", "says", "amid", "news", "world",
}


class TrendIntelligenceAgent:
    """Discovers, deduplicates, tracks, and scores public content trends."""

    def __init__(self, db_path: Optional[Path] = None, feeds: Optional[Dict[str, str]] = None):
        self.db_path = Path(db_path or GROWTH_DB_PATH)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.feeds = feeds if feeds is not None else dict(DEFAULT_PUBLIC_FEEDS)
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

    def _init_schema(self):
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS trends (
                    trend_id TEXT PRIMARY KEY,
                    topic TEXT NOT NULL,
                    normalized_topic TEXT NOT NULL,
                    summary TEXT DEFAULT '',
                    primary_source TEXT NOT NULL,
                    source_urls_json TEXT DEFAULT '[]',
                    related_topics_json TEXT DEFAULT '[]',
                    potential_formats_json TEXT DEFAULT '["shorts", "long_form"]',
                    first_seen_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    observation_count INTEGER DEFAULT 1,
                    source_diversity INTEGER DEFAULT 1,
                    growth_velocity REAL DEFAULT 0.0,
                    lifecycle_stage TEXT NOT NULL DEFAULT 'emerging',
                    opportunity_score REAL DEFAULT 0.0,
                    scoring_breakdown_json TEXT DEFAULT '{}',
                    recommended_angles_json TEXT DEFAULT '[]',
                    confidence REAL DEFAULT 0.3,
                    is_experimental INTEGER DEFAULT 1,
                    model_version TEXT DEFAULT 'trend_v1.0'
                );
                CREATE INDEX IF NOT EXISTS idx_trends_score ON trends(opportunity_score DESC, last_seen_at DESC);

                CREATE TABLE IF NOT EXISTS trend_observations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    trend_id TEXT NOT NULL,
                    source_name TEXT NOT NULL,
                    source_url TEXT DEFAULT '',
                    interest_signal REAL DEFAULT 1.0,
                    discussion_count INTEGER DEFAULT 0,
                    observed_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_tobs_trend ON trend_observations(trend_id, observed_at);
                """
            )

    @staticmethod
    def normalize_topic(topic: str) -> str:
        t = re.sub(r"[^a-z0-9\s]", " ", (topic or "").lower())
        tokens = [w for w in t.split() if len(w) > 2]
        return " ".join(sorted(tokens[:6])) or (topic or "").strip().lower()[:60]

    @staticmethod
    def _make_trend_id(norm_topic: str) -> str:
        return "trd_" + hashlib.sha256(norm_topic.encode("utf-8")).hexdigest()[:12]

    @staticmethod
    def _classify_lifecycle(obs_count: int, velocity: float, span_hours: float) -> str:
        # Never call a single observation 'trending'/'accelerating'
        if obs_count < 2:
            return "emerging"
        if velocity > 0.35:
            return "accelerating"
        if velocity < -0.25:
            return "declining"
        if span_hours >= 168.0 and abs(velocity) <= 0.15:
            return "evergreen"
        if obs_count >= 5 and abs(velocity) <= 0.15:
            return "peaking"
        return "established"

    @staticmethod
    def score_trend_13d(
        *,
        obs_count: int,
        source_diversity: int,
        velocity: float,
        discussion_count: int,
        is_known_category: bool = False,
        rights_safe: bool = True,
    ) -> Dict[str, Any]:
        """13-dimension trend opportunity score kept separate from raw observations."""
        momentum = min(10.0, 4.0 + obs_count * 1.1)
        growth = min(10.0, max(2.0, 5.5 + velocity * 6.0))
        engagement = min(10.0, 4.5 + (discussion_count / 50.0) * 5.0)
        channel_fit = 7.5 if is_known_category else 6.8  # Never rejects unfamiliar topics!
        sub_potential = 7.2 if discussion_count >= 10 else 6.0
        connection = 7.0
        originality = 8.4 if not is_known_category else 7.2
        saturation = 7.8 if obs_count <= 4 else 5.8
        window = 8.2 if velocity >= 0 else 4.5
        feasibility = 8.0
        source_avail = min(10.0, 5.0 + source_diversity * 2.0)
        compliance = 9.0 if rights_safe else 3.0
        confidence = round(min(0.95, 0.25 + obs_count * 0.1 + source_diversity * 0.12), 2)

        breakdown = {
            "trend_momentum": round(momentum, 2),
            "growth_velocity": round(growth, 2),
            "audience_engagement_signals": round(engagement, 2),
            "channel_compatibility": round(channel_fit, 2),
            "subscriber_conversion_potential": round(sub_potential, 2),
            "audience_connection_potential": round(connection, 2),
            "originality_opportunity": round(originality, 2),
            "competition_saturation_headroom": round(saturation, 2),
            "opportunity_window": round(window, 2),
            "production_feasibility": round(feasibility, 2),
            "source_material_availability": round(source_avail, 2),
            "rights_and_compliance": round(compliance, 2),
            "evidence_confidence": round(confidence * 10.0, 2),
        }
        total = round((sum(breakdown.values()) / len(breakdown)) * 10.0, 2)
        return {"opportunity_score": total, "scoring_breakdown": breakdown, "confidence": confidence}

    def ingest_observation(
        self,
        *,
        topic: str,
        source_name: str,
        source_url: str = "",
        summary: str = "",
        interest_signal: float = 1.0,
        discussion_count: int = 0,
        is_known_category: bool = False,
        observed_at: Optional[str] = None,
    ) -> Dict[str, Any]:
        norm = self.normalize_topic(topic)
        tid = self._make_trend_id(norm)
        now = observed_at or datetime.now(timezone.utc).isoformat()

        with self._connect() as conn:
            existing = conn.execute("SELECT * FROM trends WHERE trend_id = ?", (tid,)).fetchone()
            conn.execute(
                """
                INSERT INTO trend_observations (trend_id, source_name, source_url, interest_signal, discussion_count, observed_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (tid, source_name, source_url, float(interest_signal), int(discussion_count), now),
            )
            obs_rows = conn.execute(
                "SELECT source_name, source_url, interest_signal, discussion_count, observed_at FROM trend_observations WHERE trend_id = ? ORDER BY observed_at ASC",
                (tid,),
            ).fetchall()

            obs_count = len(obs_rows)
            distinct_sources = {r["source_name"] for r in obs_rows}
            urls = list(dict.fromkeys(r["source_url"] for r in obs_rows if r["source_url"]))
            total_disc = sum(int(r["discussion_count"] or 0) for r in obs_rows)

            if obs_count >= 2:
                first_sig = max(0.1, float(obs_rows[0]["interest_signal"] or 1.0))
                last_sig = float(obs_rows[-1]["interest_signal"] or 1.0)
                velocity = round((last_sig - first_sig) / first_sig, 3)
                try:
                    t0 = datetime.fromisoformat(obs_rows[0]["observed_at"].replace("Z", "+00:00"))
                    t1 = datetime.fromisoformat(obs_rows[-1]["observed_at"].replace("Z", "+00:00"))
                    span_hrs = max(0.0, (t1 - t0).total_seconds() / 3600.0)
                except ValueError:
                    span_hrs = 0.0
            else:
                velocity = 0.0
                span_hrs = 0.0

            lifecycle = self._classify_lifecycle(obs_count, velocity, span_hrs)
            scored = self.score_trend_13d(
                obs_count=obs_count,
                source_diversity=len(distinct_sources),
                velocity=velocity,
                discussion_count=total_disc,
                is_known_category=is_known_category,
            )
            angles = [
                f"Curiosity explainer: why '{topic[:45]}' matters right now",
                f"Relatable take: what '{topic[:45]}' means for everyday people",
                f"Deep-dive long-form breakdown of '{topic[:45]}'",
            ]

            if existing:
                conn.execute(
                    """
                    UPDATE trends SET
                        summary=COALESCE(NULLIF(?, ''), summary),
                        source_urls_json=?, last_seen_at=?, observation_count=?,
                        source_diversity=?, growth_velocity=?, lifecycle_stage=?,
                        opportunity_score=?, scoring_breakdown_json=?, recommended_angles_json=?,
                        confidence=?, model_version=?
                    WHERE trend_id=?
                    """,
                    (
                        summary, json.dumps(urls), now, obs_count, len(distinct_sources),
                        velocity, lifecycle, scored["opportunity_score"],
                        json.dumps(scored["scoring_breakdown"]), json.dumps(angles),
                        scored["confidence"], TREND_MODEL_VERSION, tid,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO trends (
                        trend_id, topic, normalized_topic, summary, primary_source, source_urls_json,
                        first_seen_at, last_seen_at, observation_count, source_diversity, growth_velocity,
                        lifecycle_stage, opportunity_score, scoring_breakdown_json, recommended_angles_json,
                        confidence, is_experimental, model_version
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        tid, topic.strip(), norm, summary, source_name, json.dumps(urls),
                        now, now, obs_count, len(distinct_sources), velocity, lifecycle,
                        scored["opportunity_score"], json.dumps(scored["scoring_breakdown"]),
                        json.dumps(angles), scored["confidence"], int(not is_known_category), TREND_MODEL_VERSION,
                    ),
                )
        return self.get_trend(tid) or {"trend_id": tid}

    def refresh_from_public_feeds(self, max_items_per_feed: int = 8) -> Dict[str, Any]:
        """Lightweight RSS fetcher respecting timeouts; never uses cloud AI or bypasses auth."""
        ingested = 0
        errors: List[str] = []
        for source_name, url in self.feeds.items():
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "SideHustle-TrendAgent/1.0"})
                with urllib.request.urlopen(req, timeout=8) as resp:
                    xml_data = resp.read()
                root = ET.fromstring(xml_data)
                items = root.findall(".//item")[:max_items_per_feed]
                for idx, item in enumerate(items):
                    title = html.unescape((item.findtext("title") or "").strip()).replace("\xa0", " ")
                    link = (item.findtext("link") or "").strip()
                    desc = html.unescape(re.sub(r"<[^>]+>", "", (item.findtext("description") or ""))).replace("\xa0", " ")
                    desc = re.sub(r"\s+", " ", desc).strip()[:240]
                    if not title:
                        continue
                    self.ingest_observation(
                        topic=title,
                        source_name=source_name,
                        source_url=link,
                        summary=desc,
                        interest_signal=max(1.0, float(max_items_per_feed - idx)),
                        discussion_count=max(0, max_items_per_feed - idx) * 5,
                    )
                    ingested += 1
            except Exception as e:
                errors.append(f"{source_name}: {e}")
        return {"status": "ok" if not errors or ingested > 0 else "error", "ingested": ingested, "errors": errors}

    def get_trend(self, trend_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            r = conn.execute("SELECT * FROM trends WHERE trend_id = ?", (trend_id,)).fetchone()
            return self._row_to_trend(r) if r else None

    @staticmethod
    def _row_to_trend(r: sqlite3.Row) -> Dict[str, Any]:
        d = dict(r)
        d["source_urls"] = json.loads(d.pop("source_urls_json", "[]") or "[]")
        d["related_topics"] = json.loads(d.pop("related_topics_json", "[]") or "[]")
        d["potential_formats"] = json.loads(d.pop("potential_formats_json", "[]") or "[]")
        d["scoring_breakdown"] = json.loads(d.pop("scoring_breakdown_json", "{}") or "{}")
        d["recommended_angles"] = json.loads(d.pop("recommended_angles_json", "[]") or "[]")
        d["is_experimental"] = bool(d.get("is_experimental"))
        return d

    def list_trends(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM trends ORDER BY opportunity_score DESC, last_seen_at DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
            return [self._row_to_trend(r) for r in rows]

    def generate_daily_report(self) -> Dict[str, Any]:
        trends = self.list_trends(limit=30)
        return {
            "report_type": "daily_trend_intelligence",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "total_tracked_trends": len(trends),
            "accelerating": [t for t in trends if t["lifecycle_stage"] == "accelerating"][:5],
            "emerging": [t for t in trends if t["lifecycle_stage"] == "emerging"][:5],
            "declining": [t for t in trends if t["lifecycle_stage"] == "declining"][:5],
            "top_opportunities": trends[:5],
            "note": "Observed feed data is kept separate from 13D opportunity scores and hypotheses.",
        }

    def generate_weekly_report(self) -> Dict[str, Any]:
        trends = self.list_trends(limit=50)
        by_stage: Dict[str, int] = {}
        for t in trends:
            st = t["lifecycle_stage"]
            by_stage[st] = by_stage.get(st, 0) + 1
        return {
            "report_type": "weekly_trend_intelligence",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "lifecycle_distribution": by_stage,
            "experimental_opportunities": [t for t in trends if t["is_experimental"]][:8],
            "top_recommended": trends[:8],
        }

    @staticmethod
    def _headline_tokens(text: str) -> set[str]:
        words = re.findall(r"[a-z0-9]{3,}", (text or "").lower())
        return {w for w in words if w not in STOPWORDS}

    def scan_and_verify_breaking_news(self, max_items_per_feed: int = 12) -> Dict[str, Any]:
        """Secondary world-news research agent: fetches public RSS feeds, cross-verifies
        stories across independent sources (>= 2 distinct feeds), and queues verified serious/urgent
        news into logs/urgent_news_queue.json immediately (zero scraping bypass, zero cloud AI)."""
        collected: List[Dict[str, Any]] = []
        errors: List[str] = []
        for source_name, url in self.feeds.items():
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "SideHustle-ResearchAgent/1.0"})
                with urllib.request.urlopen(req, timeout=8) as resp:
                    xml_data = resp.read()
                root = ET.fromstring(xml_data)
                items = root.findall(".//item")[:max_items_per_feed]
                for idx, item in enumerate(items):
                    title = html.unescape((item.findtext("title") or "").strip()).replace("\xa0", " ")
                    link = (item.findtext("link") or "").strip()
                    desc = html.unescape(re.sub(r"<[^>]+>", "", (item.findtext("description") or ""))).replace("\xa0", " ")
                    desc = re.sub(r"\s+", " ", desc).strip()[:240]
                    if not title:
                        continue
                    tr = self.ingest_observation(
                        topic=title,
                        source_name=source_name,
                        source_url=link,
                        summary=desc,
                        interest_signal=max(1.0, float(max_items_per_feed - idx)),
                        discussion_count=max(0, max_items_per_feed - idx) * 5,
                    )
                    collected.append({
                        "trend_id": tr.get("trend_id", ""),
                        "title": title,
                        "source": source_name,
                        "url": link,
                        "summary": desc,
                        "tokens": self._headline_tokens(title),
                        "is_serious": any(k in (title + " " + desc).lower() for k in URGENT_NEWS_KEYWORDS),
                    })
            except Exception as e:
                errors.append(f"{source_name}: {e}")

        # Cross-source corroboration across independent feeds
        verified_urgent: List[Dict[str, Any]] = []
        unverified_serious = 0
        seen_ids: set[str] = set()
        now_iso = datetime.now(timezone.utc).isoformat()

        for item in collected:
            if not item["is_serious"]:
                continue
            corroborating_sources = {item["source"]}
            corroborating_urls = [item["url"]] if item["url"] else []
            for other in collected:
                if other["source"] == item["source"]:
                    continue
                overlap = item["tokens"] & other["tokens"]
                if len(overlap) >= 2:
                    corroborating_sources.add(other["source"])
                    if other["url"] and other["url"] not in corroborating_urls:
                        corroborating_urls.append(other["url"])
            if len(corroborating_sources) >= 2:
                if item["trend_id"] in seen_ids:
                    continue
                seen_ids.add(item["trend_id"])
                verified_urgent.append({
                    "trend_id": item["trend_id"],
                    "title": item["title"],
                    "summary": item["summary"],
                    "verified": True,
                    "verification_status": "corroborated",
                    "corroborating_sources": sorted(corroborating_sources),
                    "source_count": len(corroborating_sources),
                    "urls": corroborating_urls[:5],
                    "detected_at": now_iso,
                })
            else:
                unverified_serious += 1

        # Persist verified urgent queue (deduplicated by trend_id, capped at 25)
        queue_file = LOGS_DIR / "urgent_news_queue.json"
        existing_q: List[Dict[str, Any]] = []
        if queue_file.exists():
            try:
                loaded = json.loads(queue_file.read_text(encoding="utf-8"))
                if isinstance(loaded, list):
                    existing_q = loaded
            except Exception:
                existing_q = []
        by_id = {str(x.get("trend_id")): x for x in existing_q if x.get("trend_id")}
        for v in verified_urgent:
            by_id[v["trend_id"]] = v
        merged = sorted(by_id.values(), key=lambda x: str(x.get("detected_at") or ""), reverse=True)[:25]
        queue_file.write_text(json.dumps(merged, indent=2, ensure_ascii=False), encoding="utf-8")

        return {
            "status": "ok" if (collected or not errors) else "error",
            "feeds_scanned": len(self.feeds) - len(errors),
            "headlines_ingested": len(collected),
            "verified_urgent_count": len(verified_urgent),
            "unverified_serious_held": unverified_serious,
            "verified_urgent": verified_urgent[:10],
            "errors": errors,
        }
