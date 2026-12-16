"""SideHustle Core — Executive Brain (Phase 4: Goal Decomposition & Orchestration)

Understands user goals, retrieves workspace context from MemoryBrain, plans
multi-step workflows constrained strictly to registered SkillBrain skills via
ModelRouter, enqueues chained tasks into TaskScheduler, executes safe steps,
and produces a clear execution report.
"""

import json
from typing import Dict, Any, List, Optional

from src.core.resource_manager import ResourceManager
from src.core.model_router import ModelRouter
from src.core.memory_brain import MemoryBrain
from src.core.skill_brain import SkillBrain
from src.core.scheduler import TaskScheduler
from src.utils.logger import logger


class ExecutiveBrain:
    """Goal-driven orchestrator connecting Memory, ModelRouter, SkillBrain, and TaskScheduler."""

    def __init__(
        self,
        resource_manager: Optional[ResourceManager] = None,
        model_router: Optional[ModelRouter] = None,
        memory_brain: Optional[MemoryBrain] = None,
        skill_brain: Optional[SkillBrain] = None,
        scheduler: Optional[TaskScheduler] = None,
    ):
        self.rm = resource_manager or ResourceManager()
        self.mr = model_router or ModelRouter(self.rm)
        self.mb = memory_brain or MemoryBrain(resource_manager=self.rm)
        self.sb = skill_brain or SkillBrain(resource_manager=self.rm, memory_brain=self.mb)
        self.ts = scheduler or TaskScheduler()

    def plan_goal(
        self,
        goal: str,
        workspace_id: str = "youtube_sidehustle",
        max_steps: int = 4,
    ) -> List[Dict[str, Any]]:
        """Decomposes a goal into a validated list of registered SkillBrain steps."""
        skills = self.sb.list_skills()
        valid_names = {s["name"] for s in skills}
        mem_ctx = self.mb.retrieve_memories(workspace_id, goal, limit=3)

        skills_desc = "\n".join(
            f"- {s['name']}: {s['description']} (inputs={list(s['input_schema'].keys())}, permission={s['permission_level']})"
            for s in skills
        )
        mem_desc = "\n".join(
            f"- [{m['memory_type']}] {m['title']}: {m['content']}"
            for m in mem_ctx.get("items", [])
        ) or "None"

        prompt = (
            "You are SideHustle Core's Executive Brain.\n"
            f"Workspace: {workspace_id}\n"
            f"Goal: {goal}\n\n"
            f"Relevant Memories:\n{mem_desc}\n\n"
            f"Available Skills (ONLY use exact skill names listed below):\n{skills_desc}\n\n"
            f"Return ONLY a JSON array of at most {max_steps} steps:\n"
            '[{"skill_name": "...", "payload": {}, "priority": 5, "rationale": "..."}]'
        )

        steps: List[Dict[str, Any]] = []
        try:
            raw, provider = self.mr.route_and_generate(
                prompt=prompt,
                task_complexity="routine",
                json_mode="array",
                temperature=0.2,
            )
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                for item in parsed[:max_steps]:
                    sname = str(item.get("skill_name", "")).strip()
                    if sname in valid_names:
                        steps.append({
                            "skill_name": sname,
                            "payload": dict(item.get("payload") or {}),
                            "priority": int(item.get("priority", 5)),
                            "rationale": str(item.get("rationale", "")),
                            "planned_by": provider,
                        })
        except Exception as e:
            logger.debug(f"[ExecutiveBrain] Falling back to deterministic plan: {e}")

        # Safe deterministic fallback if LLM returned no valid registered skills
        if not steps:
            if "check_resources" in valid_names:
                steps.append({
                    "skill_name": "check_resources",
                    "payload": {},
                    "priority": 8,
                    "rationale": "Verify system RAM/VRAM headroom before work.",
                    "planned_by": "deterministic",
                })
            if "memory_search" in valid_names:
                steps.append({
                    "skill_name": "memory_search",
                    "payload": {"workspace_id": workspace_id, "query": goal},
                    "priority": 6,
                    "rationale": "Retrieve relevant workspace context.",
                    "planned_by": "deterministic",
                })
        return steps

    def execute_goal(
        self,
        goal: str,
        workspace_id: str = "youtube_sidehustle",
        run_immediately: bool = True,
        max_steps: int = 4,
    ) -> Dict[str, Any]:
        """Plans a goal, enqueues chained tasks in TaskScheduler, and optionally executes autonomous steps."""
        plan = self.plan_goal(goal=goal, workspace_id=workspace_id, max_steps=max_steps)
        enqueued_ids: List[int] = []
        prev_id: Optional[int] = None

        for step in plan:
            res = self.ts.enqueue(
                workspace_id=workspace_id,
                skill_name=step["skill_name"],
                payload=step["payload"],
                priority=step.get("priority", 5),
                depends_on_task_id=prev_id,
            )
            tid = int(res["id"])
            enqueued_ids.append(tid)
            prev_id = tid

        executions: List[Dict[str, Any]] = []
        if run_immediately:
            for _ in enqueued_ids:
                out = self.ts.run_next_due_task(self.sb, workspace_id=workspace_id)
                executions.append(out)
                if out.get("status") not in ("completed",):
                    break

        self.mb.record_decision(
            workspace_id=workspace_id,
            decision_title=f"Goal Plan: {goal[:60]}",
            chosen_option=" -> ".join(s["skill_name"] for s in plan) or "none",
            rationale=f"Enqueued {len(enqueued_ids)} step(s)",
            outcome=executions[-1].get("status", "queued") if executions else "queued",
        )

        return {
            "goal": goal,
            "workspace_id": workspace_id,
            "plan": plan,
            "enqueued_task_ids": enqueued_ids,
            "executions": executions,
        }
