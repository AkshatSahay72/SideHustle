"""SideHustle Core — Skill Brain (Phase 4: Typed Skill Registry & Permission Enforcement)

Defines structured skills with input/output schemas, dependency declarations,
permission levels ('autonomous' vs 'requires_approval'), resource checks, timeouts,
and failure recovery logging. LLMs cannot execute arbitrary shell commands.
"""

import time
import concurrent.futures
from enum import Enum
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from src.core.resource_manager import ResourceManager
from src.core.memory_brain import MemoryBrain
from src.utils.logger import logger


class PermissionLevel(str, Enum):
    AUTONOMOUS = "autonomous"
    REQUIRES_APPROVAL = "requires_approval"


@dataclass
class SkillDefinition:
    name: str
    description: str
    input_schema: Dict[str, str]
    output_schema: Dict[str, str]
    handler: Callable[[Dict[str, Any]], Dict[str, Any]]
    permission_level: PermissionLevel = PermissionLevel.AUTONOMOUS
    dependencies: List[str] = field(default_factory=list)
    timeout_sec: float = 30.0
    requires_heavy_resources: bool = False
    recovery_hint: str = "Verify inputs and retry if transient."


class SkillBrain:
    """Registry and safe execution engine for SideHustle Core skills."""

    def __init__(
        self,
        resource_manager: Optional[ResourceManager] = None,
        memory_brain: Optional[MemoryBrain] = None,
    ):
        self.rm = resource_manager or ResourceManager()
        self.mb = memory_brain or MemoryBrain(resource_manager=self.rm)
        self._skills: Dict[str, SkillDefinition] = {}
        self._register_builtin_skills()

    def register(self, skill: SkillDefinition):
        self._skills[skill.name] = skill

    def list_skills(self) -> List[Dict[str, Any]]:
        return [
            {
                "name": s.name,
                "description": s.description,
                "input_schema": s.input_schema,
                "output_schema": s.output_schema,
                "dependencies": s.dependencies,
                "permission_level": s.permission_level.value,
                "timeout_sec": s.timeout_sec,
                "requires_heavy_resources": s.requires_heavy_resources,
            }
            for s in self._skills.values()
        ]

    def get_skill(self, name: str) -> Optional[SkillDefinition]:
        return self._skills.get(name)

    def execute(
        self,
        name: str,
        params: Optional[Dict[str, Any]] = None,
        workspace_id: str = "youtube_sidehustle",
        approved: bool = False,
    ) -> Dict[str, Any]:
        skill = self._skills.get(name)
        if not skill:
            return {"status": "error", "error": f"Unknown skill '{name}' (blocked)."}

        payload = params or {}

        # 1. Workspace status & permission gate
        try:
            from src.core.workspace_manager import WorkspaceManager
            ws = WorkspaceManager().get_workspace(workspace_id)
            if ws and ws.get("status") != "active":
                return {"status": "blocked_workspace", "error": f"Workspace '{workspace_id}' is '{ws.get('status')}' (not active)."}
        except Exception:
            pass

        # 2. Skill-level approval gate
        if skill.permission_level == PermissionLevel.REQUIRES_APPROVAL and not approved:
            return {
                "status": "blocked_approval",
                "error": f"Skill '{name}' requires explicit user approval.",
            }

        # 2. Input schema validation (required keys)
        missing = [k for k in skill.input_schema.keys() if k not in payload]
        if missing:
            return {
                "status": "error",
                "error": f"Missing required input keys for '{name}': {missing}",
            }

        # 3. Fail-closed resource check for heavy skills
        if skill.requires_heavy_resources:
            ok, reason = self.rm.can_run_heavy_task()
            if not ok:
                return {"status": "deferred_resources", "error": reason}

        # 4. Timeout-bounded execution
        t0 = time.time()
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                fut = pool.submit(skill.handler, payload)
                result = fut.result(timeout=skill.timeout_sec)
            dt = round(time.time() - t0, 3)
            self.mb.record_task(
                workspace_id=workspace_id,
                task_name=f"skill:{name}",
                status="success",
                summary=f"Executed {name} in {dt}s",
                duration_sec=dt,
            )
            return {"status": "success", "result": result, "duration_sec": dt}
        except concurrent.futures.TimeoutError:
            dt = round(time.time() - t0, 3)
            err_msg = f"Skill '{name}' timed out after {skill.timeout_sec}s"
            self.mb.record_task(
                workspace_id=workspace_id,
                task_name=f"skill:{name}",
                status="failed",
                error_detail=err_msg,
                recovery_step=skill.recovery_hint,
                duration_sec=dt,
            )
            return {"status": "error", "error": err_msg, "recovery_hint": skill.recovery_hint}
        except Exception as e:
            dt = round(time.time() - t0, 3)
            logger.warning(f"[SkillBrain] '{name}' failed: {e}")
            self.mb.record_task(
                workspace_id=workspace_id,
                task_name=f"skill:{name}",
                status="failed",
                error_detail=str(e),
                recovery_step=skill.recovery_hint,
                duration_sec=dt,
            )
            return {"status": "error", "error": str(e), "recovery_hint": skill.recovery_hint}

    def _register_builtin_skills(self):
        self.register(
            SkillDefinition(
                name="check_resources",
                description="Inspect real RAM, RTX 3050 VRAM, idle seconds, power state, and operating mode.",
                input_schema={},
                output_schema={"mode": "str", "ram": "dict", "gpu": "dict"},
                handler=lambda _: self.rm.get_snapshot(),
                permission_level=PermissionLevel.AUTONOMOUS,
                timeout_sec=8.0,
            )
        )
        self.register(
            SkillDefinition(
                name="memory_search",
                description="Retrieve workspace-isolated memories using semantic or lexical matching.",
                input_schema={"workspace_id": "str", "query": "str"},
                output_schema={"mode": "str", "items": "list"},
                handler=lambda p: self.mb.retrieve_memories(
                    workspace_id=str(p["workspace_id"]),
                    query=str(p["query"]),
                    limit=int(p.get("limit", 5)),
                ),
                permission_level=PermissionLevel.AUTONOMOUS,
                timeout_sec=30.0,
            )
        )
        self.register(
            SkillDefinition(
                name="youtube_insights_snapshot",
                description="Fetch YouTube channel insights & persist Growth Intelligence SQLite snapshots.",
                input_schema={},
                output_schema={"connected": "bool", "today_youtube_count": "int"},
                handler=self._handle_youtube_insights,
                permission_level=PermissionLevel.AUTONOMOUS,
                dependencies=["youtube_api"],
                timeout_sec=30.0,
            )
        )
        self.register(
            SkillDefinition(
                name="backup_databases",
                description="Create an online SQLite backup of all SideHustle Core and YouTube workspace databases.",
                input_schema={},
                output_schema={"status": "str", "databases": "list"},
                handler=self._handle_backup,
                permission_level=PermissionLevel.AUTONOMOUS,
                timeout_sec=20.0,
            )
        )
        self.register(
            SkillDefinition(
                name="run_learning_experiment",
                description="Run data-gated Stage 2 Ridge regression vs baseline comparison on linked analytics snapshots.",
                input_schema={},
                output_schema={"status": "str", "promoted": "bool"},
                handler=lambda _: self._handle_learning(),
                permission_level=PermissionLevel.AUTONOMOUS,
                timeout_sec=25.0,
            )
        )
        self.register(
            SkillDefinition(
                name="inspect_media",
                description="Inspect local audio/video file integrity, duration, and streams via ffprobe.",
                input_schema={"file_path": "str"},
                output_schema={"status": "str", "duration_sec": "float"},
                handler=lambda p: self._handle_inspect_media(p),
                permission_level=PermissionLevel.AUTONOMOUS,
                timeout_sec=15.0,
            )
        )
        self.register(
            SkillDefinition(
                name="run_youtube_clip_batch",
                description="Run an autonomous YouTube Shorts clipping & upload batch for a topic/URL.",
                input_schema={"query_or_url": "str"},
                output_schema={"status": "str", "uploaded_count": "int"},
                handler=self._handle_youtube_batch,
                permission_level=PermissionLevel.AUTONOMOUS,
                dependencies=["youtube_api", "whisper", "ffmpeg"],
                timeout_sec=1800.0,
                requires_heavy_resources=True,
                recovery_hint="Check network, OAuth token, and RAM/VRAM headroom before retrying.",
            )
        )
        self.register(
            SkillDefinition(
                name="vyro_discover_campaigns",
                description="Run Vyro campaign discovery via authorized feed/inbox and monitor deadlines & budgets.",
                input_schema={},
                output_schema={"status": "str", "active_campaigns": "int"},
                handler=lambda _: self._handle_vyro_discover(),
                permission_level=PermissionLevel.AUTONOMOUS,
                timeout_sec=30.0,
            )
        )
        self.register(
            SkillDefinition(
                name="vyro_rank_opportunities",
                description="Evaluate and rank Vyro campaigns by realistic earnings per hour, India compatibility, and eligibility.",
                input_schema={},
                output_schema={"ranked": "list"},
                handler=lambda _: self._handle_vyro_rank(),
                permission_level=PermissionLevel.AUTONOMOUS,
                timeout_sec=20.0,
            )
        )
        self.register(
            SkillDefinition(
                name="vyro_run_cycle",
                description="Execute an autonomous Vyro production/compliance/recovery cycle respecting resource limits.",
                input_schema={"allow_heavy": "bool"},
                output_schema={"status": "str"},
                handler=self._handle_vyro_cycle,
                permission_level=PermissionLevel.AUTONOMOUS,
                dependencies=["whisper", "ffmpeg"],
                timeout_sec=1200.0,
                requires_heavy_resources=True,
            )
        )
        self.register(
            SkillDefinition(
                name="run_core_improvement_cycle",
                description="Observe task bottlenecks and run an isolated test-gated self-development verification check.",
                input_schema={"target_component": "str"},
                output_schema={"status": "str", "test_passed": "bool"},
                handler=lambda p: self._handle_core_improvement(p),
                permission_level=PermissionLevel.AUTONOMOUS,
                timeout_sec=90.0,
            )
        )
        self.register(
            SkillDefinition(
                name="generate_daily_report",
                description="Generate the 10-section daily autonomous report across YouTube, Vyro, Core Dev, and Learning.",
                input_schema={},
                output_schema={"date": "str", "report_path": "str"},
                handler=lambda _: self._handle_daily_report(),
                permission_level=PermissionLevel.AUTONOMOUS,
                timeout_sec=30.0,
            )
        )
        self.register(
            SkillDefinition(
                name="refresh_trends",
                description="Fetch public RSS trends into TrendIntelligenceAgent without cloud AI or scraping bypass.",
                input_schema={},
                output_schema={"status": "str", "ingested": "int"},
                handler=lambda _: self._handle_refresh_trends(),
                permission_level=PermissionLevel.AUTONOMOUS,
                timeout_sec=30.0,
            )
        )
        self.register(
            SkillDefinition(
                name="sync_intelligence",
                description="Backfill predictions vs actuals, refresh identities/hooks, and calibrate scoring model out-of-sample.",
                input_schema={},
                output_schema={"evaluated_videos": "int"},
                handler=lambda _: self._handle_sync_intelligence(),
                permission_level=PermissionLevel.AUTONOMOUS,
                timeout_sec=45.0,
            )
        )
        self.register(
            SkillDefinition(
                name="plan_weekly_longform",
                description="Evaluate Shorts-to-long-form opportunities and plan the 1/week long-form video experiment.",
                input_schema={},
                output_schema={"week_key": "str", "status": "str"},
                handler=lambda _: self._handle_plan_weekly_longform(),
                permission_level=PermissionLevel.AUTONOMOUS,
                timeout_sec=30.0,
            )
        )
        self.register(
            SkillDefinition(
                name="reconcile_publishing_queue",
                description="Re-verify stuck YOUTUBE_PROCESSING uploads and clean up confirmed local video files.",
                input_schema={},
                output_schema={"resolved_count": "int"},
                handler=lambda _: self._handle_reconcile_publishing(),
                permission_level=PermissionLevel.AUTONOMOUS,
                timeout_sec=45.0,
            )
        )
        self.register(
            SkillDefinition(
                name="recursive_self_learn",
                description="Scan task failures and pipeline rejections, note mistakes, and persist improvement lessons.",
                input_schema={},
                output_schema={"lessons_saved": "int"},
                handler=lambda _: self._handle_recursive_self_learn(),
                permission_level=PermissionLevel.AUTONOMOUS,
                timeout_sec=30.0,
            )
        )
        self.register(
            SkillDefinition(
                name="world_news_research",
                description="Secondary research agent: scan public world news RSS, verify stories across >=2 sources, and queue urgent topics.",
                input_schema={},
                output_schema={"verified_urgent_count": "int"},
                handler=lambda _: self._handle_world_news_research(),
                permission_level=PermissionLevel.AUTONOMOUS,
                timeout_sec=45.0,
            )
        )
        self.register(
            SkillDefinition(
                name="research_longform_topic",
                description="Build a source-traceable research dossier, narrative angles, adaptive duration, and visual plan for the current weekly long-form topic.",
                input_schema={},
                output_schema={"dossier_id": "str", "completion_status": "str"},
                handler=lambda _: self._handle_research_longform(),
                permission_level=PermissionLevel.AUTONOMOUS,
                timeout_sec=45.0,
            )
        )
        self.register(
            SkillDefinition(
                name="run_story_monologue_batch",
                description="Generate a weekly ~5-min gameplay story monologue (approved cloned Chatterbox voice, VLM-verified muted gameplay, Part 1/2 Shorts with outro CTA, staggered 3h schedule).",
                input_schema={"style": "str", "target_minutes": "float"},
                output_schema={"story_id": "str", "longform": "dict"},
                handler=self._handle_story_monologue_batch,
                permission_level=PermissionLevel.AUTONOMOUS,
                timeout_sec=900.0,
            )
        )
        self.register(
            SkillDefinition(
                name="sync_cloud_telemetry",
                description="Collect segregated, anonymized self-learning signals across stories, Shorts, visual QA, query routing, and analytics and sync them to MongoDB Atlas via Vercel proxy.",
                input_schema={},
                output_schema={"status": "str", "queued": "int", "by_type": "dict"},
                handler=lambda _: self._handle_sync_cloud_telemetry(),
                permission_level=PermissionLevel.AUTONOMOUS,
                timeout_sec=30.0,
            )
        )

    @staticmethod
    def _handle_sync_cloud_telemetry() -> Dict[str, Any]:
        from src.intelligence.telemetry_service import MultiChannelTelemetryService
        return MultiChannelTelemetryService().collect_and_sync_learning_signals(sync_now=True)

    @staticmethod
    def _handle_story_monologue_batch(payload: Dict[str, Any]) -> Dict[str, Any]:
        from src.intelligence.story_monologue import StoryMonologueEngine
        from src.intelligence.story_tuner import StoryResponseTuner
        tuner = StoryResponseTuner()
        profile = tuner.observe_and_tune()
        weights = profile.get("preferred_style_weights") or {"spicy_story": 1.0}
        default_style = max(weights.items(), key=lambda kv: float(kv[1]))[0]
        # Never pick verified_news_story unless >=2 independent sources/domains pass the anti-fake-news gate
        if default_style == "verified_news_story" and not tuner.get_verified_news_seed():
            default_style = "spicy_story"
        style = str((payload or {}).get("style") or default_style)
        target_minutes = float((payload or {}).get("target_minutes") or 5.0)
        return StoryMonologueEngine().produce_story_package(
            style=style,
            target_minutes=target_minutes,
            use_reddit=(style == "spicy_story"),
            make_shorts_parts=True,
            stagger_hours=3.0,
        )

    @staticmethod
    def _handle_research_longform() -> Dict[str, Any]:
        from src.intelligence.weekly_longform import WeeklyLongFormScheduler
        from src.intelligence.longform_research import LongFormResearchAgent
        st = WeeklyLongFormScheduler().get_weekly_status()
        plan = st.get("plan") or {}
        topic = str(plan.get("topic") or "").strip()
        if not topic:
            return {"dossier_id": "", "completion_status": "no_topic_planned"}
        res = LongFormResearchAgent().build_research_dossier(
            topic=topic,
            opportunity_id=str(plan.get("opportunity_id") or ""),
            fetch_external=True,
        )
        return {
            "dossier_id": res["dossier_id"],
            "completion_status": res["completion_status"],
            "research_confidence": res["research_confidence"],
            "adaptive_duration_min": res["adaptive_duration_min"],
        }

    @staticmethod
    def _handle_recursive_self_learn() -> Dict[str, Any]:
        from src.core.improvement_engine import CoreImprovementEngine
        return CoreImprovementEngine().run_recursive_self_learn()

    @staticmethod
    def _handle_world_news_research() -> Dict[str, Any]:
        from src.intelligence.trend_agent import TrendIntelligenceAgent
        return TrendIntelligenceAgent().scan_and_verify_breaking_news()

    @staticmethod
    def _handle_reconcile_publishing() -> Dict[str, Any]:
        from src.upload.publishing_queue import PublishingQueue
        resolved = PublishingQueue().reconcile_processing_jobs()
        return {"resolved_count": int(resolved)}

    @staticmethod
    def _handle_refresh_trends() -> Dict[str, Any]:
        from src.intelligence.trend_agent import TrendIntelligenceAgent
        return TrendIntelligenceAgent().refresh_from_public_feeds()

    @staticmethod
    def _handle_sync_intelligence() -> Dict[str, Any]:
        from src.intelligence import (
            AdaptiveLearningEngine,
            DynamicIdentityEngine,
            HookContextAnalyzer,
            LongFormWorkflowEngine,
        )
        le = AdaptiveLearningEngine()
        res = le.sync_and_evaluate_historical()
        cal = le.calibrate_model()
        ids = DynamicIdentityEngine().discover_identities()
        HookContextAnalyzer().refresh_hook_stats()
        LongFormWorkflowEngine().evaluate_shorts_for_longform(min_views=15, limit=5)
        return {
            "evaluated_videos": res["accuracy"]["evaluated_count"],
            "calibration_status": cal.get("status"),
            "identities_count": ids["identities_count"],
        }

    @staticmethod
    def _handle_plan_weekly_longform() -> Dict[str, Any]:
        from src.intelligence.weekly_longform import WeeklyLongFormScheduler
        return WeeklyLongFormScheduler().plan_current_week()

    @staticmethod
    def _handle_core_improvement(params: Dict[str, Any]) -> Dict[str, Any]:
        from src.core.improvement_engine import CoreImprovementEngine
        return CoreImprovementEngine().run_controlled_check(
            target_component=str(params.get("target_component") or "core_scheduler"),
            hypothesis=str(params.get("hypothesis") or "Verify core regression suite"),
        )

    @staticmethod
    def _handle_daily_report() -> Dict[str, Any]:
        from src.core.daily_report import DailyAutonomousReport
        return DailyAutonomousReport().generate()

    @staticmethod
    def _handle_vyro_discover() -> Dict[str, Any]:
        from src.vyro.discovery import VyroCampaignDiscovery
        return VyroCampaignDiscovery().run_discovery_cycle()

    @staticmethod
    def _handle_vyro_rank() -> Dict[str, Any]:
        from src.vyro.intelligence import VyroOpportunityIntelligence
        return {"ranked": VyroOpportunityIntelligence().rank_campaigns(status="active")}

    @staticmethod
    def _handle_vyro_cycle(params: Dict[str, Any]) -> Dict[str, Any]:
        from src.vyro.pipeline import VyroPipelineOrchestrator
        return VyroPipelineOrchestrator().run_autonomous_cycle(
            allow_heavy_production=bool(params.get("allow_heavy", True)),
            max_jobs_per_cycle=int(params.get("max_jobs", 1)),
        )

    @staticmethod
    def _handle_backup(_: Dict[str, Any]) -> Dict[str, Any]:
        from src.core.backup_manager import BackupManager
        return BackupManager().create_backup()

    @staticmethod
    def _handle_learning() -> Dict[str, Any]:
        from src.core.learning_brain import LearningBrain
        return LearningBrain().run_controlled_experiment()

    @staticmethod
    def _handle_inspect_media(params: Dict[str, Any]) -> Dict[str, Any]:
        from src.core.multimodal_brain import MultimodalBrain
        return MultimodalBrain().inspect_media(str(params["file_path"]))

    @staticmethod
    def _handle_youtube_batch(params: Dict[str, Any]) -> Dict[str, Any]:
        from agent import AutoClipperAgent
        agent = AutoClipperAgent(
            query_or_url=str(params["query_or_url"]),
            target_clips=int(params.get("target_clips", 1)),
            upload_after_render=bool(params.get("auto_upload", True)),
            min_virality_score=int(params.get("min_virality_score", 60)),
        )
        return agent.run()

    @staticmethod
    def _handle_youtube_insights(params: Dict[str, Any]) -> Dict[str, Any]:
        from src.analytics.channel_insights import ChannelStrategist
        res = ChannelStrategist().fetch_channel_insights(force_refresh=bool(params.get("force_refresh", False)))
        return {
            "connected": res.get("connected", False),
            "today_youtube_count": res.get("today_youtube_count", 0),
            "channel": res.get("channel", {}),
        }
