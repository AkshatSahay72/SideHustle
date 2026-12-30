"""Module: YouTube Channel Intelligence & All-Rounder Niche Strategist

Reads real performance metrics (views, likes, comments, engagement velocity) from the
connected YouTube channel via YouTube Data API v3, ranks which content niches and hooks
perform best, and auto-suggests diverse, copyright-safe search queries for autonomous runs.
"""

import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Any, List, Optional

from google import genai
from google.genai import types

from src.utils.config import ROOT_DIR, OUTPUT_DIR, GEMINI_API_KEY
from src.utils.logger import logger
from src.upload.youtube_api import YouTubeAPIScheduler, TOKEN_FILE, DAILY_TRACKER_FILE

INSIGHTS_CACHE_FILE = OUTPUT_DIR / "channel_insights_cache.json"
AUTOPILOT_STATE_FILE = ROOT_DIR / "logs" / "autopilot_state.json"

ALL_ROUNDER_NICHES: Dict[str, List[str]] = {
    "Relatable Life & Emotions": [
        "human psychology habits real life podcast",
        "relationships friendship ambition failure honest talk",
        "modern burnout purpose personal growth interview",
        "real life lessons regret success podcast discussion",
    ],
    "Podcasts & Debates": [
        "Joe Rogan Experience podcast best moments",
        "Diary of a CEO most shocking interview moments",
        "Lex Fridman podcast deep insights full episode",
        "Raj Shamani Figuring Out podcast best moments",
        "Ranveer Allahbadia TRS podcast best moments",
    ],
    "Tech & AI": [
        "MKBHD Waveform podcast tech debate",
        "Lex Fridman AI future interview full podcast",
        "Y Combinator startup founders talk interview",
        "Linus Tech Tips WAN show funny tech moments",
        "Veritasium science interview podcast discussion",
    ],
    "Business & Mindset": [
        "Alex Hormozi business advice Q&A full talk",
        "Chris Williamson Modern Wisdom podcast best moments",
        "Patrick Bet David Valuetainment debate interview",
        "Ali Abdaal Deep Dive podcast productivity talk",
        "Nikhil Kamath WTF podcast business discussion",
    ],
    "Gaming & Chaos": [
        "CaseOh funny horror gaming stream highlights",
        "Shroud insane fps stream clutch moments",
        "Valorant pro tournament crazy clutch moments",
        "Kai Cenat funniest gaming stream highlights",
        "IShowSpeed funniest reaction stream moments",
    ],
    "Comedy & IRL": [
        "Andrew Schulz Flagrant podcast funniest moments",
        "Samay Raina comedy stream funniest moments",
        "Trash Taste podcast funniest stories",
        "Bad Friends podcast funniest moments",
        "Tanmay Bhat funny reaction stream highlights",
    ],
    "Cinema & Emotional Stories": [
        "Robert Downey Jr emotional interview Marvel Avengers full",
        "Andrew Garfield emotional interview grief Spider-Man",
        "Cillian Murphy emotional actor roundtable interview",
        "Keanu Reeves emotional life advice interview full",
        "Cinema therapy emotional movie breakdown podcast",
    ],
}

NICHE_KEYWORDS = {
    "Podcasts & Debates": ("podcast", "rogan", "jre", "diary of a ceo", "raj shamani", "trs", "ranveer", "debate", "interview", "huberman"),
    "Tech & AI": ("ai", "tech", "software", "coding", "openai", "elon", "robot", "science", "space", "mkbhd", "linus", "quantum"),
    "Business & Mindset": ("business", "money", "hormozi", "startup", "rich", "million", "finance", "mindset", "career", "entrepreneur", "kamath"),
    "Gaming & Chaos": ("gta", "gaming", "stream", "npc", "rp", "police", "chase", "speed", "kai", "caseoh", "minecraft", "valorant", "gamerfleet"),
    "Comedy & IRL": ("funny", "comedy", "laugh", "hilarious", "roast", "standup", "prank", "flagrant", "samay", "tanmay", "irl", "weird"),
    "Cinema & Emotional Stories": ("marvel", "avengers", "spider-man", "movie", "cinema", "actor", "emotional", "goosebumps", "downey", "garfield", "keanu"),
}


def classify_niche(title: str, tags: Optional[List[str]] = None) -> str:
    """Classifies a video into one of the all-rounder niches based on title and tags."""
    blob = f"{title} {' '.join(tags or [])}".lower()
    scores: Dict[str, int] = {}
    for niche, kws in NICHE_KEYWORDS.items():
        hits = sum(1 for kw in kws if kw in blob)
        if hits > 0:
            scores[niche] = hits
    if not scores:
        return "General & Viral"
    return max(scores, key=lambda k: scores[k])


def _parse_iso_duration_sec(iso_dur: str) -> int:
    """Parses ISO-8601 duration like PT54S or PT1M12S into seconds."""
    m = re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso_dur or "")
    if not m:
        return 0
    h = int(m.group(1) or 0)
    mins = int(m.group(2) or 0)
    s = int(m.group(3) or 0)
    return h * 3600 + mins * 60 + s


class ChannelStrategist:
    """Analyzes YouTube channel performance and recommends diverse, high-upside queries."""

    _auth_backoff_until: float = 0.0
    _last_auth_error: str = ""

    def __init__(self, cache_ttl_sec: int = 1800):
        self.cache_ttl_sec = cache_ttl_sec
        self.scheduler = YouTubeAPIScheduler()

    def _load_cache(self) -> Optional[Dict[str, Any]]:
        if not INSIGHTS_CACHE_FILE.exists():
            return None
        try:
            with open(INSIGHTS_CACHE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if time.time() - data.get("fetched_at_ts", 0) <= self.cache_ttl_sec:
                return data
        except Exception:
            pass
        return None

    def _save_cache(self, data: Dict[str, Any]):
        try:
            with open(INSIGHTS_CACHE_FILE, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
        except Exception as e:
            logger.warning(f"Could not cache channel insights: {e}")

    def _fetch_optional_youtube_analytics(self) -> Dict[str, Dict[str, Any]]:
        """
        Best-effort query to YouTube Analytics API v2 using existing OAuth credentials.
        Gracefully returns {} if token lacks yt-analytics.readonly scope or API is unavailable.
        """
        try:
            from google.oauth2.credentials import Credentials
            from googleapiclient.discovery import build
            if not TOKEN_FILE.exists():
                return {}
            creds = Credentials.from_authorized_user_file(str(TOKEN_FILE))
            if not creds or not creds.valid:
                return {}
            scopes = set(creds.scopes or [])
            if "https://www.googleapis.com/auth/yt-analytics.readonly" not in scopes:
                if not getattr(self, "_warned_missing_analytics_scope", False):
                    self._warned_missing_analytics_scope = True
                    logger.warning(
                        "[ChannelInsights] token.json is missing 'yt-analytics.readonly' scope; "
                        "retention, shares, and subscribers_gained will remain null until you re-run: "
                        "python -m src.upload.auth_youtube_api"
                    )
                return {}
            yt_analytics = build("youtubeAnalytics", "v2", credentials=creds)
            end_date = datetime.now().strftime("%Y-%m-%d")
            start_date = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d")
            resp = yt_analytics.reports().query(
                ids="channel==MINE",
                startDate=start_date,
                endDate=end_date,
                metrics="views,engagedViews,averageViewPercentage,shares,subscribersGained,subscribersLost",
                dimensions="video",
                maxResults=50,
            ).execute()
            out: Dict[str, Dict[str, Any]] = {}
            for row in resp.get("rows", []):
                if len(row) >= 7:
                    out[str(row[0])] = {
                        "engaged_views": int(row[2] or 0),
                        "avg_pct_viewed": float(row[3] or 0.0),
                        "shares": int(row[4] or 0),
                        "subscribers_gained": int(row[5] or 0),
                        "subscribers_lost": int(row[6] or 0),
                    }
            return out
        except Exception:
            return {}

    def fetch_channel_insights(self, force_refresh: bool = False, max_videos: int = 40) -> Dict[str, Any]:
        """
        Fetches channel stats, recent uploaded/scheduled videos, and niche performance
        directly from YouTube Data API v3. Falls back gracefully if offline/unauthenticated.
        """
        if not force_refresh and time.time() < ChannelStrategist._auth_backoff_until:
            return {
                "connected": False,
                "token_expired": True,
                "error": ChannelStrategist._last_auth_error or "YouTube OAuth token expired or revoked.",
                "channel": {},
                "videos": [],
                "niche_leaderboard": [],
                "top_winners": [],
                "today_youtube_count": self.scheduler.get_today_upload_count(),
                "suggested_queries": self._fallback_suggestions([]),
            }

        if not force_refresh:
            cached = self._load_cache()
            if cached:
                # Always keep today's upload count live even when serving cached analytics
                cached["today_youtube_count"] = max(
                    cached.get("today_youtube_count", 0),
                    self.scheduler.get_today_upload_count(),
                )
                return cached

        if not TOKEN_FILE.exists():
            return {
                "connected": False,
                "error": "YouTube OAuth token.json not found.",
                "channel": {},
                "videos": [],
                "niche_leaderboard": [],
                "top_winners": [],
                "today_youtube_count": self.scheduler.get_today_upload_count(),
                "suggested_queries": self._fallback_suggestions([]),
            }

        try:
            youtube = self.scheduler.get_authenticated_service()
            ch_resp = youtube.channels().list(
                part="snippet,statistics,contentDetails",
                mine=True
            ).execute()
            items = ch_resp.get("items", [])
            if not items:
                raise RuntimeError("No YouTube channel found for authenticated account.")

            ch = items[0]
            ch_stats = ch.get("statistics", {})
            uploads_playlist_id = ch.get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads")

            channel_summary = {
                "title": ch.get("snippet", {}).get("title", "SideHustle"),
                "subscribers": int(ch_stats.get("subscriberCount", 0)),
                "total_views": int(ch_stats.get("viewCount", 0)),
                "video_count": int(ch_stats.get("videoCount", 0)),
            }

            video_ids: List[str] = []
            if uploads_playlist_id:
                pl_resp = youtube.playlistItems().list(
                    part="contentDetails",
                    playlistId=uploads_playlist_id,
                    maxResults=min(50, max_videos),
                ).execute()
                video_ids = [
                    it["contentDetails"]["videoId"]
                    for it in pl_resp.get("items", [])
                    if it.get("contentDetails", {}).get("videoId")
                ]

            videos: List[Dict[str, Any]] = []
            now_utc = datetime.now(timezone.utc)
            today_local_str = datetime.now().strftime("%Y-%m-%d")
            youtube_today_uploads = 0

            if video_ids:
                v_resp = youtube.videos().list(
                    part="snippet,statistics,contentDetails,status",
                    id=",".join(video_ids[:50]),
                ).execute()

                for v in v_resp.get("items", []):
                    snip = v.get("snippet", {})
                    stats = v.get("statistics", {})
                    status = v.get("status", {})
                    dur_sec = _parse_iso_duration_sec(v.get("contentDetails", {}).get("duration", ""))
                    title = snip.get("title", "")
                    tags = snip.get("tags", [])
                    niche = classify_niche(title, tags)

                    pub_str = snip.get("publishedAt", "")
                    publish_at = status.get("publishAt", "")
                    # Count videos uploaded today (publishedAt in local date or scheduled from today)
                    try:
                        if pub_str:
                            pub_dt = datetime.fromisoformat(pub_str.replace("Z", "+00:00"))
                            if pub_dt.astimezone().strftime("%Y-%m-%d") == today_local_str:
                                youtube_today_uploads += 1
                    except Exception:
                        pass

                    views = int(stats.get("viewCount", 0))
                    likes = int(stats.get("likeCount", 0))
                    comments = int(stats.get("commentCount", 0))

                    hours_live = 24.0
                    try:
                        ref_ts = publish_at or pub_str
                        if ref_ts:
                            ref_dt = datetime.fromisoformat(ref_ts.replace("Z", "+00:00"))
                            delta_h = (now_utc - ref_dt).total_seconds() / 3600.0
                            hours_live = max(1.0, delta_h)
                    except Exception:
                        pass

                    views_per_hour = round(views / hours_live, 2) if hours_live > 0 else 0.0
                    like_rate = round((likes / views) * 100.0, 2) if views > 0 else 0.0
                    perf_score = round(views + likes * 10 + comments * 25, 1)

                    videos.append({
                        "id": v.get("id"),
                        "title": title,
                        "niche": niche,
                        "views": views,
                        "likes": likes,
                        "comments": comments,
                        "duration_sec": dur_sec,
                        "views_per_hour": views_per_hour,
                        "like_rate_pct": like_rate,
                        "perf_score": perf_score,
                        "privacy": status.get("privacyStatus", "unknown"),
                        "publish_at": publish_at,
                        "published_at": pub_str,
                        "url": f"https://youtube.com/shorts/{v.get('id')}",
                    })

            # Build Niche Leaderboard
            niche_buckets: Dict[str, List[Dict[str, Any]]] = {}
            for v in videos:
                niche_buckets.setdefault(v["niche"], []).append(v)

            niche_leaderboard: List[Dict[str, Any]] = []
            for niche, items_list in niche_buckets.items():
                avg_views = round(sum(x["views"] for x in items_list) / len(items_list), 1)
                avg_score = round(sum(x["perf_score"] for x in items_list) / len(items_list), 1)
                avg_like_rate = round(sum(x["like_rate_pct"] for x in items_list) / len(items_list), 2)
                niche_leaderboard.append({
                    "niche": niche,
                    "count": len(items_list),
                    "total_views": sum(x["views"] for x in items_list),
                    "avg_views": avg_views,
                    "avg_like_rate_pct": avg_like_rate,
                    "avg_perf_score": avg_score,
                })
            niche_leaderboard.sort(key=lambda x: x["avg_perf_score"], reverse=True)

            sorted_videos = sorted(videos, key=lambda x: x["perf_score"], reverse=True)
            top_winners = sorted_videos[:5]
            scheduled_count = sum(1 for v in videos if v.get("privacy") == "private" and v.get("publish_at"))
            channel_summary["scheduled_count"] = scheduled_count
            channel_summary["total_on_channel"] = max(channel_summary["video_count"], len(videos))
            local_today = self.scheduler.get_today_upload_count()
            effective_today = max(local_today, youtube_today_uploads)

            result: Dict[str, Any] = {
                "connected": True,
                "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "fetched_at_ts": time.time(),
                "channel": channel_summary,
                "videos": sorted_videos,
                "niche_leaderboard": niche_leaderboard,
                "top_winners": top_winners,
                "today_youtube_count": effective_today,
                "suggested_queries": self._generate_smart_suggestions(niche_leaderboard, top_winners),
            }

            # Feature 7 & 5: Persist append-only analytics snapshots, generate series ideas, calibrate weights
            try:
                from src.analytics.growth_db import GrowthDatabase
                from src.evaluation.growth_intelligence import SeriesGenerator

                gdb = GrowthDatabase()
                yt_analytics_map = self._fetch_optional_youtube_analytics()
                snap_ts = datetime.now(timezone.utc).isoformat()
                for vid_item in sorted_videos:
                    vid_id = vid_item.get("id")
                    if not vid_id:
                        continue
                    extra = yt_analytics_map.get(vid_id, {})
                    gdb.record_analytics_snapshot({
                        "video_id": vid_id,
                        "snapshot_ts": snap_ts,
                        "views": vid_item.get("views", 0),
                        "engaged_views": extra.get("engaged_views"),
                        "stayed_to_watch_pct": extra.get("stayed_to_watch_pct"),
                        "avg_pct_viewed": extra.get("avg_pct_viewed"),
                        "likes": vid_item.get("likes", 0),
                        "comments": vid_item.get("comments", 0),
                        "shares": extra.get("shares"),
                        "subscribers_gained": extra.get("subscribers_gained"),
                        "subscribers_lost": extra.get("subscribers_lost"),
                        "returning_viewers": extra.get("returning_viewers"),
                        "source": "youtube_analytics_api" if extra else "youtube_data_api",
                    })

                sg = SeriesGenerator(gdb)
                for winner in top_winners[:3]:
                    if winner.get("views", 0) >= 5 or winner == top_winners[0]:
                        sg.generate_for_winner(winner)

                # Backfill Growth Score v2 locally for existing channel videos not yet in clip_evaluations
                from src.evaluation.growth_intelligence import GrowthIntelligenceEvaluator
                gi = GrowthIntelligenceEvaluator(gdb)
                with gdb._connect() as conn:
                    existing_vids = {
                        r[0] for r in conn.execute("SELECT video_id FROM clip_evaluations WHERE video_id IS NOT NULL").fetchall()
                    }
                for vid_item in sorted_videos:
                    vid_id = vid_item.get("id")
                    if not vid_id or vid_id in existing_vids:
                        continue
                    v_title = vid_item.get("title", "")
                    v_niche = vid_item.get("niche", "General & Viral")
                    aud = gi.score_audience_identity(v_title, v_niche, v_title, niche_leaderboard)
                    hook = gi.evaluate_hook_intelligence(
                        {"first_word_latency": 0.4, "first_3s_words_count": 7, "hook_density_score": 78, "composite_score": 72},
                        hook_caption=v_title,
                        spoken_hook=v_title,
                        title=v_title,
                    )
                    orig = gi.analyze_original_commentary(v_title, v_title, "", has_voiceover=True, has_subtitles=True, rights_verified=True)
                    sub_est = round((aud["returning_viewer_potential"] * 0.5) + (hook["score"] * 0.5), 1)
                    eng_est = round(min(100.0, 60.0 + float(vid_item.get("like_rate_pct", 0)) * 5.0 + float(vid_item.get("comments", 0)) * 4.0), 1)
                    comp = gi.compute_growth_composite_score(
                        viral_score=float(min(95, 65 + vid_item.get("views", 0))),
                        retention_score=float(hook["score"]),
                        audience_identity_score=float(aud["score"]),
                        subscriber_score=sub_est,
                        engagement_score=eng_est,
                        series_score=float(aud["follow_up_potential"]),
                        rights_verified=True,
                        originality_score=orig["originality_score"],
                    )
                    gdb.save_clip_evaluation({
                        "clip_key": f"yt_{vid_id}",
                        "video_id": vid_id,
                        "title": v_title,
                        "niche": v_niche,
                        "content_pillar": aud["content_pillar"],
                        "hook_type": hook["hook_type"],
                        "duration_sec": float(vid_item.get("duration_sec", 45)),
                        "predicted_viral": float(min(95, 65 + vid_item.get("views", 0))),
                        "predicted_retention": float(hook["score"]),
                        "predicted_audience_identity": float(aud["score"]),
                        "predicted_subscriber": sub_est,
                        "originality_score": orig["originality_score"],
                        "predicted_engagement": eng_est,
                        "predicted_series": float(aud["follow_up_potential"]),
                        "composite_score": comp["composite_score"],
                        "is_estimate": True,
                    })

                gdb.calibrate_weights_from_snapshots()

                # Organ Integration: Trigger data-gated Stage 2 LearningBrain + store insight in MemoryBrain
                from src.core import LearningBrain, MemoryBrain
                LearningBrain().run_controlled_experiment()
                if top_winners:
                    MemoryBrain().store_memory(
                        workspace_id="youtube_sidehustle",
                        memory_type="lesson",
                        title=f"Channel Snapshot ({datetime.now().strftime('%Y-%m-%d')})",
                        content=f"Subs: {channel_summary['subscribers']}, Views: {channel_summary['total_views']}, Top video: {top_winners[0]['title']} ({top_winners[0]['views']} views)",
                        importance=0.7,
                        embed_now=False,
                    )
            except Exception as gdb_err:
                logger.debug(f"Growth DB snapshot/series hook skipped: {gdb_err}")

            self._save_cache(result)
            return result

        except Exception as err:
            err_msg = str(err)
            is_token_err = "invalid_grant" in err_msg or "expired or revoked" in err_msg or "re-authorize" in err_msg
            if is_token_err:
                ChannelStrategist._auth_backoff_until = time.time() + 300.0
                ChannelStrategist._last_auth_error = "YouTube OAuth token expired/revoked. Run auth_youtube_api or click Re-Auth."
                logger.warning(f"Channel insights paused for 5m: {ChannelStrategist._last_auth_error}")
            else:
                logger.warning(f"Channel insights fetch failed: {err}")
            return {
                "connected": False,
                "token_expired": is_token_err,
                "error": ChannelStrategist._last_auth_error if is_token_err else err_msg,
                "channel": {},
                "videos": [],
                "niche_leaderboard": [],
                "top_winners": [],
                "today_youtube_count": self.scheduler.get_today_upload_count(),
                "suggested_queries": self._fallback_suggestions([]),
            }

    def _fallback_suggestions(self, used_niches_today: List[str]) -> List[Dict[str, str]]:
        """Deterministic all-rounder niche rotation weighted by GrowthDatabase pillar allocations."""
        ordered_niches = list(ALL_ROUNDER_NICHES.keys())
        try:
            from src.analytics.growth_db import GrowthDatabase, map_niche_to_pillar
            allocs = GrowthDatabase().get_pillar_allocations()
            ordered_niches.sort(key=lambda n: allocs.get(map_niche_to_pillar(n), 0.1), reverse=True)
        except Exception:
            pass
        # Prioritize niches not yet used today
        fresh = [n for n in ordered_niches if n not in used_niches_today]
        pool = fresh + [n for n in ordered_niches if n in used_niches_today]

        suggestions = []
        day_offset = datetime.now().day
        for i, niche in enumerate(pool[:5]):
            queries = ALL_ROUNDER_NICHES[niche]
            q = queries[(day_offset + i) % len(queries)]
            suggestions.append({
                "niche": niche,
                "query": q,
                "reason": "All-rounder niche rotation (copyright-safe long-form source).",
            })
        return suggestions

    def _generate_smart_suggestions(
        self,
        niche_leaderboard: List[Dict[str, Any]],
        top_winners: List[Dict[str, Any]],
        used_niches_today: Optional[List[str]] = None,
    ) -> List[Dict[str, str]]:
        """Uses Gemini (with Groq proxy failsafe) + channel insights to suggest diverse, copyright-safe queries."""
        used = used_niches_today or []
        from src.utils.config import GROQ_API_KEY
        if not GEMINI_API_KEY and not GROQ_API_KEY:
            return self._fallback_suggestions(used)

        try:
            from src.utils.llm_client import generate_llm_response
            summary_payload = {
                "niche_leaderboard": niche_leaderboard,
                "top_winners": [
                    {"title": w["title"], "niche": w["niche"], "views": w["views"], "likes": w["likes"]}
                    for w in top_winners[:5]
                ],
                "niches_already_scheduled_today": used,
                "available_all_rounder_niches": list(ALL_ROUNDER_NICHES.keys()),
            }

            current_date = datetime.now().strftime("%Y-%m-%d")
            current_year = datetime.now().year

            prompt = (
                f"You are a YouTube Shorts growth strategist for an all-rounder viral clips channel ('SideHustle').\n"
                f"Today's date is {current_date} (Year: {current_year}).\n"
                "Analyze the channel's real performance data below and recommend 4 diverse, copyright-SAFE YouTube search queries "
                "for today's clipping batch.\n\n"
                "RULES:\n"
                f"1. NEVER include outdated years (e.g. 2022, 2023, 2024, 2025). If referencing recency, use {current_year} or omit the year.\n"
                "2. NEVER suggest music videos, movie clips, trailers, or edited 'compilation' / 'top 10' / 'montage' videos (copyright & reused-content risk).\n"
                "3. Every query MUST target long-form (>10 min) raw conversational or stream content (full podcasts, full interviews, Q&As, tech talks, or live stream VODs).\n"
                "4. Keep the channel ALL-ROUNDER: include at least 3 different niches (e.g. Podcasts & Debates, Tech & AI, Business & Mindset, Cinema & Emotional Stories, Comedy & IRL, Gaming & Chaos).\n"
                "5. Double down on niches/styles that show higher views/likes in the data, while avoiding niches already overused today.\n"
                "6. Output ONLY valid JSON array of objects: [{\"niche\": \"...\", \"query\": \"...\", \"reason\": \"...\"}].\n\n"
                f"Channel Data:\n{json.dumps(summary_payload, indent=2)}"
            )

            raw_resp = generate_llm_response(
                prompt=prompt,
                gemini_models=["gemini-3.1-flash-lite", "gemini-3.5-flash-lite"],
                temperature=0.7,
                json_mode="array",
                task_complexity="research",
            )
            parsed = json.loads(raw_resp)
            if isinstance(parsed, list) and parsed:
                cleaned = []
                for item in parsed:
                    q_text = str(item.get("query", "")).strip()
                    if not q_text:
                        continue
                    # Strip outdated years or compilation wording if model slips
                    q_text = re.sub(r"\b202[0-5]\b", str(current_year), q_text)
                    q_text = re.sub(r"\b(compilation|montage)\b", "full stream", q_text, flags=re.IGNORECASE)
                    cleaned.append({
                        "niche": str(item.get("niche", "Podcasts & Debates")),
                        "query": re.sub(r"\s{2,}", " ", q_text).strip(),
                        "reason": str(item.get("reason", "Data-driven channel suggestion.")),
                    })
                if cleaned:
                    return cleaned
        except Exception as e:
            logger.warning(f"Gemini strategy generation fell back to rotation: {e}")

        return self._fallback_suggestions(used)

    def pick_next_autopilot_target(self, insights: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
        """Selects the single best next query for autopilot, enforcing daily niche diversity."""
        data = insights or self.fetch_channel_insights()
        state = load_autopilot_state()
        today_str = datetime.now().strftime("%Y-%m-%d")
        if state.get("date") != today_str:
            state["date"] = today_str
            state["today_niches"] = []
            save_autopilot_state(state)

        used_today = state.get("today_niches", [])
        suggestions = data.get("suggested_queries") or self._fallback_suggestions(used_today)

        # Prefer a suggestion whose niche hasn't been used today
        chosen = next((s for s in suggestions if s.get("niche") not in used_today), None)
        if not chosen:
            chosen = suggestions[0] if suggestions else self._fallback_suggestions(used_today)[0]

        used_today.append(chosen["niche"])
        state["today_niches"] = used_today
        state["last_query"] = chosen["query"]
        save_autopilot_state(state)
        return chosen


def load_autopilot_state() -> Dict[str, Any]:
    """Loads persistent autopilot configuration and daily tracking."""
    default_state = {
        "enabled": True,
        "daily_target": 3,
        "min_virality_score": 60,
        "auto_upload": True,
        "date": datetime.now().strftime("%Y-%m-%d"),
        "today_niches": [],
        "last_query": "",
    }
    if not AUTOPILOT_STATE_FILE.exists():
        return default_state
    try:
        with open(AUTOPILOT_STATE_FILE, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        default_state.update(loaded)
    except Exception:
        pass
    return default_state


def save_autopilot_state(state: Dict[str, Any]):
    """Persists autopilot configuration safely."""
    try:
        AUTOPILOT_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(AUTOPILOT_STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2, ensure_ascii=False)
    except Exception as e:
        logger.warning(f"Could not save autopilot state: {e}")
