"""Centralized Failure Audit Logger & Problematic Content Auto-Remover.

Ensures:
1. NO pipeline failure is ever silently ignored — every failure is recorded to
   `logs/pipeline_failures.json` (capped at 200) and logged at ERROR level.
2. Any problematic, unsafe, copyright-blocked, or QA-failed local video file is
   automatically deleted from disk (never left behind in `output/` or queued for upload),
   with an auditable record written to `logs/removed_content_log.json`.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.utils.config import LOGS_DIR
from src.utils.logger import logger

FAILURES_LOG_FILE = LOGS_DIR / "pipeline_failures.json"
REMOVED_LOG_FILE = LOGS_DIR / "removed_content_log.json"

PROBLEMATIC_PATTERNS = re.compile(
    r"\b("
    r"nsfw|porn|hentai|explicit sex|nude|naked|erotic|fetish|incest|rape|sexual assault|"
    r"suicide|self[- ]harm|kill myself|murder|gore|dismember|behead|torture|"
    r"free crypto giveaway|double your bitcoin|telegram pump|scam link"
    r")\b",
    re.IGNORECASE,
)


def _append_json_log(path: Path, entry: Dict[str, Any], max_items: int = 200) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    items: List[Dict[str, Any]] = []
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                items = loaded
        except Exception:
            items = []
    items.append(entry)
    items = items[-max_items:]
    path.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")


def _read_json_log(path: Path, limit: int = 50) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(loaded, list):
            return list(reversed(loaded[-limit:]))
    except Exception:
        pass
    return []


def is_problematic_content(text: str) -> Optional[str]:
    """Returns matched reason string if text contains policy-violating/problematic content, else None."""
    if not text:
        return None
    m = PROBLEMATIC_PATTERNS.search(str(text))
    return f"policy_match:{m.group(0).lower()}" if m else None


def record_pipeline_failure(
    *,
    stage: str,
    target: str,
    reason: str,
    severity: str = "error",
    extra: Optional[Dict[str, Any]] = None,
    log_file: Optional[Path] = None,
) -> Dict[str, Any]:
    """Records a pipeline or upload failure loudly so it is never silently ignored."""
    entry: Dict[str, Any] = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "stage": str(stage or "unknown")[:48],
        "target": str(target or "")[:160],
        "reason": str(reason or "Unknown failure")[:400],
        "severity": str(severity or "error")[:16],
    }
    if extra:
        entry.update(extra)
    _append_json_log(Path(log_file or FAILURES_LOG_FILE), entry)
    logger.error(f"[FAILURE:{entry['stage']}] {entry['target']} -> {entry['reason']}")
    return entry


def remove_problematic_content(
    *,
    file_path: Optional[str] = None,
    title: str = "",
    stage: str = "safety_gate",
    reason: str = "Policy/QA check failed",
    video_id: str = "",
    log_file: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Deletes a problematic/QA-failed local video file immediately and records an audit entry.
    If `video_id` is present (already uploaded), flags it for manual/YouTube-API takedown review.
    """
    deleted = False
    if file_path:
        p = Path(file_path)
        if p.exists() and p.is_file():
            try:
                p.unlink()
                deleted = True
            except Exception as exc:
                record_pipeline_failure(
                    stage="content_removal",
                    target=str(p.name),
                    reason=f"Could not delete problematic file: {exc}",
                )

    entry: Dict[str, Any] = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "stage": str(stage or "safety_gate")[:48],
        "title": str(title or "")[:160],
        "file_path": str(file_path or ""),
        "file_deleted": deleted,
        "youtube_video_id": str(video_id or ""),
        "reason": str(reason or "")[:360],
    }
    _append_json_log(Path(log_file or REMOVED_LOG_FILE), entry)
    logger.warning(
        f"[REMOVED_CONTENT:{entry['stage']}] deleted={deleted} title='{entry['title'][:60]}' reason={entry['reason']}"
    )
    return entry


def list_failures(limit: int = 50, log_file: Optional[Path] = None) -> List[Dict[str, Any]]:
    return _read_json_log(Path(log_file or FAILURES_LOG_FILE), limit=limit)


def list_removed_content(limit: int = 50, log_file: Optional[Path] = None) -> List[Dict[str, Any]]:
    return _read_json_log(Path(log_file or REMOVED_LOG_FILE), limit=limit)
