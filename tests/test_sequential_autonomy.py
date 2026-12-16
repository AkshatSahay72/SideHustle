"""Tests for Sequential Autonomy, Multi-Workspace Fairness, Resource Guards, Overnight & Self-Dev."""

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from src.core.daily_report import DailyAutonomousReport, OvernightRunner
from src.core.improvement_engine import CoreImprovementEngine
from src.core.resource_manager import ResourceManager, ScheduleProfile
from src.core.scheduler import TaskScheduler
from src.core.skill_brain import SkillBrain, SkillDefinition
from src.core.workspace_manager import WorkspaceManager


class TestSequentialAutonomy(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.tmp_path = Path(self.tmp.name)
        self.rm = ResourceManager(state_file=self.tmp_path / "core_state.json")
        self.ts = TaskScheduler(db_path=self.tmp_path / "core_tasks.db")
        self.wm = WorkspaceManager(db_path=self.tmp_path / "core_workspaces.db")
        self.sb = SkillBrain(resource_manager=self.rm)

    def tearDown(self):
        self.rm.release_heavy_lock()
        self.tmp.cleanup()

    def test_multi_workspace_and_extensibility(self):
        ws_ids = {w["workspace_id"] for w in self.wm.list_workspaces()}
        self.assertTrue({"youtube_sidehustle", "vyro_campaigns", "core_development", "learning_datascience"}.issubset(ws_ids))

        # Phase 8: Adding a 5th workspace via configuration without restructuring
        added = self.wm.register_workspace(
            workspace_id="future_newsletter",
            display_name="Future Newsletter",
            description="Extensible workspace test",
            allowed_skills=["check_resources", "memory_search"],
            config={"db": "logs/newsletter.db"},
        )
        self.assertEqual(added["workspace_id"], "future_newsletter")
        self.assertIsNotNone(self.wm.get_workspace("future_newsletter"))

    def test_sequential_heavy_lock_and_workspace_fairness(self):
        self.sb.register(
            SkillDefinition(
                name="mock_light",
                description="Light task",
                input_schema={},
                output_schema={"ok": "bool"},
                handler=lambda p: {"ok": True, "ws": p.get("ws")},
                requires_heavy_resources=False,
            )
        )
        self.sb.register(
            SkillDefinition(
                name="mock_heavy",
                description="Heavy task",
                input_schema={},
                output_schema={"ok": "bool"},
                handler=lambda p: {"ok": True},
                requires_heavy_resources=True,
            )
        )

        # Enqueue a blocked Vyro task (unmet dependency) + Core Dev + YouTube light tasks
        dep = self.ts.enqueue("vyro_campaigns", "mock_heavy", {"ws": "vyro"}, priority=9, resource_tier="heavy")
        self.ts.enqueue("vyro_campaigns", "mock_light", {"ws": "vyro"}, priority=9, depends_on_task_id=dep["id"], resource_tier="light")
        self.ts.enqueue("core_development", "mock_light", {"ws": "core"}, priority=6, resource_tier="light")
        self.ts.enqueue("youtube_sidehustle", "mock_light", {"ws": "yt"}, priority=6, resource_tier="light")

        # When heavy is disallowed (e.g. daytime or VRAM busy), light tasks from Core Dev & YouTube still run
        res1 = self.ts.run_next_due_task(self.sb, allow_heavy=False)
        self.assertEqual(res1["status"], "completed")
        res2 = self.ts.run_next_due_task(self.sb, allow_heavy=False)
        self.assertEqual(res2["status"], "completed")
        self.assertNotEqual(res1["workspace_id"], res2["workspace_id"])

        # Heavy lock prevents concurrent heavy execution
        self.assertTrue(self.rm.acquire_heavy_lock(owner="test_owner"))
        res_locked = self.ts.run_next_due_task(self.sb, allow_heavy=True)
        self.assertEqual(res_locked["status"], "deferred_resources")
        self.rm.release_heavy_lock(owner="test_owner")

    def test_resource_guards_watching_series_ram_vram_thermal(self):
        # Watching a series (idle=2.0s) with healthy resources still allows light & heavy background work
        healthy_snap = {
            "ram": {"total_gb": 24.0, "available_gb": 12.0, "used_pct": 50.0},
            "gpu": {"vram_total_mb": 6144.0, "vram_used_mb": 1200.0, "vram_free_mb": 4944.0, "temp_c": 62.0},
            "cpu_pct": 25.0,
            "disk_free_gb": 40.0,
            "idle_seconds": 2.0,
            "power": {"on_ac": True, "battery_pct": 100},
        }
        self.assertTrue(self.rm.can_run_task_priority("light", snapshot=healthy_snap)[0])
        self.assertTrue(self.rm.can_run_task_priority("heavy", snapshot=healthy_snap)[0])

        # GPU VRAM pressure delays heavy jobs while light remains allowed
        vram_low = dict(healthy_snap, gpu={"vram_total_mb": 6144.0, "vram_used_mb": 5200.0, "vram_free_mb": 944.0, "temp_c": 65.0})
        self.assertTrue(self.rm.can_run_task_priority("light", snapshot=vram_low)[0])
        self.assertFalse(self.rm.can_run_task_priority("heavy", snapshot=vram_low)[0])

        # RAM pressure triggers reduction
        ram_low = dict(healthy_snap, ram={"total_gb": 24.0, "available_gb": 2.2, "used_pct": 90.0})
        self.assertFalse(self.rm.can_run_task_priority("light", snapshot=ram_low)[0])
        self.assertFalse(self.rm.can_run_task_priority("heavy", snapshot=ram_low)[0])

        # Thermal warning pauses heavy/medium work
        hot_snap = dict(healthy_snap, gpu={"vram_total_mb": 6144.0, "vram_used_mb": 1000.0, "vram_free_mb": 5144.0, "temp_c": 88.0})
        self.assertFalse(self.rm.can_run_task_priority("heavy", snapshot=hot_snap)[0])

    def test_schedule_profiles_overnight_restart_recovery_and_daily_report(self):
        prof = self.rm.set_schedule_profile("extended_24_7", overnight_start_hour=22, overnight_end_hour=6)
        self.assertEqual(prof["schedule_profile"], ScheduleProfile.EXTENDED_24_7.value)
        self.assertTrue(self.rm.is_overnight_window(now=datetime(2026, 12, 16, 23, 30)))
        self.assertFalse(self.rm.is_overnight_window(now=datetime(2026, 12, 16, 14, 0)))

        # Restart recovery resets interrupted RUNNING task
        t = self.ts.enqueue("core_development", "check_resources", {}, resource_tier="light")
        with self.ts._connect() as conn:
            conn.execute("UPDATE core_tasks SET status='RUNNING' WHERE id=?", (t["id"],))
        self.assertEqual(self.ts.recover_interrupted_tasks(), 1)

        # Overnight runner executes sequentially and generates 10-section morning report
        runner = OvernightRunner(resource_manager=self.rm, scheduler=self.ts, skill_brain=self.sb)
        out = runner.run_overnight_pass(max_tasks=2, force_overnight=True)
        self.assertEqual(out["status"], "completed")
        report = out["morning_report"]
        for key in (
            "1_youtube_progress",
            "2_vyro_progress",
            "3_core_agent_development",
            "4_learning_and_data_analysis",
            "5_tasks_completed",
            "6_tasks_queued",
            "7_failed_or_blocked",
            "8_resource_and_thermal",
            "9_discoveries",
            "10_next_priorities",
        ):
            self.assertIn(key, report)

    def test_controlled_self_development_rollback(self):
        eng = CoreImprovementEngine(db_path=self.tmp_path / "dev.db", scheduler=self.ts)
        res = eng.run_controlled_check(simulate_failure=True)
        self.assertFalse(res["test_passed"])
        self.assertEqual(res["status"], "rejected_rollback")
        self.assertFalse(res["production_modified"])

    def test_dashboard_core_endpoints(self):
        from src.dashboard.app import app

        client = TestClient(app)
        self.assertEqual(client.get("/api/core/profile").status_code, 200)
        self.assertEqual(client.get("/api/core/report").status_code, 200)


if __name__ == "__main__":
    unittest.main()
