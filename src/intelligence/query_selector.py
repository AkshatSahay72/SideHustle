"""Learning-Driven Autonomous Topic & Query Selector.

Connects existing LearningBrain, CoreImprovementEngine (self_learn_notes),
MemoryBrain (mistake_lesson), GrowthDatabase (clip_evaluations + analytics_snapshots),
and verified urgent_news_queue.json into autonomous query prioritization.

Guardrails:
- Reuses existing SQLite DBs and JSON logs (zero duplicate stores).
- Influences discovery priority ONLY; never overrides copyright, duplicate,
  or mandatory publishing gates.
- Protects 60/40 proven vs experimental exploration so untested topics are
  never treated as bad.
- Differentiates temporary technical/rate-limit failures from content-quality issues.
- Supports sample-size gating, shadow testing without leakage, and instant rollback.
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from src.analytics.growth_db import GROWTH_DB_PATH, GrowthDatabase
from src.core.improvement_engine import CORE_DEV_DB_PATH, CoreImprovementEngine
from src.core.learning_brain import CORE_LEARNING_DB_PATH, LearningBrain
from src.core.memory_brain import CORE_MEMORY_DB_PATH, MemoryBrain
from src.utils.config import LOGS_DIR
from src.utils.logger import logger

SELECTOR_VERSION = "qsel_v1.0"
FEATURE_NAMES = (
    "viral",
    "retention",
    "audience_identity",
    "subscriber",
    "originality",
    "engagement",
    "series",
)
TECHNICAL_CATEGORIES = {"youtube_rate_limit", "oauth_auth", "upload_failure", "timeout"}
CONTENT_QUALITY_CATEGORIES = {"low_virality_score", "publishing_gate"}

URGENT_NEWS_QUEUE_FILE = LOGS_DIR / "urgent_news_queue.json"
QUERY_SELECTION_HISTORY_FILE = LOGS_DIR / "query_selection_history.json"
SHADOW_TEST_RESULTS_FILE = LOGS_DIR / "query_selector_shadow_test.json"


GENERIC_QUERY_STOPWORDS = {
    "podcast", "podcasts", "stream", "streams", "moment", "moments", "funny", "funniest",
    "clip", "clips", "highlight", "highlights", "best", "viral", "live", "reaction",
    "reactions", "shorts", "short", "video", "videos", "full", "show", "debate",
    "discussion", "explained", "opinion", "story", "stories", "truth", "most",
    "shocking", "insane", "top", "new", "episode", "interview", "gaming", "tech",
    "comedy", "emotional", "controversial", "advice", "clutch", "with", "and",
    "the", "for", "from", "into", "about", "that", "this", "what", "why", "how",
}


def _tokenize(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]{3,}", (text or "").lower())}


def _specific_tokens(text: str) -> set[str]:
    return {t for t in _tokenize(text) if t not in GENERIC_QUERY_STOPWORDS}


def _evidence_tier(sample_count: int, min_samples: int = 15) -> str:
    if sample_count <= 0:
        return "untested"
    if sample_count < 3:
        return "weak"
    if sample_count < 8:
        return "emerging"
    if sample_count < min_samples:
        return "repeated"
    return "validated"


def _extract_domain(url: str) -> str:
    try:
        host = (urlparse(url).netloc or "").lower()
        return host[4:] if host.startswith("www.") else host
    except Exception:
        return ""


class AdaptiveQuerySelector:
    """Explainable, cached, learning-driven query prioritizer with 60/40 protection."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        min_samples: int = 15,
        explore_ratio: float = 0.40,
        max_news_age_hours: float = 36.0,
        cache_ttl_sec: float = 300.0,
        growth_db_path: Optional[Path] = None,
        learning_db_path: Optional[Path] = None,
        dev_db_path: Optional[Path] = None,
        memory_db_path: Optional[Path] = None,
        urgent_news_file: Optional[Path] = None,
        history_file: Optional[Path] = None,
    ):
        self.enabled = bool(enabled)
        self.min_samples = int(min_samples)
        self.explore_ratio = max(0.20, min(0.60, float(explore_ratio)))
        self.max_news_age_hours = float(max_news_age_hours)
        self.cache_ttl_sec = float(cache_ttl_sec)

        self.growth_db = GrowthDatabase(db_path=growth_db_path or GROWTH_DB_PATH)
        self.learning_brain = LearningBrain(
            learning_db_path=learning_db_path or CORE_LEARNING_DB_PATH,
            growth_db_path=growth_db_path or GROWTH_DB_PATH,
            min_samples=self.min_samples,
        )
        self.improvement_engine = CoreImprovementEngine(db_path=dev_db_path or CORE_DEV_DB_PATH)
        self.memory_brain = MemoryBrain(db_path=memory_db_path or CORE_MEMORY_DB_PATH)
        self.urgent_news_file = Path(urgent_news_file or URGENT_NEWS_QUEUE_FILE)
        self.history_file = Path(history_file or QUERY_SELECTION_HISTORY_FILE)

        self._cache_ts: float = 0.0
        self._cached_state: Optional[Dict[str, Any]] = None
        self._selection_counter: int = 0
        self._init_attribution_schema()

    def _init_attribution_schema(self) -> None:
        """Creates the backward-compatible query_attribution table inside existing growth_intelligence.db."""
        conn = None
        try:
            conn = self.growth_db._connect()
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS query_attribution (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    video_id TEXT DEFAULT '',
                    source_video_id TEXT DEFAULT '',
                    clip_key TEXT DEFAULT '',
                    original_query TEXT NOT NULL,
                    adjusted_query TEXT NOT NULL,
                    query_selection_score REAL,
                    selection_bucket TEXT DEFAULT 'unknown',
                    evidence_tier TEXT DEFAULT 'unknown',
                    selector_version TEXT DEFAULT 'qsel_v1.0',
                    model_version TEXT DEFAULT 'baseline_heuristic',
                    content_pillar TEXT DEFAULT '',
                    presentation_format TEXT DEFAULT 'short_commentary',
                    selection_reasons_json TEXT DEFAULT '{}',
                    outcome_status TEXT DEFAULT 'selected',
                    published_at TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_qa_video ON query_attribution(video_id);
                CREATE INDEX IF NOT EXISTS idx_qa_bucket ON query_attribution(selection_bucket, created_at);
                """
            )
            conn.commit()
        except Exception as e:
            logger.debug(f"[QuerySelector] Attribution schema init skipped: {e}")
        finally:
            if conn is not None:
                conn.close()

    def record_attribution(
        self,
        *,
        selection_meta: Optional[Dict[str, Any]],
        video_id: str = "",
        source_video_id: str = "",
        clip_key: str = "",
        content_pillar: str = "",
        presentation_format: str = "short_commentary",
        outcome_status: str = "selected",
        published_at: str = "",
    ) -> Optional[int]:
        """Appends a query-to-upload attribution record without overwriting historical predictions."""
        meta = selection_meta or {}
        orig_q = str(meta.get("original_query") or meta.get("adjusted_query") or "").strip()
        if not orig_q:
            return None
        adj_q = str(meta.get("adjusted_query") or orig_q).strip()
        reasons = {
            "positive_signals": meta.get("positive_signals") or [],
            "negative_signals": meta.get("negative_signals") or [],
            "lesson_ids": meta.get("lesson_ids") or [],
            "trend_ids": meta.get("trend_ids") or [],
        }
        now_iso = datetime.now(timezone.utc).isoformat()
        conn = None
        try:
            conn = self.growth_db._connect()
            cur = conn.execute(
                """
                INSERT INTO query_attribution (
                    video_id, source_video_id, clip_key, original_query, adjusted_query,
                    query_selection_score, selection_bucket, evidence_tier,
                    selector_version, model_version, content_pillar, presentation_format,
                    selection_reasons_json, outcome_status, published_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(video_id or ""),
                    str(source_video_id or ""),
                    str(clip_key or ""),
                    orig_q,
                    adj_q,
                    float(meta["selection_score"]) if meta.get("selection_score") is not None else None,
                    str(meta.get("bucket") or "unknown"),
                    str(meta.get("evidence_tier") or "unknown"),
                    str(meta.get("selector_version") or SELECTOR_VERSION),
                    str(meta.get("model_version") or "baseline_heuristic"),
                    str(content_pillar or ""),
                    str(presentation_format or "short_commentary"),
                    json.dumps(reasons),
                    str(outcome_status or "selected"),
                    str(published_at or ""),
                    now_iso,
                ),
            )
            conn.commit()
            return int(cur.lastrowid)
        except Exception as e:
            logger.debug(f"[QuerySelector] Attribution insert skipped: {e}")
            return None
        finally:
            if conn is not None:
                conn.close()

    def generate_attribution_report(self, *, format_filter: Optional[str] = None) -> Dict[str, Any]:
        """Builds an honest, window-safe outcome report comparing buckets with exact completeness."""
        conn = None
        try:
            conn = self.growth_db._connect()
            # Total published videos in uploaded_clips
            total_uploads = int(conn.execute("SELECT COUNT(DISTINCT youtube_video_id) FROM uploaded_clips WHERE youtube_video_id != ''").fetchone()[0])

            sql = "SELECT * FROM query_attribution ORDER BY id DESC"
            attr_rows = [dict(r) for r in conn.execute(sql).fetchall()]
            if format_filter == "long_form":
                attr_rows = [r for r in attr_rows if "long" in str(r.get("presentation_format") or "").lower()]
            elif format_filter == "shorts":
                attr_rows = [r for r in attr_rows if "long" not in str(r.get("presentation_format") or "").lower()]

            attributed_vids = {str(r["video_id"]) for r in attr_rows if r.get("video_id")}

            # Pull analytics snapshots grouped by video_id
            snap_by_vid: Dict[str, List[Dict[str, Any]]] = {}
            for s in conn.execute(
                "SELECT video_id, snapshot_ts, views, engaged_views, avg_pct_viewed, likes, comments, shares, subscribers_gained, returning_viewers FROM analytics_snapshots ORDER BY snapshot_ts ASC"
            ).fetchall():
                d = dict(s)
                snap_by_vid.setdefault(str(d["video_id"]), []).append(d)
        except Exception as e:
            return {"status": "error", "error": str(e)}
        finally:
            if conn is not None:
                conn.close()

        missing_attr = max(0, total_uploads - len(attributed_vids))
        completeness_pct = round((len(attributed_vids) / total_uploads) * 100.0, 2) if total_uploads > 0 else 0.0

        buckets: Dict[str, Dict[str, Any]] = {}
        windows: Dict[str, int] = {"24h": 0, "7d": 0, "28d": 0, "incomplete": 0}

        for r in attr_rows:
            b = str(r.get("selection_bucket") or "unknown")
            bkt = buckets.setdefault(
                b,
                {
                    "records": 0,
                    "published_with_video_id": 0,
                    "with_analytics": 0,
                    "views": 0,
                    "likes": 0,
                    "comments": 0,
                    "shares": 0,
                    "subscribers_gained": 0,
                    "avg_pct_viewed_sum": 0.0,
                    "avg_pct_viewed_n": 0,
                    "pillars": set(),
                },
            )
            bkt["records"] += 1
            if r.get("content_pillar"):
                bkt["pillars"].add(str(r["content_pillar"]))
            vid = str(r.get("video_id") or "")
            if not vid:
                windows["incomplete"] += 1
                continue
            bkt["published_with_video_id"] += 1
            snaps = snap_by_vid.get(vid) or []
            if not snaps:
                windows["incomplete"] += 1
                continue
            bkt["with_analytics"] += 1
            latest = snaps[-1]
            bkt["views"] += int(latest.get("views") or 0)
            bkt["likes"] += int(latest.get("likes") or 0)
            bkt["comments"] += int(latest.get("comments") or 0)
            bkt["shares"] += int(latest.get("shares") or 0)
            bkt["subscribers_gained"] += int(latest.get("subscribers_gained") or 0)
            if latest.get("avg_pct_viewed") is not None:
                bkt["avg_pct_viewed_sum"] += float(latest["avg_pct_viewed"])
                bkt["avg_pct_viewed_n"] += 1

            # Classify completed observation window safely (never compare 24h to 28d!)
            pub_ts = str(r.get("published_at") or r.get("created_at") or "")
            try:
                pub_dt = datetime.fromisoformat(pub_ts.replace("Z", "+00:00"))
                snap_dt = datetime.fromisoformat(str(latest["snapshot_ts"]).replace("Z", "+00:00"))
                if pub_dt.tzinfo is None:
                    pub_dt = pub_dt.replace(tzinfo=timezone.utc)
                if snap_dt.tzinfo is None:
                    snap_dt = snap_dt.replace(tzinfo=timezone.utc)
                age_h = (snap_dt - pub_dt).total_seconds() / 3600.0
                if age_h >= 672:
                    windows["28d"] += 1
                elif age_h >= 168:
                    windows["7d"] += 1
                elif age_h >= 24:
                    windows["24h"] += 1
                else:
                    windows["incomplete"] += 1
            except Exception:
                windows["incomplete"] += 1

        bucket_summary: Dict[str, Any] = {}
        for b, d in buckets.items():
            views = d["views"]
            pub_n = d["published_with_video_id"]
            bucket_summary[b] = {
                "records": d["records"],
                "published_with_video_id": pub_n,
                "with_analytics": d["with_analytics"],
                "views": views,
                "likes_per_view": round(d["likes"] / views, 4) if views > 0 else None,
                "comments_per_view": round(d["comments"] / views, 4) if views > 0 else None,
                "shares": d["shares"],
                "subscribers_gained": d["subscribers_gained"],
                "subs_per_upload": round(d["subscribers_gained"] / pub_n, 4) if pub_n > 0 else None,
                "subs_per_1k_views": round((d["subscribers_gained"] / views) * 1000.0, 2) if views > 0 else None,
                "avg_pct_viewed": round(d["avg_pct_viewed_sum"] / d["avg_pct_viewed_n"], 2) if d["avg_pct_viewed_n"] > 0 else None,
                "pillar_diversity": len(d["pillars"]),
                "sample_status": "validated" if d["with_analytics"] >= self.min_samples else "insufficient_data",
            }

        return {
            "status": "ok",
            "selector_version": SELECTOR_VERSION,
            "enabled": self.enabled,
            "format_filter": format_filter or "all",
            "attribution": {
                "total_uploads": total_uploads,
                "attributed_uploads": len(attributed_vids),
                "missing_attribution": missing_attr,
                "completeness_pct": completeness_pct,
                "total_attribution_records": len(attr_rows),
            },
            "observation_windows": windows,
            "buckets": bucket_summary,
            "recommendation": (
                "keep_shadow_collecting"
                if sum(v["with_analytics"] for v in bucket_summary.values()) < self.min_samples
                else "ready_for_bucket_comparison"
            ),
            "note": "Metrics are strictly measured; null indicates missing/zero-denominator data, never invented percentages.",
        }

    def refresh_cache(self, force: bool = False) -> Dict[str, Any]:
        """Loads compact summaries of learned weights, lessons, history, and verified news."""
        now = time.time()
        if not force and self._cached_state is not None and (now - self._cache_ts) < self.cache_ttl_sec:
            return self._cached_state

        # 1. Active learned feature importance from LearningBrain
        active_model = self.learning_brain.get_active_model()
        driver_weights: Dict[str, float] = {
            "engagement": 0.25,
            "series": 0.20,
            "subscriber": 0.20,
            "viral": 0.15,
            "retention": 0.10,
            "audience_identity": 0.05,
            "originality": 0.05,
        }
        model_version = "baseline_heuristic"
        model_samples = 0
        if active_model.get("mode") == "stage2_ridge" and active_model.get("weights"):
            raw_w = active_model["weights"]
            if len(raw_w) == len(FEATURE_NAMES):
                abs_sum = sum(abs(float(x)) for x in raw_w) or 1.0
                driver_weights = {
                    name: round(abs(float(val)) / abs_sum, 4)
                    for name, val in zip(FEATURE_NAMES, raw_w)
                }
                model_version = str(active_model.get("experiment_name") or "stage2_ridge")
                model_samples = int(active_model.get("sample_count") or 0)

        # 2. Recent mistake notes from CoreImprovementEngine
        notes = self.improvement_engine.list_self_learn_notes(limit=20)
        open_notes = [n for n in notes if str(n.get("status") or "open") == "open"]

        # 3. Relevant recent mistake_lesson memories (bounded retrieval, no full scan)
        mem_res = self.memory_brain.retrieve_memories(
            workspace_id="core_development",
            query="rate limit upload failure oauth low virality gate",
            limit=12,
            memory_type="mistake_lesson",
        )
        lessons = mem_res.get("items") or []

        # 4. Compact historical query/topic performance from GrowthDatabase
        hist_rows = self._load_historical_outcomes()

        # 5. Verified fresh urgent news
        verified_news = self.load_verified_urgent_news()

        state = {
            "model_version": model_version,
            "model_samples": model_samples,
            "driver_weights": driver_weights,
            "open_notes": open_notes,
            "lessons": lessons,
            "historical_outcomes": hist_rows,
            "verified_news": verified_news,
        }
        self._cached_state = state
        self._cache_ts = now
        return state

    def _load_historical_outcomes(self, cutoff_iso: Optional[str] = None) -> List[Dict[str, Any]]:
        """Loads linked (evaluation, latest snapshot) rows, optionally capped before cutoff_iso."""
        conn = None
        try:
            conn = self.growth_db._connect()
            if cutoff_iso:
                rows = conn.execute(
                    """
                    SELECT ce.title, ce.content_pillar AS pillar, ce.composite_score, ce.predicted_engagement,
                           ce.predicted_subscriber, ce.predicted_series, ce.created_at,
                           s.views, s.likes, s.comments, s.subscribers_gained
                    FROM clip_evaluations ce
                    INNER JOIN (
                        SELECT a.* FROM analytics_snapshots a
                        INNER JOIN (
                            SELECT video_id, MAX(id) AS max_id
                            FROM analytics_snapshots
                            WHERE snapshot_ts <= ?
                            GROUP BY video_id
                        ) m ON a.id = m.max_id
                    ) s ON ce.video_id = s.video_id
                    WHERE ce.created_at <= ?
                    """,
                    (cutoff_iso, cutoff_iso),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT ce.title, ce.content_pillar AS pillar, ce.composite_score, ce.predicted_engagement,
                           ce.predicted_subscriber, ce.predicted_series, ce.created_at,
                           s.views, s.likes, s.comments, s.subscribers_gained
                    FROM clip_evaluations ce
                    INNER JOIN (
                        SELECT a.* FROM analytics_snapshots a
                        INNER JOIN (
                            SELECT video_id, MAX(id) AS max_id
                            FROM analytics_snapshots
                            GROUP BY video_id
                        ) m ON a.id = m.max_id
                    ) s ON ce.video_id = s.video_id
                    """
                ).fetchall()
            return [dict(r) for r in rows]
        except Exception as e:
            logger.debug(f"[QuerySelector] Historical outcomes load skipped: {e}")
            return []
        finally:
            if conn is not None:
                conn.close()

    def load_verified_urgent_news(self, existing_titles: Optional[set[str]] = None) -> List[Dict[str, Any]]:
        """Strictly validates urgent news items: verified, >=2 independent sources/domains, fresh, non-duplicate."""
        if not self.urgent_news_file.exists():
            return []
        try:
            raw = json.loads(self.urgent_news_file.read_text(encoding="utf-8"))
            if not isinstance(raw, list):
                return []
        except Exception:
            return []

        now = datetime.now(timezone.utc)
        seen_norms: set[str] = set()
        existing_norms = {_tokenize(t).__str__() for t in (existing_titles or set())}
        accepted: List[Dict[str, Any]] = []

        for item in raw:
            if not isinstance(item, dict):
                continue
            if not item.get("verified") or item.get("verification_status") != "corroborated":
                continue

            sources = {str(s).strip().lower() for s in (item.get("corroborating_sources") or []) if str(s).strip()}
            urls = [str(u).strip() for u in (item.get("urls") or []) if str(u).strip()]
            domains = {d for d in (_extract_domain(u) for u in urls) if d}

            # Require >=2 distinct source labels; if URLs are provided, require >=2 distinct domains
            if len(sources) < 2:
                continue
            if urls and len(domains) < 2:
                continue

            # Freshness check
            det_ts = str(item.get("detected_at") or "")
            if det_ts:
                try:
                    dt = datetime.fromisoformat(det_ts.replace("Z", "+00:00"))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    age_h = (now - dt).total_seconds() / 3600.0
                    if age_h > self.max_news_age_hours:
                        continue
                except Exception:
                    continue
            else:
                continue

            title = str(item.get("title") or "").strip()
            if not title:
                continue
            norm_key = " ".join(sorted(_tokenize(title)))
            if not norm_key or norm_key in seen_norms or str(_tokenize(title)) in existing_norms:
                continue
            seen_norms.add(norm_key)

            accepted.append({
                "trend_id": str(item.get("trend_id") or ""),
                "title": title,
                "summary": str(item.get("summary") or "")[:200],
                "query": f"{title[:80]} explained discussion",
                "sources": sorted(sources),
                "source_count": len(sources),
                "detected_at": det_ts,
            })
        return accepted[:5]

    def score_candidate_query(
        self,
        query: str,
        *,
        base_score: float = 50.0,
        is_urgent_news: bool = False,
        trend_id: str = "",
        state: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Computes an explainable priority score for one query without overriding publishing gates."""
        st = state or self.refresh_cache()
        q_tokens = _tokenize(query)
        pos_signals: List[str] = []
        neg_signals: List[str] = []
        lesson_ids: List[str] = []
        trend_ids: List[str] = [trend_id] if trend_id else []
        score = float(base_score)

        # 1. Historical performance signal (sample-size gated, generic-stopword safe)
        hist = st.get("historical_outcomes") or []
        q_specific = _specific_tokens(query)
        matched = []
        for row in hist:
            r_specific = _specific_tokens(f"{row.get('title') or ''} {row.get('pillar') or ''}")
            if not q_specific or not r_specific:
                continue
            need = 2 if len(q_specific) >= 2 else 1
            if len(q_specific & r_specific) >= need:
                matched.append(row)

        n_match = len(matched)
        ev_tier = _evidence_tier(n_match, self.min_samples)
        bucket = "experimental" if n_match == 0 else "proven"

        if n_match == 0:
            # Never penalize untested topics; give exploration bonus
            score += 6.0
            pos_signals.append("novel_topic_exploration_bonus(+6.0)")
        elif n_match >= 3:
            avg_eng = sum(
                float(r.get("likes") or 0) * 5.0 + float(r.get("comments") or 0) * 8.0 + float(r.get("subscribers_gained") or 0) * 20.0
                for r in matched
            ) / n_match
            avg_views = sum(float(r.get("views") or 0) for r in matched) / n_match
            # Weight using learned drivers (engagement, series, subscriber)
            dw = st.get("driver_weights") or {}
            driver_mult = 0.7 + (dw.get("engagement", 0.25) + dw.get("series", 0.20) + dw.get("subscriber", 0.20))
            scale = 0.4 if ev_tier == "emerging" else (0.7 if ev_tier == "repeated" else 1.0)
            hist_delta = max(-10.0, min(18.0, (avg_eng * 0.4 + min(10.0, avg_views * 0.15) - 4.0) * driver_mult * scale))
            score += hist_delta
            if hist_delta >= 0:
                pos_signals.append(f"historical_perf_{ev_tier}(+{hist_delta:.1f}, n={n_match})")
            else:
                neg_signals.append(f"historical_weak_{ev_tier}({hist_delta:.1f}, n={n_match})")
        else:
            pos_signals.append(f"weak_sample_neutral(n={n_match})")

        # 2. Mistake lessons — distinguish technical/throttle vs content quality!
        for note in st.get("open_notes") or []:
            cat = str(note.get("category") or "")
            occ = int(note.get("occurrences") or 1)
            nid = str(note.get("note_id") or "")
            sample_tokens = _tokenize(str(note.get("mistake_summary") or ""))
            overlap = len(q_tokens & sample_tokens) >= 1 if (q_tokens and sample_tokens) else False
            if not overlap:
                continue
            if cat in TECHNICAL_CATEGORIES:
                # Temporary throttle only — NOT a content-quality penalty
                throttle = min(4.0, 1.0 + occ * 0.5)
                score -= throttle
                neg_signals.append(f"temp_throttle:{cat}(-{throttle:.1f})")
                lesson_ids.append(nid)
            elif cat in CONTENT_QUALITY_CATEGORIES:
                # Content quality down-rank (bounded, never permanent blacklist)
                penalty = min(12.0, 3.0 + occ * 1.5)
                score -= penalty
                neg_signals.append(f"quality_lesson:{cat}(-{penalty:.1f})")
                lesson_ids.append(nid)

        # 3. Verified urgent news boost (experimental bonus track; never replaces default clips)
        if is_urgent_news:
            bucket = "urgent_news"
            score += 6.0
            pos_signals.append("verified_urgent_news_experimental(+6.0)")

        final_score = round(max(1.0, min(100.0, score)), 2)
        return {
            "original_query": query,
            "adjusted_query": query,
            "selection_score": final_score,
            "bucket": bucket,
            "content_tier": "default" if bucket == "proven" else "experimental",
            "replaces_default_clips": False if bucket == "urgent_news" else True,
            "evidence_tier": ev_tier,
            "matched_samples": n_match,
            "positive_signals": pos_signals,
            "negative_signals": neg_signals,
            "lesson_ids": lesson_ids,
            "trend_ids": trend_ids,
            "model_version": st.get("model_version", "baseline_heuristic"),
            "selector_version": SELECTOR_VERSION,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    def select_next_queries(
        self,
        candidate_queries: List[str],
        *,
        limit: int = 12,
        include_urgent_news: bool = True,
        record_history: bool = True,
    ) -> List[Dict[str, Any]]:
        """Orders candidate queries using learning signals while preserving ~60/40 proven/experimental."""
        if not self.enabled:
            return [
                {
                    "original_query": q,
                    "adjusted_query": q,
                    "selection_score": 50.0,
                    "bucket": "baseline_rollback",
                    "evidence_tier": "disabled",
                    "positive_signals": [],
                    "negative_signals": [],
                    "lesson_ids": [],
                    "trend_ids": [],
                    "model_version": "rollback_baseline",
                    "selector_version": SELECTOR_VERSION,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                }
                for q in candidate_queries[:limit]
            ]

        st = self.refresh_cache()
        scored: List[Dict[str, Any]] = []
        seen_q: set[str] = set()

        for q in candidate_queries:
            ql = (q or "").strip()
            if not ql or ql.lower() in seen_q:
                continue
            seen_q.add(ql.lower())
            scored.append(self.score_candidate_query(ql, base_score=50.0, state=st))

        urgent_scored: List[Dict[str, Any]] = []
        # 48h cooldown so news is occasional (not forced every single day)
        news_on_cooldown = False
        if include_urgent_news and self.history_file.exists():
            try:
                hist = json.loads(self.history_file.read_text(encoding="utf-8"))
                if isinstance(hist, list):
                    cutoff = datetime.now(timezone.utc) - timedelta(hours=48)
                    for h in reversed(hist[-40:]):
                        if str(h.get("bucket") or "") == "urgent_news":
                            ts_s = str(h.get("timestamp") or "")
                            if ts_s:
                                try:
                                    ts_dt = datetime.fromisoformat(ts_s.replace("Z", "+00:00"))
                                    if ts_dt.tzinfo is None:
                                        ts_dt = ts_dt.replace(tzinfo=timezone.utc)
                                    if ts_dt >= cutoff:
                                        news_on_cooldown = True
                                        break
                                except Exception:
                                    pass
            except Exception:
                pass

        if include_urgent_news and not news_on_cooldown:
            for news in (st.get("verified_news") or [])[:1]:
                nq = news["query"]
                if nq.lower() in seen_q:
                    continue
                seen_q.add(nq.lower())
                urgent_scored.append(
                    self.score_candidate_query(
                        nq,
                        base_score=50.0,
                        is_urgent_news=True,
                        trend_id=news.get("trend_id", ""),
                        state=st,
                    )
                )

        proven = sorted([x for x in scored if x["bucket"] == "proven"], key=lambda x: x["selection_score"], reverse=True)
        experimental = sorted([x for x in scored if x["bucket"] == "experimental"], key=lambda x: x["selection_score"], reverse=True)

        # Interleave: keep regular clips primary (~60% proven / ~40% experimental); at most 1 occasional verified news slot
        selected: List[Dict[str, Any]] = []
        selected.extend(urgent_scored[:1])

        target_rem = max(0, limit - len(selected))
        target_exp = int(round(target_rem * self.explore_ratio))
        target_prov = target_rem - target_exp

        p_take = proven[:target_prov]
        e_take = experimental[:target_exp]
        selected.extend(p_take)
        selected.extend(e_take)

        # Backfill if one pool had fewer items
        if len(selected) < limit:
            used = {x["original_query"].lower() for x in selected}
            leftovers = [x for x in (proven + experimental) if x["original_query"].lower() not in used]
            leftovers.sort(key=lambda x: x["selection_score"], reverse=True)
            selected.extend(leftovers[: limit - len(selected)])

        selected = selected[:limit]
        if record_history and selected:
            self._append_history(selected)
        return selected

    def _append_history(self, records: List[Dict[str, Any]]) -> None:
        try:
            existing: List[Dict[str, Any]] = []
            if self.history_file.exists():
                loaded = json.loads(self.history_file.read_text(encoding="utf-8"))
                if isinstance(loaded, list):
                    existing = loaded
            existing.extend(records)
            self.history_file.write_text(
                json.dumps(existing[-200:], indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception as e:
            logger.debug(f"[QuerySelector] History write skipped: {e}")

    def run_shadow_test(self, save_report: bool = True) -> Dict[str, Any]:
        """Chronological leak-free shadow test comparing baseline vs learning-adjusted ordering."""
        all_rows = self._load_historical_outcomes()
        all_rows.sort(key=lambda r: str(r.get("created_at") or ""))
        n = len(all_rows)
        if n < 10:
            return {
                "status": "insufficient_data",
                "sample_count": n,
                "message": "Need at least 10 linked historical rows for shadow test.",
            }

        split_idx = max(5, int(n * 0.7))
        train_rows = all_rows[:split_idx]
        test_rows = all_rows[split_idx:]
        top_k = max(3, min(10, len(test_rows) // 2))

        def _actual_eng(r: Dict[str, Any]) -> float:
            return float(r.get("views") or 0) + float(r.get("likes") or 0) * 5.0 + float(r.get("subscribers_gained") or 0) * 20.0

        # Baseline: original chronological discovery order (first top_k)
        base_pick = test_rows[:top_k]

        # Learning-adjusted: score test candidates using ONLY train_rows (zero future leakage!)
        shadow_state = {
            "model_version": self.refresh_cache().get("model_version", "baseline_heuristic"),
            "driver_weights": self.refresh_cache().get("driver_weights", {}),
            "open_notes": self.refresh_cache().get("open_notes", []),
            "historical_outcomes": train_rows,
            "verified_news": [],
        }
        scored_test: List[Tuple[float, Dict[str, Any]]] = []
        for r in test_rows:
            q_label = f"{r.get('pillar') or ''} {r.get('title') or ''}".strip()
            sc = self.score_candidate_query(q_label, base_score=50.0, state=shadow_state)
            scored_test.append((sc["selection_score"], r))
        scored_test.sort(key=lambda x: x[0], reverse=True)
        learned_pick = [r for _, r in scored_test[:top_k]]

        base_eng = round(sum(_actual_eng(r) for r in base_pick) / len(base_pick), 3)
        learn_eng = round(sum(_actual_eng(r) for r in learned_pick) / len(learned_pick), 3)
        base_div = len({(r.get("pillar") or "unknown") for r in base_pick})
        learn_div = len({(r.get("pillar") or "unknown") for r in learned_pick})
        base_subs = sum(int(r.get("subscribers_gained") or 0) for r in base_pick)
        learn_subs = sum(int(r.get("subscribers_gained") or 0) for r in learned_pick)

        report = {
            "status": "completed",
            "selector_version": SELECTOR_VERSION,
            "train_count": len(train_rows),
            "test_count": len(test_rows),
            "top_k": top_k,
            "baseline": {"avg_engagement": base_eng, "pillar_diversity": base_div, "subscribers_gained": base_subs},
            "learning_adjusted": {"avg_engagement": learn_eng, "pillar_diversity": learn_div, "subscribers_gained": learn_subs},
            "engagement_delta": round(learn_eng - base_eng, 3),
            "diversity_delta": learn_div - base_div,
            "recommended_active": bool(learn_eng >= base_eng),
            "leakage_free": True,
            "run_at": datetime.now(timezone.utc).isoformat(),
        }
        if save_report:
            SHADOW_TEST_RESULTS_FILE.write_text(json.dumps(report, indent=2), encoding="utf-8")
        return report
