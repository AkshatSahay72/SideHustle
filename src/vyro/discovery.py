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

VYRO_IMPORT_INBOX = LOGS_DIR / "vyro_campaign_inbox.json"


class VyroCampaignDiscovery:
    """Discovers and monitors Vyro campaigns through permitted channels."""

    def __init__(self, db: Optional[VyroDatabase] = None, feed_url: Optional[str] = None):
        self.db = db or VyroDatabase()
        self.feed_url = (feed_url or os.getenv("VYRO_FEED_URL", "")).strip()

    def run_discovery_cycle(self) -> Dict[str, Any]:
        """Runs a non-destructive discovery & monitoring cycle."""
        discovered = 0
        updated = 0
        alerts: List[str] = []
        campaigns_ingested: List[Dict[str, Any]] = []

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
                alerts.append(f"Assisted inbox parse failed: {e}")
                logger.warning(f"[VyroDiscovery] Inbox parse error: {e}")

        # 3. Monitor active campaigns for deadlines & budget exhaustion
        monitor_alerts = self.monitor_active_campaigns()
        alerts.extend(monitor_alerts)

        return {
            "status": "ok",
            "discovered": discovered,
            "updated": updated,
            "alerts": alerts,
            "active_campaigns": len(self.db.list_campaigns(status="active")),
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
