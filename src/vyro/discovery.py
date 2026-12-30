"""Autonomous Vyro Campaign Discovery Worker (Phase 2).

Uses ONLY permitted methods:
1. Official/authorized feed URL if configured via VYRO_FEED_URL env var.
2. Assisted campaign JSON/brief import (user-exported or pasted briefs).
3. Historical snapshot comparison to detect brief changes, budget drops, deadlines, and closures.

Never scrapes protected Vyro endpoints or bypasses authentication.
"""

import json
import os
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.utils.config import LOGS_DIR
from src.utils.logger import logger
from src.vyro.db import VyroDatabase
from src.vyro.feasibility import get_platform_compatibility

VYRO_IMPORT_INBOX = LOGS_DIR / "vyro_campaign_inbox.json"
VYRO_MONITOR_STATE_FILE = LOGS_DIR / "vyro_monitor_state.json"


class VyroCampaignDiscovery:
    """Discovers and monitors Vyro campaigns through permitted channels."""

    def __init__(self, db: Optional[VyroDatabase] = None, feed_url: Optional[str] = None, state_file: Optional[Path] = None):
        self.db = db or VyroDatabase()
        self.feed_url = (feed_url or os.getenv("VYRO_FEED_URL", "")).strip()
        self.state_file = Path(state_file or VYRO_MONITOR_STATE_FILE)

    def get_monitor_state(self) -> Dict[str, Any]:
        if self.state_file.exists():
            try:
                return json.loads(self.state_file.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {
            "last_successful_check": None,
            "availability_state": "no_campaigns_available",
            "reason_no_work": "No campaigns checked yet.",
            "india_eligible_count": 0,
        }

    def _save_monitor_state(self, state: Dict[str, Any]):
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")

    def is_dormant(self) -> bool:
        return self.get_monitor_state().get("availability_state") == "DORMANT_REGION_UNAVAILABLE"

    def set_dormant(self, reason: str = "Vyro archived operationally: campaigns unavailable in India.") -> Dict[str, Any]:
        now_iso = datetime.now(timezone.utc).isoformat()
        state = {
            "last_successful_check": self.get_monitor_state().get("last_successful_check"),
            "last_attempt_at": now_iso,
            "availability_state": "DORMANT_REGION_UNAVAILABLE",
            "reason_no_work": reason,
            "india_eligible_count": 0,
            "reactivatable": True,
        }
        self._save_monitor_state(state)
        return state

    def reactivate(self) -> Dict[str, Any]:
        now_iso = datetime.now(timezone.utc).isoformat()
        state = {
            "last_successful_check": self.get_monitor_state().get("last_successful_check"),
            "last_attempt_at": now_iso,
            "availability_state": "no_campaigns_available",
            "reason_no_work": "Reactivated; ready for discovery.",
            "india_eligible_count": 0,
            "reactivatable": True,
        }
        self._save_monitor_state(state)
        return state

    def run_discovery_cycle(self) -> Dict[str, Any]:
        """Runs a non-destructive discovery & monitoring cycle with explicit availability states."""
        if self.is_dormant():
            mon = self.get_monitor_state()
            return {
                "status": "dormant",
                "discovered": 0,
                "updated": 0,
                "alerts": [],
                "active_campaigns": 0,
                "monitor_state": mon,
                "campaigns": [],
            }
        discovered = 0
        updated = 0
        alerts: List[str] = []
        campaigns_ingested: List[Dict[str, Any]] = []
        auth_error = False
        tech_error = False

        # 1. Optional authorized feed URL
        if self.feed_url:
            try:
                req = urllib.request.Request(self.feed_url, headers={"User-Agent": "SideHustle-Vyro-Client/1.0"})
                with urllib.request.urlopen(req, timeout=10) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                items = payload if isinstance(payload, list) else payload.get("campaigns", [])
                res = self.ingest_campaigns(items, source="official_feed")
                discovered += res["discovered"]
                updated += res["updated"]
                campaigns_ingested.extend(res["campaigns"])
            except Exception as e:
                msg = str(e)
                if "401" in msg or "403" in msg or "auth" in msg.lower():
                    auth_error = True
                else:
                    tech_error = True
                alerts.append(f"Authorized feed fetch failed: {e}")
                logger.warning(f"[VyroDiscovery] Feed error: {e}")

        # 2. Assisted inbox file (user-exported JSON dropped into logs/vyro_campaign_inbox.json)
        if VYRO_IMPORT_INBOX.exists():
            try:
                raw = json.loads(VYRO_IMPORT_INBOX.read_text(encoding="utf-8"))
                items = raw if isinstance(raw, list) else raw.get("campaigns", [])
                if items:
                    res = self.ingest_campaigns(items, source="assisted_import")
                    discovered += res["discovered"]
                    updated += res["updated"]
                    campaigns_ingested.extend(res["campaigns"])
            except Exception as e:
                tech_error = True
                alerts.append(f"Assisted inbox parse failed: {e}")
                logger.warning(f"[VyroDiscovery] Inbox parse error: {e}")

        # 3. Monitor active campaigns for deadlines & budget exhaustion
        monitor_alerts = self.monitor_active_campaigns()
        alerts.extend(monitor_alerts)

        active = self.db.list_campaigns(status="active")
        india_eligible = sum(
            1 for c in active if get_platform_compatibility(c.get("platforms") or [], region="IN")["compatible"]
        )

        if auth_error:
            avail_state = "auth_failure"
            reason_no_work = alerts[0] if alerts else "Vyro authentication failed."
        elif tech_error and not active:
            avail_state = "technical_failure"
            reason_no_work = alerts[0] if alerts else "Technical error during discovery check."
        elif not active:
            avail_state = "no_campaigns_available"
            reason_no_work = "Vyro dashboard currently has 0 active campaigns."
        elif india_eligible == 0:
            avail_state = "india_ineligible"
            reason_no_work = "Active campaigns exist, but none support India-available platforms."
        else:
            avail_state = "campaigns_available"
            reason_no_work = ""

        now_iso = datetime.now(timezone.utc).isoformat()
        mon_state = {
            "last_successful_check": now_iso if not (auth_error or tech_error) else self.get_monitor_state().get("last_successful_check"),
            "last_attempt_at": now_iso,
            "availability_state": avail_state,
            "reason_no_work": reason_no_work,
            "india_eligible_count": india_eligible,
        }
        self._save_monitor_state(mon_state)

        return {
            "status": "ok" if not (auth_error or tech_error) else avail_state,
            "discovered": discovered,
            "updated": updated,
            "alerts": alerts,
            "active_campaigns": len(active),
            "monitor_state": mon_state,
            "campaigns": campaigns_ingested,
        }

    def ingest_campaigns(self, items: List[Dict[str, Any]], source: str = "assisted_import") -> Dict[str, Any]:
        discovered = 0
        updated = 0
        out = []
        for item in items or []:
            if not isinstance(item, dict):
                continue
            item_copy = dict(item)
            item_copy["discovery_source"] = source
            res = self.db.upsert_campaign(item_copy)
            changes = res.get("changes", [])
            if "discovered" in changes:
                discovered += 1
            elif changes:
                updated += 1
            out.append(res)
        return {"discovered": discovered, "updated": updated, "campaigns": out}

    def monitor_active_campaigns(self) -> List[str]:
        """Checks active campaigns for expired deadlines or exhausted budgets."""
        now = datetime.now(timezone.utc)
        alerts: List[str] = []
        for c in self.db.list_campaigns(status="active", limit=100):
            cid = c["campaign_id"]
            rem_budget = float(c.get("remaining_budget_usd", 0.0))
            if rem_budget <= 0.0:
                self.db.upsert_campaign({"campaign_id": cid, "status": "closed", "remaining_budget_usd": 0.0})
                alerts.append(f"Campaign '{c['title']}' closed: remaining budget exhausted ($0).")
                continue

            dl = (c.get("deadline_at") or "").strip()
            if dl:
                try:
                    dl_dt = datetime.fromisoformat(dl.replace("Z", "+00:00"))
                    if dl_dt.tzinfo is None:
                        dl_dt = dl_dt.replace(tzinfo=timezone.utc)
                    hours_left = (dl_dt - now).total_seconds() / 3600.0
                    if hours_left <= 0:
                        self.db.upsert_campaign({"campaign_id": cid, "status": "closed"})
                        alerts.append(f"Campaign '{c['title']}' closed: deadline passed ({dl}).")
                    elif hours_left <= 24:
                        alerts.append(f"Deadline alert: '{c['title']}' expires in {hours_left:.1f}h.")
                except ValueError:
                    pass
        return alerts
