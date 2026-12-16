"""Vyro Platform Feasibility & Capability Matrix (Phase 1).

Grounded in official Vyro (Beast GCP, LLC) Creator Terms & Conditions, Help Center
documentation, and India regional availability constraints.
"""

from typing import Any, Dict, List

VYRO_PLATFORM_FACTS: Dict[str, Any] = {
    "operator": "Beast GCP, LLC (vyro.com)",
    "creator_eligibility": {
        "min_age": 18,
        "account_standing": "Public social accounts in good standing; Instagram requires Professional/Business account.",
        "india_available": True,
        "india_notes": (
            "Vyro is available to creators in India; geographic location determines eligible campaigns. "
            "TikTok is banned in India, so Indian creators must target YouTube Shorts, Instagram Reels, or X."
        ),
    },
    "supported_platforms": {
        "youtube_shorts": {"supported": True, "available_in_india": True, "auth_method": "YouTube Data API / OAuth"},
        "instagram_reels": {"supported": True, "available_in_india": True, "auth_method": "Instagram Professional/Business API"},
        "x_twitter": {"supported": True, "available_in_india": True, "auth_method": "X API / OAuth"},
        "tiktok": {"supported": True, "available_in_india": False, "auth_method": "TikTok API (restricted in India)"},
    },
    "campaign_mechanics": {
        "types": ["standard", "collab"],
        "collab_rule": "Collab campaigns require pre-posting review/approval before publishing live.",
        "min_views_per_post_typical": 5000,
        "min_views_rule": "Tracked individually per post, not cumulatively across clips.",
        "submission_rate_limit": "Typically max 5 posts per connected social account per campaign per 24 hours.",
        "source_file_retention": "Creators must preserve original source/edited files for review upon request.",
    },
    "payouts": {
        "gateway": "Whop",
        "kyc_required": True,
        "india_methods": ["Local Bank Transfer (via Whop KYC)", "PayPal (where supported)"],
        "min_withdrawal_usd": 10.0,
        "withdrawal_cadence_days": 7,
        "fx_fees_note": "USD to INR conversion / international payout fees may apply.",
    },
    "api_and_terms_restrictions": {
        "public_creator_api": False,
        "scraping_prohibited": True,
        "bot_submission_prohibited": True,
        "artificial_engagement_prohibited": True,
        "ftc_disclosure_required": True,
    },
}

CAPABILITY_MATRIX: Dict[str, List[Dict[str, str]]] = {
    "A_fully_automatable": [
        {
            "capability": "Brief Parsing & Opportunity Scoring",
            "method": "Local LLM (qwen3:4b via ModelRouter) + deterministic CPM/budget/deadline/effort scoring",
            "notes": "Runs locally on permitted/imported campaign briefs without touching Vyro servers.",
        },
        {
            "capability": "Clip Discovery, Transcription, Editing & Rendering",
            "method": "Existing SideHustle pipeline (yt-dlp on brief-permitted URLs, faster-whisper, FFmpeg 9:16, captions)",
            "notes": "Campaign-isolated output under output/vyro/<campaign_id>/ with source file preservation.",
        },
        {
            "capability": "Pre-Publication Compliance & Disclosure Verification",
            "method": "Local VyroComplianceEngine (FTC disclosures, no personal branding, cap <= 5/day, duration, license check)",
            "notes": "Pauses high-risk or unclear clips in PAUSED_APPROVAL rather than guessing.",
        },
        {
            "capability": "Resource-Aware Scheduling, Retry & Recovery",
            "method": "DailyMissionController + TaskScheduler + SQLite persistent state machine",
            "notes": "Protects personal YouTube channel daily goals before allocating spare capacity to Vyro.",
        },
        {
            "capability": "Performance Normalization & Shared Learning",
            "method": "Local SQLite analytics (views, earnings/hr, approval rate, hook/length/platform performance)",
            "notes": "Strictly isolated in logs/vyro_pipeline.db separate from personal channel growth_intelligence.db.",
        },
    ],
    "B_automatable_after_auth_or_approval": [
        {
            "capability": "Campaign Feed Discovery",
            "method": "Authorized feed URL / user-exported JSON / brief import + snapshot diffing",
            "notes": "No public Vyro creator API exists; scraping protected endpoints is prohibited.",
        },
        {
            "capability": "Campaign Participation & Unusual License Acceptance",
            "method": "Explicit user authorization gate (especially for Collab or perpetual/irrevocable license terms)",
            "notes": "Once authorized, routine clip production for that campaign runs autonomously.",
        },
        {
            "capability": "Social Account Publishing (YouTube Shorts / Reels / X)",
            "method": "Dedicated Vyro-linked OAuth tokens (YouTube Data API v3, etc.) separate from personal channel",
            "notes": "Requires initial user OAuth consent for the dedicated Vyro social identity.",
        },
        {
            "capability": "Vyro Submission & Review Tracking",
            "method": "Assisted submission handoff (live URL + preserved source path) or authorized webhook/import",
            "notes": "Vyro prohibits unauthorized bot submissions; never marks SUBMITTED without confirmation.",
        },
    ],
    "C_must_remain_manual": [
        {
            "capability": "Vyro & Whop Account Creation + KYC Verification",
            "method": "Manual web onboarding & government ID/bank verification",
            "notes": "Legal identity verification cannot and must not be automated.",
        },
        {
            "capability": "Binding Legal Terms & Payout/Withdrawal Initiation",
            "method": "Manual user confirmation inside Vyro/Whop UI",
            "notes": "Financial transactions, withdrawals ($10 min / 7-day cadence), and binding contracts require human sign-off.",
        },
        {
            "capability": "TikTok Publishing from India",
            "method": "Not available in India",
            "notes": "Excluded automatically for India-based creator profiles during platform compatibility checks.",
        },
    ],
}


def get_capability_matrix() -> Dict[str, Any]:
    """Returns the verified Vyro feasibility & capability matrix."""
    return {
        "platform_facts": VYRO_PLATFORM_FACTS,
        "capability_matrix": CAPABILITY_MATRIX,
    }


def get_platform_compatibility(platforms: List[str], region: str = "IN") -> Dict[str, Any]:
    """Checks which campaign platforms are usable from the creator's region."""
    region_upper = (region or "IN").strip().upper()
    usable: List[str] = []
    excluded: List[Dict[str, str]] = []
    for raw in platforms or []:
        p = raw.strip().lower().replace(" ", "_")
        if p in ("tiktok",) and region_upper == "IN":
            excluded.append({"platform": p, "reason": "TikTok is unavailable in India"})
        elif p in ("youtube", "youtube_shorts", "shorts"):
            usable.append("youtube_shorts")
        elif p in ("instagram", "instagram_reels", "reels"):
            usable.append("instagram_reels")
        elif p in ("x", "twitter", "x_twitter"):
            usable.append("x_twitter")
        elif p == "tiktok":
            usable.append("tiktok")
        else:
            excluded.append({"platform": p, "reason": "Unsupported platform"})
    # Deduplicate preserving order
    usable = list(dict.fromkeys(usable))
    return {"region": region_upper, "usable_platforms": usable, "excluded_platforms": excluded, "compatible": len(usable) > 0}
