"""SideHustle Core — Hardware & Resource Manager (Phase 1)

Monitors real Windows RAM (ctypes), NVIDIA RTX 3050 VRAM/utilization/temp (nvidia-smi),
user idle time (GetLastInputInfo), and AC/battery power status.
Enforces Eco / Balanced / Performance operating modes with fail-closed safety guards.
"""

import json
import ctypes
import shutil
import socket
import subprocess
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Dict, Any, Tuple, Optional

from src.utils.config import LOGS_DIR
from src.utils.logger import logger

CORE_STATE_FILE = LOGS_DIR / "core_state.json"

MIN_AVAILABLE_RAM_GB = 6.0
MIN_FREE_VRAM_MB = 1536.0
MAX_CORE_VRAM_USED_MB = 4500.0


class OperatingMode(str, Enum):
    ECO = "eco"
    BALANCED = "balanced"
    PERFORMANCE = "performance"


class ScheduleProfile(str, Enum):
    COLLEGE_SCHEDULE = "college_schedule"
    EXTENDED_24_7 = "extended_24_7"


_HEAVY_WORKLOAD_LOCK = threading.Lock()
_HEAVY_LOCK_OWNER: Optional[str] = None


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_ulong),
        ("dwTime", ctypes.c_ulong),
    ]


class _SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_ubyte),
        ("BatteryFlag", ctypes.c_ubyte),
        ("BatteryLifePercent", ctypes.c_ubyte),
        ("SystemStatusFlag", ctypes.c_ubyte),
        ("BatteryLifeTime", ctypes.c_ulong),
        ("BatteryFullLifeTime", ctypes.c_ulong),
    ]


class ResourceManager:
    """Fail-closed hardware monitor and operating mode controller for SideHustle Core."""

    _tier_paused: Dict[str, bool] = {}

    def __init__(self, state_file: Optional[Path] = None):
        self.state_file = Path(state_file or CORE_STATE_FILE)
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        if not self.state_file.exists():
            self._save_state({
                "mode": OperatingMode.ECO.value,
                "emergency_stop": False,
                "schedule_profile": ScheduleProfile.COLLEGE_SCHEDULE.value,
                "overnight_start_hour": 23,
                "overnight_end_hour": 7,
            })

    def _load_state(self) -> Dict[str, Any]:
        try:
            with open(self.state_file, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {"mode": OperatingMode.ECO.value, "emergency_stop": False}

    def _save_state(self, state: Dict[str, Any]):
        with open(self.state_file, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)

    def get_mode(self) -> OperatingMode:
        raw = self._load_state().get("mode", OperatingMode.ECO.value)
        try:
            return OperatingMode(raw)
        except ValueError:
            return OperatingMode.ECO

    def set_mode(self, mode: str) -> OperatingMode:
        target = OperatingMode(mode.lower())
        st = self._load_state()
        st["mode"] = target.value
        self._save_state(st)
        logger.info(f"[SideHustleCore] Operating mode switched to: {target.value}")
        return target

    def is_emergency_stopped(self) -> bool:
        return bool(self._load_state().get("emergency_stop", False))

    def set_emergency_stop(self, stopped: bool) -> bool:
        st = self._load_state()
        st["emergency_stop"] = bool(stopped)
        if stopped:
            st["mode"] = OperatingMode.ECO.value
        self._save_state(st)
        return bool(stopped)

    def get_schedule_profile(self) -> ScheduleProfile:
        raw = self._load_state().get("schedule_profile", ScheduleProfile.COLLEGE_SCHEDULE.value)
        try:
            return ScheduleProfile(raw)
        except ValueError:
            return ScheduleProfile.COLLEGE_SCHEDULE

    def set_schedule_profile(
        self,
        profile: str,
        overnight_start_hour: Optional[int] = None,
        overnight_end_hour: Optional[int] = None,
    ) -> Dict[str, Any]:
        target = ScheduleProfile(profile.lower())
        st = self._load_state()
        st["schedule_profile"] = target.value
        if overnight_start_hour is not None:
            st["overnight_start_hour"] = max(0, min(23, int(overnight_start_hour)))
        if overnight_end_hour is not None:
            st["overnight_end_hour"] = max(0, min(23, int(overnight_end_hour)))
        self._save_state(st)
        logger.info(f"[SideHustleCore] Schedule profile switched to: {target.value}")
        return {
            "schedule_profile": target.value,
            "overnight_start_hour": int(st.get("overnight_start_hour", 23)),
            "overnight_end_hour": int(st.get("overnight_end_hour", 7)),
        }

    def is_overnight_window(self, now: Optional[datetime] = None) -> bool:
        st = self._load_state()
        start_h = int(st.get("overnight_start_hour", 23))
        end_h = int(st.get("overnight_end_hour", 7))
        cur_h = (now or datetime.now()).hour
        if start_h <= end_h:
            return start_h <= cur_h < end_h
        return cur_h >= start_h or cur_h < end_h

    @staticmethod
    def acquire_heavy_lock(owner: str = "worker") -> bool:
        global _HEAVY_LOCK_OWNER
        if _HEAVY_WORKLOAD_LOCK.acquire(blocking=False):
            _HEAVY_LOCK_OWNER = owner
            return True
        return False

    @staticmethod
    def release_heavy_lock(owner: Optional[str] = None):
        global _HEAVY_LOCK_OWNER
        if _HEAVY_WORKLOAD_LOCK.locked():
            _HEAVY_LOCK_OWNER = None
            _HEAVY_WORKLOAD_LOCK.release()

    @staticmethod
    def get_heavy_lock_owner() -> Optional[str]:
        return _HEAVY_LOCK_OWNER

    @contextmanager
    def heavy_workload_guard(self, owner: str = "worker"):
        if not self.acquire_heavy_lock(owner=owner):
            raise RuntimeError(f"Another heavy workload is already active ({_HEAVY_LOCK_OWNER}).")
        try:
            yield
        finally:
            self.release_heavy_lock(owner=owner)

    @staticmethod
    def get_ram_status() -> Optional[Dict[str, float]]:
        try:
            mem = _MEMORYSTATUSEX()
            mem.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):
                return None
            total_gb = round(mem.ullTotalPhys / (1024 ** 3), 2)
            avail_gb = round(mem.ullAvailPhys / (1024 ** 3), 2)
            return {
                "total_gb": total_gb,
                "available_gb": avail_gb,
                "used_pct": float(mem.dwMemoryLoad),
            }
        except Exception:
            return None

    @staticmethod
    def get_gpu_status() -> Optional[Dict[str, Any]]:
        try:
            res = subprocess.run(
                [
                    "nvidia-smi",
                    "--query-gpu=name,memory.total,memory.used,memory.free,utilization.gpu,temperature.gpu",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                timeout=4,
            )
            if res.returncode != 0 or not res.stdout.strip():
                return None
            parts = [p.strip() for p in res.stdout.strip().splitlines()[0].split(",")]
            if len(parts) < 6:
                return None
            return {
                "name": parts[0],
                "vram_total_mb": float(parts[1]),
                "vram_used_mb": float(parts[2]),
                "vram_free_mb": float(parts[3]),
                "gpu_util_pct": float(parts[4]),
                "temp_c": float(parts[5]),
            }
        except Exception:
            return None

    @staticmethod
    def get_user_idle_seconds() -> Optional[float]:
        try:
            lii = _LASTINPUTINFO()
            lii.cbSize = ctypes.sizeof(_LASTINPUTINFO)
            if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
                return None
            tick = ctypes.windll.kernel32.GetTickCount()
            elapsed_ms = (tick - lii.dwTime) & 0xFFFFFFFF
            return round(elapsed_ms / 1000.0, 1)
        except Exception:
            return None

    @staticmethod
    def get_power_status() -> Dict[str, Any]:
        try:
            ps = _SYSTEM_POWER_STATUS()
            if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(ps)):
                return {"on_ac": None, "battery_pct": None}
            return {
                "on_ac": ps.ACLineStatus == 1,
                "battery_pct": None if ps.BatteryLifePercent == 255 else int(ps.BatteryLifePercent),
            }
        except Exception:
            return {"on_ac": None, "battery_pct": None}

    @staticmethod
    def get_cpu_pct() -> Optional[float]:
        """Measures short-window Windows CPU utilization via GetSystemTimes."""
        try:
            class _FILETIME(ctypes.Structure):
                _fields_ = [("dwLowDateTime", ctypes.c_ulong), ("dwHighDateTime", ctypes.c_ulong)]

            def _read_times():
                idle, kernel, user = _FILETIME(), _FILETIME(), _FILETIME()
                if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
                    return None
                to_int = lambda ft: (ft.dwHighDateTime << 32) | ft.dwLowDateTime
                return to_int(idle), to_int(kernel), to_int(user)

            t1 = _read_times()
            if not t1:
                return None
            time.sleep(0.08)
            t2 = _read_times()
            if not t2:
                return None
            idle_d = t2[0] - t1[0]
            tot_d = (t2[1] - t1[1]) + (t2[2] - t1[2])
            if tot_d <= 0:
                return 0.0
            return round(max(0.0, min(100.0, (1.0 - (idle_d / tot_d)) * 100.0)), 1)
        except Exception:
            return None

    @staticmethod
    def get_disk_free_gb(path: Optional[Path] = None) -> float:
        try:
            return round(shutil.disk_usage(str(path or LOGS_DIR)).free / (1024 ** 3), 2)
        except Exception:
            return 0.0

    @staticmethod
    def is_network_available(timeout_sec: float = 1.5) -> bool:
        try:
            with socket.create_connection(("1.1.1.1", 443), timeout=timeout_sec):
                return True
        except Exception:
            return False

    def get_snapshot(self) -> Dict[str, Any]:
        st = self._load_state()
        return {
            "mode": self.get_mode().value,
            "schedule_profile": self.get_schedule_profile().value,
            "is_overnight": self.is_overnight_window(),
            "overnight_window": {
                "start_hour": int(st.get("overnight_start_hour", 23)),
                "end_hour": int(st.get("overnight_end_hour", 7)),
            },
            "heavy_lock_owner": _HEAVY_LOCK_OWNER,
            "emergency_stop": self.is_emergency_stopped(),
            "ram": self.get_ram_status(),
            "gpu": self.get_gpu_status(),
            "cpu_pct": self.get_cpu_pct(),
            "disk_free_gb": self.get_disk_free_gb(),
            "network_ok": self.is_network_available(),
            "idle_seconds": self.get_user_idle_seconds(),
            "power": self.get_power_status(),
        }

    def can_run_task_priority(self, priority: str = "medium", snapshot: Optional[Dict[str, Any]] = None) -> Tuple[bool, str]:
        """
        Resource-aware priority gate ('light', 'medium', 'heavy') with hysteresis.
        Allows background work while user watches videos/TV series whenever spare capacity is healthy.
        """
        if self.is_emergency_stopped():
            return False, "Emergency stop is active."

        tier = (priority or "medium").lower()
        snap = snapshot or self.get_snapshot()
        ram = snap.get("ram")
        gpu = snap.get("gpu")
        cpu = snap.get("cpu_pct")
        disk_gb = float(snap.get("disk_free_gb") or 0.0)
        was_paused = bool(self._tier_paused.get(tier, False))

        if not ram:
            self._tier_paused[tier] = True
            return False, "RAM status unreadable (fail-closed)."

        avail_ram = float(ram["available_gb"])
        cpu_val = float(cpu) if cpu is not None else 0.0

        # Hysteresis margins: once paused, require cleaner headroom before resuming
        ram_hyst = 0.6 if was_paused else 0.0
        cpu_hyst = 8.0 if was_paused else 0.0

        if tier == "light":
            min_ram, max_cpu = 3.0 + ram_hyst, 90.0 - cpu_hyst
            if avail_ram < min_ram:
                self._tier_paused[tier] = True
                return False, f"Light task paused: RAM {avail_ram:.2f}GB < {min_ram:.2f}GB."
            if cpu is not None and cpu_val > max_cpu:
                self._tier_paused[tier] = True
                return False, f"Light task paused: CPU {cpu_val:.1f}% > {max_cpu:.1f}%."
            self._tier_paused[tier] = False
            return True, "Resources healthy for light task."

        if disk_gb < 1.5:
            self._tier_paused[tier] = True
            return False, f"Insufficient disk space ({disk_gb:.2f}GB < 1.5GB)."

        if not gpu:
            self._tier_paused[tier] = True
            return False, "GPU status unreadable (fail-closed)."

        vram_free = float(gpu["vram_free_mb"])
        temp_c = float(gpu.get("temp_c") or 0.0)
        if temp_c >= 86.0:
            self._tier_paused[tier] = True
            return False, f"Thermal protection: GPU temp {temp_c:.0f}C >= 86C."

        if tier == "medium":
            min_ram, max_cpu, min_vram = 4.5 + ram_hyst, 85.0 - cpu_hyst, 1400.0
            if avail_ram < min_ram or (cpu is not None and cpu_val > max_cpu) or vram_free < min_vram:
                self._tier_paused[tier] = True
                return False, f"Medium task paused (RAM={avail_ram:.2f}GB, CPU={cpu_val:.1f}%, VRAM_free={vram_free:.0f}MB)."
            self._tier_paused[tier] = False
            return True, "Resources healthy for medium task."

        # Heavy task (local LLM / TTS / rendering)
        min_ram, max_cpu, min_vram = MIN_AVAILABLE_RAM_GB + ram_hyst, 80.0 - cpu_hyst, 2400.0 + (300.0 if was_paused else 0.0)
        power = snap.get("power") or {}
        if power.get("on_ac") is False and (power.get("battery_pct") or 100) < 25:
            self._tier_paused[tier] = True
            return False, "Battery below 25% on DC power: heavy task paused."
        if avail_ram < min_ram or (cpu is not None and cpu_val > max_cpu) or vram_free < min_vram:
            self._tier_paused[tier] = True
            return False, f"Heavy task paused (RAM={avail_ram:.2f}GB, CPU={cpu_val:.1f}%, VRAM_free={vram_free:.0f}MB)."

        self._tier_paused[tier] = False
        return True, "Resources healthy for heavy task (background-compatible)."

    def can_run_local_llm(self, allow_eco_on_demand: bool = False) -> Tuple[bool, str]:
        """Fail-closed check before loading or calling a local Ollama model."""
        if self.is_emergency_stopped():
            return False, "Emergency stop is active."

        mode = self.get_mode()
        if mode == OperatingMode.ECO and not allow_eco_on_demand:
            return False, "Eco mode active: background local model loading disabled."

        ram = self.get_ram_status()
        if not ram:
            return False, "RAM status unreadable (fail-closed)."
        if ram["available_gb"] < MIN_AVAILABLE_RAM_GB:
            return False, f"Available RAM {ram['available_gb']}GB < {MIN_AVAILABLE_RAM_GB}GB floor."

        gpu = self.get_gpu_status()
        if not gpu:
            return False, "GPU status unreadable (fail-closed)."
        if gpu["vram_free_mb"] < MIN_FREE_VRAM_MB or gpu["vram_used_mb"] > MAX_CORE_VRAM_USED_MB:
            return False, f"Insufficient VRAM headroom (free={gpu['vram_free_mb']}MB, used={gpu['vram_used_mb']}MB)."

        # Note: Do NOT block Performance/Balanced just because user is watching a video if CPU/RAM/VRAM are healthy.
        return True, "Resources healthy for local inference."

    def can_run_heavy_task(self) -> Tuple[bool, str]:
        """Fail-closed check before heavy batch processing."""
        ok, reason = self.can_run_local_llm()
        if not ok:
            return False, reason
        power = self.get_power_status()
        if power.get("on_ac") is False and (power.get("battery_pct") or 100) < 25:
            return False, "Battery below 25% on DC power: heavy task paused."
        return True, "Resources healthy for heavy task."
