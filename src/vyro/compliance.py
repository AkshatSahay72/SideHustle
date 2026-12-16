"""Campaign-Specific Compliance Engine (Phase 5).

Produces a structured compliance report for every Vyro clip before publication.
Pauses any unclear or high-risk clip in PAUSED_APPROVAL rather than guessing.
"""

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.vyro.db import VyroDatabase

PERSONAL_BRAND_MARKERS = ("akisidehustle", "aki sidehustle", "subscribe to aki", "sidehustle channel")
RESTRICTED_CLAIM_PHRASES = (
    "guaranteed income",
    "guaranteed profit",
    "get rich quick",
    "100% guaranteed money",
    "easy passive income guaranteed",
)
PLATFORM_MAX_SECONDS = {
    "youtube_shorts": 60.0,
    "instagram_reels": 90.0,
    "x_twitter": 140.0,
    "tiktok": 180.0,
}


class VyroComplianceEngine:
    """Verifies campaign rules, FTC disclosures, branding isolation, and rate limits."""

    def __init__(self, db: Optional[VyroDatabase] = None):
        self.db = db or VyroDatabase()

    def verify_clip(self, campaign: Dict[str, Any], job: Dict[str, Any]) -> Dict[str, Any]:
        checks: List[Dict[str, Any]] = []
        blockers: List[str] = []
        warnings: List[str] = []

        cid = campaign["campaign_id"]
        platform = (job.get("platform") or "youtube_shorts").lower()
        caption = (job.get("caption_text") or "").strip()
        title = (job.get("title") or "").strip()
        combined_text = f"{title}\n{caption}".lower()

        # 1. Campaign authorization & unusual license check
        auth_ok = campaign.get("authorization_status") == "authorized"
        unusual = bool(campaign.get("unusual_license_flag"))
        checks.append({"check": "campaign_authorization", "passed": auth_ok, "detail": campaign.get("authorization_status")})
        if not auth_ok:
            blockers.append("Campaign participation not yet authorized by user.")
        if unusual and not auth_ok:
            blockers.append("Unusual license (e.g., perpetual/irrevocable) flagged; explicit authorization required.")

        # 2. Deadline & budget check
        dl_ok = True
        dl = (campaign.get("deadline_at") or "").strip()
        if dl:
            try:
                dl_dt = datetime.fromisoformat(dl.replace("Z", "+00:00"))
                if dl_dt.tzinfo is None:
                    dl_dt = dl_dt.replace(tzinfo=timezone.utc)
                if dl_dt <= datetime.now(timezone.utc):
                    dl_ok = False
                    blockers.append(f"Campaign deadline expired ({dl}).")
            except ValueError:
                warnings.append(f"Could not parse deadline '{dl}'.")
        rem_budget = float(campaign.get("remaining_budget_usd", 0.0))
        if rem_budget <= 0:
            blockers.append("Campaign remaining budget is $0.")
        checks.append({"check": "deadline_and_budget", "passed": dl_ok and rem_budget > 0, "detail": f"budget=${rem_budget}"})

        # 3. Source material permissions
        allowed_sources = [s.strip() for s in (campaign.get("source_urls") or []) if s]
        src_url = (job.get("source_url") or "").strip()
        src_ok = bool(src_url) and (not allowed_sources or src_url in allowed_sources)
        checks.append({"check": "source_permissions", "passed": src_ok, "detail": src_url or "missing"})
        if not src_ok:
            blockers.append("Source URL is missing or not in campaign brief's permitted source list.")

        # 4. Required FTC / campaign disclosures
        req_disclosures = [d.lower() for d in (campaign.get("disclosures_required") or ["#ad"])]
        disc_ok = any(d in combined_text for d in req_disclosures) if req_disclosures else True
        checks.append({"check": "required_disclosures", "passed": disc_ok, "detail": req_disclosures})
        if not disc_ok:
            blockers.append(f"Missing required disclosure ({', '.join(req_disclosures)}).")

        # 5. Personal channel branding isolation
        brand_leak = any(marker in combined_text for marker in PERSONAL_BRAND_MARKERS)
        checks.append({"check": "branding_isolation", "passed": not brand_leak, "detail": "no personal branding"})
        if brand_leak:
            blockers.append("Personal channel branding detected in campaign clip metadata.")

        # 6. Restricted claims & campaign content restrictions
        claim_hit = [p for p in RESTRICTED_CLAIM_PHRASES if p in combined_text]
        reqs = campaign.get("content_requirements") or {}
        banned_words = [str(w).lower() for w in reqs.get("forbidden_terms", [])]
        banned_hit = [w for w in banned_words if w in combined_text]
        claims_ok = not claim_hit and not banned_hit
        checks.append({"check": "restricted_claims", "passed": claims_ok, "detail": claim_hit + banned_hit})
        if not claims_ok:
            blockers.append(f"Restricted claims or forbidden terms detected: {claim_hit + banned_hit}")

        # 7. Platform video length & file existence
        dur = float(job.get("clip_duration_sec") or 0.0)
        max_dur = min(float(reqs.get("max_duration_sec", 60.0)), PLATFORM_MAX_SECONDS.get(platform, 60.0))
        min_dur = float(reqs.get("min_duration_sec", 8.0))
        dur_ok = (dur == 0.0) or (min_dur <= dur <= max_dur)
        if dur == 0.0:
            warnings.append("Clip duration not yet measured; will verify before upload.")
        checks.append({"check": "platform_duration", "passed": dur_ok, "detail": f"{dur:.1f}s (limit {min_dur}-{max_dur}s)"})
        if not dur_ok:
            blockers.append(f"Clip duration {dur:.1f}s outside allowed range {min_dur}-{max_dur}s.")

        # 8. Posting frequency cap (<= 5 posts / account / campaign / 24h)
        acct_id = job.get("account_identity") or ""
        posts_24h = self.db.count_posts_last_24h(acct_id, cid) if acct_id else 0
        cap = int(reqs.get("max_posts_per_24h", 5))
        cap_ok = posts_24h < cap
        checks.append({"check": "posting_frequency", "passed": cap_ok, "detail": f"{posts_24h}/{cap} in 24h"})
        if not cap_ok:
            blockers.append(f"Daily campaign posting cap reached ({posts_24h}/{cap} in 24h).")

        # 9. Connected authorized account identity check (supports shared YouTube channel or dedicated Vyro account)
        acct_ok = bool(acct_id)
        checks.append({"check": "account_identity", "passed": acct_ok, "detail": acct_id or "unassigned"})
        if not acct_ok:
            blockers.append("No authorized social account assigned for campaign publishing.")

        # 10. Source file preservation check
        preserved = bool(job.get("source_preserved_path")) or bool(job.get("clip_path") and Path(job["clip_path"]).exists())
        checks.append({"check": "source_file_preserved", "passed": preserved, "detail": job.get("source_preserved_path") or job.get("clip_path") or "none"})
        if not preserved:
            warnings.append("Source/output file path not yet preserved on disk.")

        passed = len(blockers) == 0
        return {
            "passed": passed,
            "recommended_state": "COMPLIANCE_CHECKED" if passed else "PAUSED_APPROVAL",
            "checks": checks,
            "blockers": blockers,
            "warnings": warnings,
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }
