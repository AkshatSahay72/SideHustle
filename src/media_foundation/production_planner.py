"""Adaptive Production Planner (Section 8).

Converts an input brief or content objective into a resumable, dependency-ordered
execution plan by selecting validated capabilities dynamically from CapabilitiesRegistry.
"""

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from src.media_foundation.capabilities_registry import CapabilitiesRegistry


class AdaptiveProductionPlanner:
    """Builds resumable, resource-aware media production plans."""

    def __init__(self, registry: Optional[CapabilitiesRegistry] = None):
        self.registry = registry or CapabilitiesRegistry()

    def build_plan(
        self,
        *,
        content_objective: str,
        content_format: str = "shorts",
        source_media_path: str = "",
        needs_voiceover: bool = True,
        requires_rights_approval: bool = False,
        target_platform: str = "youtube",
    ) -> Dict[str, Any]:
        fmt = "long_form" if content_format.lower() in ("long_form", "longform", "long") else "shorts"
        selected = self.registry.select_for_format(content_format=fmt, needs_voiceover=needs_voiceover)
        plan_id = f"plan_{uuid.uuid4().hex[:10]}"

        steps: List[Dict[str, Any]] = []
        prev_id: Optional[str] = None
        heavy_count = 0

        for idx, cap in enumerate(selected, start=1):
            step_id = f"{plan_id}_s{idx}"
            if cap["resource_tier"] == "heavy":
                heavy_count += 1
            needs_approval = bool(cap.get("requires_approval")) or (requires_rights_approval and cap["name"] == "publishing")
            steps.append({
                "step_id": step_id,
                "order": idx,
                "capability": cap["name"],
                "module_path": cap["module_path"],
                "resource_tier": cap["resource_tier"],
                "depends_on": prev_id,
                "requires_approval": needs_approval,
                "status": "pending",
                "resumable": True,
            })
            prev_id = step_id

        output_dir = f"output/{'longform' if fmt == 'long_form' else 'shorts'}/{plan_id}"
        return {
            "plan_id": plan_id,
            "content_objective": content_objective,
            "content_format": fmt,
            "target_platform": target_platform,
            "source_media_path": source_media_path,
            "source_media_preserved": True,
            "execution_policy": "sequential_heavy_only",
            "estimated_heavy_steps": heavy_count,
            "expected_output_dir": output_dir,
            "approval_required_before_publish": requires_rights_approval,
            "steps": steps,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
