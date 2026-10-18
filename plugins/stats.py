from __future__ import annotations

import asyncio
import enum
import logging
import os
import platform
import shutil
import socket
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from pyrogram import Client, filters
from pyrogram.enums import ButtonStyle, ChatAction, ParseMode
from pyrogram.errors import (
    FloodWait,
    MessageIdInvalid,
    MessageNotModified,
    RPCError,
)
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from config import Config

try:
    from database.database import SHADOWEDTOMB as db
except ImportError:
    try:
        from helper.database import SHADOWEDTOMB as db
    except ImportError:
        db = None

try:
    from plugins.admin import admin_svc, _on_cooldown, _admin_or_sudo_filter
except ImportError:
    from plugins.adminframework.admin import admin_svc, _on_cooldown, _admin_or_sudo_filter

logger = logging.getLogger(__name__)

try:
    import psutil  # type: ignore
except Exception:
    psutil = None

# =============================================================================
# Constants & Thresholds
# =============================================================================

STATS_PIC = "https://iili.io/nwKbUg9.jpg"
PROCESS_STARTED_MONO = time.monotonic()
PROCESS_STARTED_WALL = getattr(Config, "BOT_UPTIME", time.time())

REFRESH_COOLDOWN = 1.5
TELEGRAM_PROBE_INTERVAL = 15.0
DB_PROBE_INTERVAL = 30.0
STATS_SAMPLE_INTERVAL = 1.0


# =============================================================================
# Enums & Dataclasses (Layer 3: StatsSnapshot)
# =============================================================================

class HealthState(str, enum.Enum):
    HEALTHY = "healthy"
    WARNING = "warning"
    CRITICAL = "critical"
    UNKNOWN = "unknown"


def evaluate_health(
    host_cpu_percent: float,
    host_memory_percent: float,
    disk_percent: Optional[float],
    cgroup_memory_percent: Optional[float],
    db_status: str,
    telegram_status: str,
    event_loop_lag_ms: float,
) -> HealthState:
    """Evaluates composite system health based on resource thresholds and service probes."""
    # 1. Critical conditions
    if db_status.startswith("DEGRADED") or db_status == "TIMEOUT":
        return HealthState.CRITICAL
    if host_cpu_percent >= 95.0 or host_memory_percent >= 95.0:
        return HealthState.CRITICAL
    if cgroup_memory_percent is not None and cgroup_memory_percent >= 95.0:
        return HealthState.CRITICAL
    if disk_percent is not None and disk_percent >= 95.0:
        return HealthState.CRITICAL

    # 2. Warning conditions
    if host_cpu_percent >= 85.0 or host_memory_percent >= 85.0:
        return HealthState.WARNING
    if cgroup_memory_percent is not None and cgroup_memory_percent >= 85.0:
        return HealthState.WARNING
    if disk_percent is not None and disk_percent >= 85.0:
        return HealthState.WARNING
    if telegram_status.startswith("DEGRADED") or telegram_status in ("TIMEOUT", "FLOODWAIT"):
        return HealthState.WARNING
    if event_loop_lag_ms >= 500.0:
        return HealthState.WARNING

    # 3. Unknown conditions (e.g. probes pending)
    if db_status == "UNKNOWN":
        return HealthState.UNKNOWN

    return HealthState.HEALTHY


@dataclass(frozen=True, slots=True)
class StatsCapabilities:
    psutil: bool
    cgroup_v1: bool
    cgroup_v2: bool
    proc: bool
    pressure: bool
    process_fds: bool


@dataclass(slots=True)
class NetworkState:
    mono_time: float = 0.0
    bytes_sent: int = 0
    bytes_recv: int = 0
    tx_rate: float = 0.0
    rx_rate: float = 0.0


@dataclass(slots=True)
class CgroupCpuState:
    mono_time: float = 0.0
    usage_usec: int = 0
    usage_percent: Optional[float] = None


@dataclass(frozen=True, slots=True)
class SystemStatsSnapshot:
    timestamp: float
    users_total: Optional[int]

    # Host
    host_cpu_percent: float
    host_load_1m: float | None
    host_load_5m: float | None
    host_load_15m: float | None
    host_memory_total: int
    host_memory_used: int
    host_memory_available: int
    host_memory_percent: float

    # Container/cgroup
    cgroup_memory_current: int | None
    cgroup_memory_limit: int | None
    cgroup_memory_percent: float | None
    cgroup_cpu_limit: float | None
    cgroup_cpu_usage_percent: float | None

    # Process
    process_cpu_percent: float
    process_memory_rss: int
    process_memory_vms: int
    process_threads: int
    process_fds: int | None

    # Disk
    disk_total: int | None
    disk_used: int | None
    disk_free: int | None
    disk_percent: float | None

    # Network
    network_rx_bytes: int
    network_tx_bytes: int
    network_rx_rate: float
    network_tx_rate: float

    # Runtime
    process_uptime: float
    system_uptime: float | None

    # Telegram
    telegram_rtt_ms: float | None
    telegram_status: str

    # Environment
    os_name: str
    kernel: str
    python: str
    architecture: str

    # Extended Diagnostics & Capabilities
    event_loop_lag_ms: float = 0.0
    db_latency_ms: float | None = None
    db_status: str = "UNKNOWN"
    disk_inodes_percent: float | None = None
    environment_name: str = "VPS / Bare Metal"
    environment_detail: str = ""
    health: HealthState = HealthState.UNKNOWN


# =============================================================================
# Formatting Helpers
# =============================================================================

def humanbytes(size: Any) -> str:
    try:
        value = float(size or 0)
    except (TypeError, ValueError):
        value = 0.0
    if value <= 0:
        return "0 B"
    units = ["B", "KB", "MB", "GB", "TB", "PB"]
    idx = 0
    while value >= 1024 and idx < len(units) - 1:
        value /= 1024.0
        idx += 1
    return f"{value:.2f} {units[idx]}" if idx else f"{int(value)} {units[idx]}"


def format_rate(bytes_per_sec: Any) -> str:
    try:
        val = float(bytes_per_sec or 0.0)
    except (TypeError, ValueError):
        val = 0.0
    if val <= 0:
        return "0 B/s"
    units = ["B/s", "KB/s", "MB/s", "GB/s"]
    idx = 0
    while val >= 1024.0 and idx < len(units) - 1:
        val /= 1024.0
        idx += 1
    return f"{val:.2f} {units[idx]}" if idx else f"{int(val)} {units[idx]}"


def format_duration(seconds: Any) -> str:
    try:
        total = max(int(float(seconds or 0)), 0)
    except (TypeError, ValueError):
        total = 0
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    parts.append(f"{secs}s")
    return " ".join(parts[:4])


def clamp_percent(value: Any) -> float:
    try:
        pct = float(value)
    except (TypeError, ValueError):
        pct = 0.0
    if pct != pct:  # NaN check
        return 0.0
    return max(0.0, min(100.0, pct))


def safe_ratio(numerator: Any, denominator: Any) -> float:
    try:
        num = float(numerator or 0.0)
        den = float(denominator or 0.0)
        if den <= 0.0:
            return 0.0
        ratio = num / den
        return 0.0 if ratio != ratio else ratio
    except Exception:
        return 0.0


def safe_percent(numerator: Any, denominator: Any) -> float:
    return clamp_percent(safe_ratio(numerator, denominator) * 100.0)


def progress_bar(percent: Any, width: int = 10) -> str:
    pct = clamp_percent(percent)
    filled = int(round((pct / 100.0) * width))
    return "●" * filled + "○" * (width - filled)


# =============================================================================
# Low-level Readers & System Inspection
# =============================================================================

def _read_text(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except Exception:
        return ""


def _read_int(path: str) -> Optional[int]:
    text = _read_text(path)
    if not text or text == "max":
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _detect_environment() -> dict[str, str]:
    env = os.environ
    if env.get("DYNO") or env.get("HEROKU_APP_NAME"):
        return {"name": "Heroku", "detail": env.get("DYNO") or env.get("HEROKU_APP_NAME", "")}
    if env.get("RENDER") or env.get("RENDER_SERVICE_ID"):
        return {"name": "Render", "detail": env.get("RENDER_INSTANCE_ID") or env.get("RENDER_SERVICE_NAME", "")}
    if env.get("KOYEB_SERVICE_NAME") or env.get("KOYEB_DEPLOYMENT_ID"):
        return {"name": "Koyeb", "detail": env.get("KOYEB_SERVICE_NAME", "")}
    if env.get("RAILWAY_PROJECT_ID"):
        return {"name": "Railway", "detail": env.get("RAILWAY_SERVICE_NAME", "")}
    if env.get("FLY_APP_NAME"):
        return {"name": "Fly.io", "detail": env.get("FLY_APP_NAME", "")}
    if env.get("VERCEL"):
        return {"name": "Vercel", "detail": env.get("VERCEL_ENV", "")}
    if env.get("KUBERNETES_SERVICE_HOST"):
        return {"name": "Kubernetes", "detail": env.get("HOSTNAME", "")}
    if env.get("container") or Path("/.dockerenv").exists():
        return {"name": "Docker", "detail": env.get("HOSTNAME", "")}
    return {"name": "VPS / Bare Metal", "detail": socket.gethostname()}


def _detect_capabilities() -> StatsCapabilities:
    has_psutil = psutil is not None
    has_cgroup_v2 = Path("/sys/fs/cgroup/cgroup.controllers").exists() or Path("/sys/fs/cgroup/memory.current").exists()
    has_cgroup_v1 = Path("/sys/fs/cgroup/memory/memory.usage_in_bytes").exists()
    has_proc = Path("/proc/uptime").exists()
    has_pressure = Path("/proc/pressure/cpu").exists() or Path("/sys/fs/cgroup/cpu.pressure").exists()
    has_fds = False
    if has_psutil:
        with suppress(Exception):
            has_fds = hasattr(psutil.Process(), "num_fds")
    return StatsCapabilities(
        psutil=has_psutil,
        cgroup_v1=has_cgroup_v1,
        cgroup_v2=has_cgroup_v2,
        proc=has_proc,
        pressure=has_pressure,
        process_fds=has_fds,
    )


def _meminfo_total_bytes() -> Optional[int]:
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) * 1024
    except Exception:
        return None
    return None


def _proc_uptime_seconds() -> Optional[float]:
    try:
        raw = _read_text("/proc/uptime")
        if raw:
            return float(raw.split()[0])
    except Exception:
        return None
    return None


# =============================================================================
# Collectors (Layer 1: RuntimeSampler & Collectors)
# =============================================================================

class SystemCollector:
    """Synchronous collector that performs all system inspections in one batch."""

    def __init__(self, capabilities: StatsCapabilities):
        self.caps = capabilities
        self._process = psutil.Process(os.getpid()) if psutil else None
        self._net_state = NetworkState(mono_time=time.monotonic())
        self._cgroup_cpu_state = CgroupCpuState(mono_time=time.monotonic())
        self._env_info = _detect_environment()

        # Prime baseline measurements
        if self._process:
            with suppress(Exception):
                self._process.cpu_percent(None)
        if psutil:
            with suppress(Exception):
                psutil.cpu_percent(interval=None)
                net = psutil.net_io_counters()
                self._net_state.bytes_sent = net.bytes_sent
                self._net_state.bytes_recv = net.bytes_recv

    def _collect_cgroup(self) -> dict[str, Any]:
        mem_current: Optional[int] = None
        mem_limit: Optional[int] = None
        mem_percent: Optional[float] = None
        cpu_limit: Optional[float] = None
        cpu_usage_pct: Optional[float] = None

        # 1. Cgroup v2 Memory
        if self.caps.cgroup_v2:
            mem_current = _read_int("/sys/fs/cgroup/memory.current")
            mem_max = _read_int("/sys/fs/cgroup/memory.max")
            if mem_max and 0 < mem_max < (1 << 55):
                mem_limit = mem_max
        # 2. Cgroup v1 Memory Fallback
        if mem_current is None and self.caps.cgroup_v1:
            mem_current = _read_int("/sys/fs/cgroup/memory/memory.usage_in_bytes")
            mem_max = _read_int("/sys/fs/cgroup/memory/memory.limit_in_bytes")
            if mem_max and 0 < mem_max < (1 << 55):
                mem_limit = mem_max

        if mem_current is not None and mem_limit:
            mem_percent = safe_percent(mem_current, mem_limit)

        # Cgroup CPU Quota
        cpu_v2 = _read_text("/sys/fs/cgroup/cpu.max")
        if cpu_v2 and cpu_v2 != "max":
            parts = cpu_v2.split()
            if len(parts) == 2:
                with suppress(ValueError):
                    quota, period = float(parts[0]), float(parts[1])
                    if quota > 0 and period > 0:
                        cpu_limit = quota / period
        if cpu_limit is None:
            quota = _read_int("/sys/fs/cgroup/cpu/cpu.cfs_quota_us")
            period = _read_int("/sys/fs/cgroup/cpu/cpu.cfs_period_us")
            if quota and period and quota > 0 and period > 0:
                cpu_limit = float(quota) / float(period)

        # Cgroup CPU Usage from cpu.stat delta
        now_mono = time.monotonic()
        cpu_stat_text = _read_text("/sys/fs/cgroup/cpu.stat")
        if cpu_stat_text:
            usage_usec: Optional[int] = None
            for line in cpu_stat_text.splitlines():
                if line.startswith("usage_usec"):
                    with suppress(ValueError):
                        usage_usec = int(line.split()[1])
                    break
            if usage_usec is not None:
                dt = now_mono - self._cgroup_cpu_state.mono_time
                if dt >= 0.5 and self._cgroup_cpu_state.usage_usec > 0:
                    delta_usec = usage_usec - self._cgroup_cpu_state.usage_usec
                    if delta_usec >= 0:
                        wall_delta_usec = dt * 1_000_000.0
                        effective_cores = cpu_limit if cpu_limit else (os.cpu_count() or 1.0)
                        cpu_usage_pct = safe_ratio(delta_usec, wall_delta_usec * effective_cores) * 100.0
                        self._cgroup_cpu_state.usage_percent = cpu_usage_pct
                    self._cgroup_cpu_state.mono_time = now_mono
                    self._cgroup_cpu_state.usage_usec = usage_usec
                elif self._cgroup_cpu_state.usage_usec == 0:
                    self._cgroup_cpu_state.mono_time = now_mono
                    self._cgroup_cpu_state.usage_usec = usage_usec

        return {
            "cgroup_memory_current": mem_current,
            "cgroup_memory_limit": mem_limit,
            "cgroup_memory_percent": mem_percent,
            "cgroup_cpu_limit": cpu_limit,
            "cgroup_cpu_usage_percent": self._cgroup_cpu_state.usage_percent,
        }

    def _collect_network(self) -> dict[str, Any]:
        cur_rx = self._net_state.bytes_recv
        cur_tx = self._net_state.bytes_sent
        rx_rate = self._net_state.rx_rate
        tx_rate = self._net_state.tx_rate
        now_mono = time.monotonic()

        if psutil:
            with suppress(Exception):
                net = psutil.net_io_counters()
                cur_rx = net.bytes_recv
                cur_tx = net.bytes_sent
                dt = now_mono - self._net_state.mono_time
                if dt >= 0.5:
                    if cur_rx >= self._net_state.bytes_recv:
                        rx_rate = (cur_rx - self._net_state.bytes_recv) / dt
                    else:
                        rx_rate = 0.0  # Counter reset guard
                    if cur_tx >= self._net_state.bytes_sent:
                        tx_rate = (cur_tx - self._net_state.bytes_sent) / dt
                    else:
                        tx_rate = 0.0  # Counter reset guard
                    self._net_state.mono_time = now_mono
                    self._net_state.bytes_recv = cur_rx
                    self._net_state.bytes_sent = cur_tx
                    self._net_state.rx_rate = rx_rate
                    self._net_state.tx_rate = tx_rate

        return {
            "network_rx_bytes": cur_rx,
            "network_tx_bytes": cur_tx,
            "network_rx_rate": rx_rate,
            "network_tx_rate": tx_rate,
        }

    def _collect_disk(self) -> dict[str, Any]:
        disk_path = getattr(
            Config,
            "STATS_DISK_PATH",
            ("/" if os.name != "nt" else (os.path.splitdrive(os.getcwd())[0] + "\\")),
        )
        total: Optional[int] = None
        used: Optional[int] = None
        free: Optional[int] = None
        pct: Optional[float] = None
        try:
            usage = shutil.disk_usage(disk_path)
            total = usage.total
            used = usage.used
            free = usage.free
            pct = safe_percent(used, total)
        except Exception:
            total = used = free = None
            pct = None

        inodes_pct: Optional[float] = None
        if hasattr(os, "statvfs"):
            with suppress(Exception):
                st = os.statvfs(disk_path)
                if st.f_files > 0:
                    inodes_used = st.f_files - st.f_ffree
                    inodes_pct = safe_percent(inodes_used, st.f_files)

        return {
            "disk_total": total,
            "disk_used": used,
            "disk_free": free,
            "disk_percent": pct,
            "disk_inodes_percent": inodes_pct,
        }

    def collect(self) -> dict[str, Any]:
        """Execute one comprehensive, non-blocking sampling pass."""
        now_wall = time.time()
        now_mono = time.monotonic()

        # 1. Process metrics
        proc_cpu = 0.0
        proc_rss = 0
        proc_vms = 0
        proc_threads = 1
        proc_fds = None
        if self._process:
            with suppress(Exception):
                proc_cpu = self._process.cpu_percent(None)
                mem_info = self._process.memory_info()
                proc_rss = mem_info.rss
                proc_vms = getattr(mem_info, "vms", 0)
                proc_threads = self._process.num_threads()
                if hasattr(self._process, "num_fds"):
                    proc_fds = self._process.num_fds()

        # 2. Host metrics
        host_cpu = 0.0
        host_mem_total = 0
        host_mem_used = 0
        host_mem_avail = 0
        host_mem_percent = 0.0
        host_load_1m = host_load_5m = host_load_15m = None
        sys_uptime = None

        if hasattr(os, "getloadavg"):
            with suppress(OSError):
                load = os.getloadavg()
                host_load_1m, host_load_5m, host_load_15m = load[0], load[1], load[2]

        if psutil:
            with suppress(Exception):
                host_cpu = psutil.cpu_percent(interval=None)
                vm = psutil.virtual_memory()
                host_mem_total = vm.total
                host_mem_used = vm.used
                host_mem_avail = vm.available
                host_mem_percent = vm.percent
                sys_uptime = max(now_wall - psutil.boot_time(), 0.0)
        else:
            total_mem = _meminfo_total_bytes() or 0
            host_mem_total = total_mem
            sys_uptime = _proc_uptime_seconds()

        # 3. Subsystem metrics
        cgroup = self._collect_cgroup()
        disk = self._collect_disk()
        net = self._collect_network()

        # Process uptime from monotonic process start
        process_uptime = max(now_mono - PROCESS_STARTED_MONO, 0.0)

        return {
            "timestamp": now_wall,
            "host_cpu_percent": host_cpu,
            "host_load_1m": host_load_1m,
            "host_load_5m": host_load_5m,
            "host_load_15m": host_load_15m,
            "host_memory_total": host_mem_total,
            "host_memory_used": host_mem_used,
            "host_memory_available": host_mem_avail,
            "host_memory_percent": host_mem_percent,
            "process_cpu_percent": proc_cpu,
            "process_memory_rss": proc_rss,
            "process_memory_vms": proc_vms,
            "process_threads": proc_threads,
            "process_fds": proc_fds,
            "process_uptime": process_uptime,
            "system_uptime": sys_uptime,
            "os_name": platform.system(),
            "kernel": platform.release(),
            "python": platform.python_version(),
            "architecture": platform.machine(),
            **cgroup,
            **disk,
            **net,
        }


# =============================================================================
# Probes & Event-Loop Monitor (Layer 2)
# =============================================================================

class EventLoopMonitor:
    """Measures event loop lag continuously to detect accidental blocking."""

    def __init__(self):
        self._task: Optional[asyncio.Task] = None
        self.recent_lag_ms: float = 0.0

    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="stats_event_loop_monitor")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _run(self) -> None:
        while True:
            started = time.monotonic()
            await asyncio.sleep(1.0)
            actual = time.monotonic() - started
            self.recent_lag_ms = max(0.0, (actual - 1.0) * 1000.0)


class TelegramProbe:
    """Measures Telegram API latency and availability every 15-30s."""

    def __init__(self):
        self.latency_ms: Optional[float] = None
        self.status: str = "UNKNOWN"
        self.last_probe: float = 0.0

    async def probe(self, client: Optional[Client]) -> None:
        if not client:
            return
        t0 = time.perf_counter()
        try:
            await asyncio.wait_for(client.get_me(), timeout=10.0)
            self.latency_ms = max(1.0, (time.perf_counter() - t0) * 1000.0)
            self.status = "HEALTHY"
        except asyncio.TimeoutError:
            self.latency_ms = None
            self.status = "TIMEOUT"
        except FloodWait as fw:
            self.latency_ms = None
            self.status = f"FLOODWAIT_{fw.value}s"
        except Exception as exc:
            self.latency_ms = None
            self.status = f"DEGRADED: {type(exc).__name__}"
        finally:
            self.last_probe = time.monotonic()


class DatabaseProbe:
    """Probes DB total users and response latency without overloading SQLite/Mongo."""

    def __init__(self):
        self.users_count: Optional[int] = None
        self.latency_ms: Optional[float] = None
        self.status: str = "UNKNOWN"
        self.last_probe: float = 0.0

    async def probe(self) -> None:
        if db is None:
            self.status = "UNAVAILABLE"
            return
        t0 = time.perf_counter()
        try:
            if hasattr(db, "total_users_count"):
                count = await asyncio.wait_for(db.total_users_count(), timeout=10.0)
            elif hasattr(db, "col") and hasattr(db.col, "count_documents"):
                count = await asyncio.wait_for(db.col.count_documents({}), timeout=10.0)
            else:
                from database.database import user_data
                count = await asyncio.wait_for(user_data.count_documents({}), timeout=10.0)
            self.latency_ms = max(0.1, (time.perf_counter() - t0) * 1000.0)
            self.users_count = int(count or 0)
            self.status = "HEALTHY"
        except Exception as exc:
            self.status = f"DEGRADED: {type(exc).__name__}"
        finally:
            self.last_probe = time.monotonic()


# =============================================================================
# Background Service & Sampler (Layer 1)
# =============================================================================

class SystemStatsService:
    """Manages background sampling, probes, and provides instantaneous snapshot retrieval."""

    def __init__(self):
        self._capabilities = _detect_capabilities()
        self._collector = SystemCollector(self._capabilities)
        self._loop_monitor = EventLoopMonitor()
        self._tg_probe = TelegramProbe()
        self._db_probe = DatabaseProbe()

        self._lifecycle_lock = asyncio.Lock()
        self._snapshot_lock = asyncio.Lock()
        self._snapshot: Optional[SystemStatsSnapshot] = None
        self._task: Optional[asyncio.Task] = None
        self._probe_tasks: set[asyncio.Task] = set()
        self._client: Optional[Client] = None
        self._started = False

    async def start(self, client: Optional[Client] = None) -> None:
        if client:
            self._client = client

        async with self._lifecycle_lock:
            if self._started:
                return

            await self._loop_monitor.start()

            # Prime immediate initial sample AND initial probes concurrently
            probe_coros = [self._db_probe.probe()]
            if self._client:
                probe_coros.append(self._tg_probe.probe(self._client))

            results = await asyncio.gather(
                asyncio.to_thread(self._collector.collect),
                *probe_coros,
                return_exceptions=True,
            )
            initial_raw = results[0] if (results and isinstance(results[0], dict)) else {}
            if not initial_raw:
                initial_raw = await asyncio.to_thread(self._collector.collect)

            snapshot = self._build_snapshot(initial_raw)
            async with self._snapshot_lock:
                self._snapshot = snapshot

            self._started = True
            self._task = asyncio.create_task(self._run(), name="stats_sampler_daemon")
            logger.info("[stats] SystemStatsService background sampler started")

    async def stop(self) -> None:
        async with self._lifecycle_lock:
            if not self._started and self._task is None:
                return
            self._started = False
            await self._loop_monitor.stop()
            if self._task:
                self._task.cancel()
                with suppress(asyncio.CancelledError):
                    await self._task
                self._task = None
            for t in list(self._probe_tasks):
                t.cancel()
            if self._probe_tasks:
                await asyncio.gather(*list(self._probe_tasks), return_exceptions=True)
                self._probe_tasks.clear()
            logger.info("[stats] SystemStatsService stopped")

    def _build_snapshot(self, raw: dict[str, Any]) -> SystemStatsSnapshot:
        health = evaluate_health(
            host_cpu_percent=raw.get("host_cpu_percent", 0.0),
            host_memory_percent=raw.get("host_memory_percent", 0.0),
            disk_percent=raw.get("disk_percent"),
            cgroup_memory_percent=raw.get("cgroup_memory_percent"),
            db_status=self._db_probe.status,
            telegram_status=self._tg_probe.status,
            event_loop_lag_ms=self._loop_monitor.recent_lag_ms,
        )
        env = self._collector._env_info
        return SystemStatsSnapshot(
            timestamp=raw.get("timestamp", time.time()),
            users_total=self._db_probe.users_count,
            host_cpu_percent=raw.get("host_cpu_percent", 0.0),
            host_load_1m=raw.get("host_load_1m"),
            host_load_5m=raw.get("host_load_5m"),
            host_load_15m=raw.get("host_load_15m"),
            host_memory_total=raw.get("host_memory_total", 0),
            host_memory_used=raw.get("host_memory_used", 0),
            host_memory_available=raw.get("host_memory_available", 0),
            host_memory_percent=raw.get("host_memory_percent", 0.0),
            cgroup_memory_current=raw.get("cgroup_memory_current"),
            cgroup_memory_limit=raw.get("cgroup_memory_limit"),
            cgroup_memory_percent=raw.get("cgroup_memory_percent"),
            cgroup_cpu_limit=raw.get("cgroup_cpu_limit"),
            cgroup_cpu_usage_percent=raw.get("cgroup_cpu_usage_percent"),
            process_cpu_percent=raw.get("process_cpu_percent", 0.0),
            process_memory_rss=raw.get("process_memory_rss", 0),
            process_memory_vms=raw.get("process_memory_vms", 0),
            process_threads=raw.get("process_threads", 1),
            process_fds=raw.get("process_fds"),
            disk_total=raw.get("disk_total"),
            disk_used=raw.get("disk_used"),
            disk_free=raw.get("disk_free"),
            disk_percent=raw.get("disk_percent"),
            network_rx_bytes=raw.get("network_rx_bytes", 0),
            network_tx_bytes=raw.get("network_tx_bytes", 0),
            network_rx_rate=raw.get("network_rx_rate", 0.0),
            network_tx_rate=raw.get("network_tx_rate", 0.0),
            process_uptime=raw.get("process_uptime", 0.0),
            system_uptime=raw.get("system_uptime"),
            telegram_rtt_ms=self._tg_probe.latency_ms,
            telegram_status=self._tg_probe.status,
            os_name=raw.get("os_name", platform.system()),
            kernel=raw.get("kernel", platform.release()),
            python=raw.get("python", platform.python_version()),
            architecture=raw.get("architecture", platform.machine()),
            event_loop_lag_ms=self._loop_monitor.recent_lag_ms,
            db_latency_ms=self._db_probe.latency_ms,
            db_status=self._db_probe.status,
            disk_inodes_percent=raw.get("disk_inodes_percent"),
            environment_name=env.get("name", "VPS / Bare Metal"),
            environment_detail=env.get("detail", ""),
            health=health,
        )

    async def _run(self) -> None:
        last_tg = time.monotonic()
        last_db = time.monotonic()

        while self._started:
            await asyncio.sleep(STATS_SAMPLE_INTERVAL)
            if not self._started:
                break
            started = time.monotonic()
            try:
                # 1. Collect synchronous OS batch in one thread
                raw = await asyncio.to_thread(self._collector.collect)

                # 2. Check decoupled probes
                now_mono = time.monotonic()
                if now_mono - last_tg >= TELEGRAM_PROBE_INTERVAL:
                    last_tg = now_mono
                    t_tg = asyncio.create_task(self._tg_probe.probe(self._client))
                    self._probe_tasks.add(t_tg)
                    t_tg.add_done_callback(self._probe_tasks.discard)

                if now_mono - last_db >= DB_PROBE_INTERVAL:
                    last_db = now_mono
                    t_db = asyncio.create_task(self._db_probe.probe())
                    self._probe_tasks.add(t_db)
                    t_db.add_done_callback(self._probe_tasks.discard)

                # 3. Assemble immutable snapshot
                snapshot = self._build_snapshot(raw)
                async with self._snapshot_lock:
                    self._snapshot = snapshot
            except Exception as exc:
                logger.debug(f"[stats] sampling tick exception: {exc}")

    async def get_snapshot(self, client: Optional[Client] = None, force_refresh: bool = False) -> SystemStatsSnapshot:
        """Instantaneous non-blocking snapshot retrieval, or force fresh live metrics."""
        if client and not self._client:
            self._client = client

        if force_refresh:
            probe_coros = [self._db_probe.probe()]
            if self._client:
                probe_coros.append(self._tg_probe.probe(self._client))

            results = await asyncio.gather(
                asyncio.to_thread(self._collector.collect),
                *probe_coros,
                return_exceptions=True,
            )
            raw = results[0] if (results and isinstance(results[0], dict)) else {}
            if not raw:
                raw = await asyncio.to_thread(self._collector.collect)

            snapshot = self._build_snapshot(raw)
            async with self._snapshot_lock:
                self._snapshot = snapshot
            return snapshot

        # Fast-path if already started and snapshot available
        if self._started:
            async with self._snapshot_lock:
                if self._snapshot is not None:
                    return self._snapshot

        # Acquire lifecycle lock to serialize start or first initialization
        async with self._lifecycle_lock:
            if not self._started:
                await self._loop_monitor.start()
                probe_coros = [self._db_probe.probe()]
                if self._client:
                    probe_coros.append(self._tg_probe.probe(self._client))

                results = await asyncio.gather(
                    asyncio.to_thread(self._collector.collect),
                    *probe_coros,
                    return_exceptions=True,
                )
                initial_raw = results[0] if (results and isinstance(results[0], dict)) else {}
                if not initial_raw:
                    initial_raw = await asyncio.to_thread(self._collector.collect)

                snapshot = self._build_snapshot(initial_raw)
                async with self._snapshot_lock:
                    self._snapshot = snapshot

                self._started = True
                self._task = asyncio.create_task(self._run(), name="stats_sampler_daemon")
                logger.info("[stats] SystemStatsService background sampler started")

            async with self._snapshot_lock:
                if self._snapshot is not None:
                    return self._snapshot

            raw = await asyncio.to_thread(self._collector.collect)
            snap = self._build_snapshot(raw)
            async with self._snapshot_lock:
                self._snapshot = snap
            return snap


stats_service = SystemStatsService()


# =============================================================================
# StatsRenderer (Layer 4)
# =============================================================================

class StatsRenderer:
    """Renders formatted dashboards from an immutable SystemStatsSnapshot."""

    @staticmethod
    def render(snapshot: SystemStatsSnapshot) -> str:
        """
        Renders the EXACT UI format requested by the user.
        Do not modify the visual layout, block styles, or typography.
        """
        total_users = f"{snapshot.users_total:,}" if snapshot.users_total is not None else "N/A"

        # RAM resolution priority: Authoritative cgroup limit if active, else host virtual memory
        if snapshot.cgroup_memory_limit and snapshot.cgroup_memory_limit < (1 << 50):
            ram_total_str = humanbytes(snapshot.cgroup_memory_limit)
            ram_used_str = humanbytes(snapshot.cgroup_memory_current or 0)
            ram_avail_str = humanbytes(max(0, snapshot.cgroup_memory_limit - (snapshot.cgroup_memory_current or 0)))
        elif snapshot.host_memory_total > 0:
            ram_total_str = humanbytes(snapshot.host_memory_total)
            ram_used_str = humanbytes(snapshot.host_memory_used)
            ram_avail_str = humanbytes(snapshot.host_memory_available)
        else:
            ram_total_str = "N/A"
            ram_used_str = "N/A"
            ram_avail_str = "N/A"

        # CPU Status
        cpu_cores = os.cpu_count() or 1
        cpu_usage = snapshot.host_cpu_percent

        # Bot Process
        proc_cpu_sys = snapshot.process_cpu_percent
        cores_used = proc_cpu_sys / 100.0
        proc_rss = humanbytes(snapshot.process_memory_rss)
        proc_vms = humanbytes(snapshot.process_memory_vms)

        # Network
        upload_speed = snapshot.network_tx_rate / 1024.0
        download_speed = snapshot.network_rx_rate / 1024.0
        total_io = (snapshot.network_tx_bytes + snapshot.network_rx_bytes) / (1024 ** 3)

        # System Info
        sys_os = snapshot.os_name
        sys_kernel = snapshot.kernel
        sys_python = snapshot.python
        uptime_str = format_duration(snapshot.process_uptime)

        # Performance (Telegram API latency)
        ping_ms_str = f"{snapshot.telegram_rtt_ms:.0f} ms" if snapshot.telegram_rtt_ms is not None else "N/A"

        # Health state display mapping
        if snapshot.health == HealthState.CRITICAL:
            state_text = "ᴄʀɪᴛɪᴄᴀʟ"
        elif snapshot.health == HealthState.WARNING:
            state_text = "ᴡᴀʀɴɪɴɢ"
        elif snapshot.health == HealthState.UNKNOWN:
            state_text = "ᴜɴᴋɴᴏᴡɴ"
        else:
            state_text = "ʀᴜɴɴɪɴɢ"

        return (
            f"<b><blockquote>≡ 𝗦𝗬𝗦𝗧𝗘𝗠 𝗦𝗧𝗔𝗧𝗨𝗦</blockquote></b>\n"
            f"────────────────────────────\n"
            f"➖➖➖➖➖➖➖➖➖➖➖➖➖➖➖➖➖\n"
            f"<b><blockquote>≡ 𝗧𝗢𝗧𝗔𝗟 𝗨𝗦𝗘𝗥𝗦</b>\n"
            f"≡ sᴛᴀᴛᴇ : {state_text}\n"
            f"≡ ᴛᴏᴛᴀʟ ᴜsᴇʀs : {total_users}</blockquote>\n"
            f"<b><blockquote>≡ 𝗥𝗔𝗠 𝗨𝗦𝗔𝗚𝗘</b>\n"
            f"≡ ᴛᴏᴛᴀʟ : {ram_total_str}\n"
            f"≡ ᴜsᴇᴅ  : {ram_used_str}\n"
            f"≡ ᴀᴠᴀɪʟᴀʙʟᴇ : {ram_avail_str}</blockquote>\n"
            f"<b><blockquote>≡ 𝗖𝗣𝗨 𝗦𝗧𝗔𝗧𝗨𝗦</b>\n"
            f"≡ ᴄᴏʀᴇs : {cpu_cores}\n"
            f"≡ ᴜsᴀɢᴇ : {cpu_usage:.1f}%</blockquote>\n"
            f"<b><blockquote>≡ 𝗕𝗢𝗧 𝗣𝗥𝗢𝗖𝗘𝗦𝗦</b>\n"
            f"≡ ᴄᴘᴜ : {proc_cpu_sys:.1f}% ({cores_used:.2f} cores)\n"
            f"≡ ʀᴀᴍ (ʀss) : {proc_rss}\n"
            f"≡ ʀᴀᴍ (ᴠᴍs) : {proc_vms}</blockquote>\n"
            f"<b><blockquote>≡ 𝗡𝗘𝗧𝗪𝗢𝗥𝗞</b>\n"
            f"≡ ᴜᴘʟᴏᴀᴅ   : {upload_speed:.2f} KB/s\n"
            f"≡ ᴅᴏᴡɴʟᴏᴀᴅ : {download_speed:.2f} KB/s\n"
            f"≡ ᴛᴏᴛᴀʟ ɪ/ᴏ : {total_io:.3f} GB</blockquote>\n"
            f"<b><blockquote>≡ 𝗦𝗬𝗦𝗧𝗘𝗠 𝗜𝗡𝗙𝗢</b>\n"
            f"≡ ᴏs    : {sys_os}\n"
            f"≡ ᴋᴇʀɴᴇʟ : {sys_kernel}\n"
            f"≡ ᴘʏᴛʜᴏɴ : {sys_python}\n"
            f"≡ ᴜᴘᴛɪᴍᴇ : {uptime_str}</blockquote>\n"
            f"────────────────────────────\n"
            f"➖➖➖➖➖➖➖➖➖➖➖➖➖➖➖➖➖\n"
            f"<b><blockquote>≡ 𝗣𝗘𝗥𝗙𝗢𝗥𝗠𝗔𝗡𝗖𝗘</b>\n"
            f"≡ ᴛᴇʟᴇɢʀᴀᴍ ᴀᴘɪ ʀᴛᴛ : <b>{ping_ms_str}</b></blockquote>\n"
            f"<b><blockquote>≡ 𝗕𝗢𝗧 𝗩𝗘𝗥𝗦𝗜𝗢𝗡</b>\n"
            f"≡ ᴠᴇʀsɪᴏɴ : v14 PRO</blockquote>"
        )

    @staticmethod
    def render_compact(snapshot: SystemStatsSnapshot) -> str:
        """Internal compact renderer for diagnostic or status bar usage."""
        disk_str = f"{snapshot.disk_percent:.1f}%" if snapshot.disk_percent is not None else "N/A"
        tg_str = f"{snapshot.telegram_rtt_ms:.0f}ms" if snapshot.telegram_rtt_ms is not None else "N/A"
        return (
            f"[{snapshot.health.value.upper()}] "
            f"CPU {snapshot.host_cpu_percent:.1f}% | "
            f"RAM {humanbytes(snapshot.host_memory_used)}/{humanbytes(snapshot.host_memory_total)} | "
            f"DISK {disk_str} | "
            f"NET ↓{format_rate(snapshot.network_rx_rate)} ↑{format_rate(snapshot.network_tx_rate)} | "
            f"PROC {snapshot.process_cpu_percent:.1f}% | "
            f"TG {tg_str}"
        )

    @staticmethod
    def render_detailed(snapshot: SystemStatsSnapshot) -> str:
        """Internal multi-tier diagnostic view."""
        disk_str = f"{snapshot.disk_percent:.1f}%" if snapshot.disk_percent is not None else "N/A"
        tg_str = f"{snapshot.telegram_rtt_ms:.0f}ms" if snapshot.telegram_rtt_ms is not None else "N/A"
        env_str = f"{snapshot.environment_name} ({snapshot.environment_detail})" if snapshot.environment_detail else snapshot.environment_name
        return (
            f"HEALTH {snapshot.health.value.upper()} | ENV {env_str}\n"
            f"HOST CPU {snapshot.host_cpu_percent:.1f}% "
            f"Load {snapshot.host_load_1m or 0:.2f} {snapshot.host_load_5m or 0:.2f} | "
            f"RAM {humanbytes(snapshot.host_memory_used)} / {humanbytes(snapshot.host_memory_total)} | "
            f"DISK {disk_str}\n"
            f"CONTAINER CPU {snapshot.cgroup_cpu_usage_percent or 0:.1f}% "
            f"RAM {humanbytes(snapshot.cgroup_memory_current or 0)} / {humanbytes(snapshot.cgroup_memory_limit or 0)}\n"
            f"PROCESS CPU {snapshot.process_cpu_percent:.1f}% "
            f"RSS {humanbytes(snapshot.process_memory_rss)} Threads {snapshot.process_threads} FDs {snapshot.process_fds or 'N/A'} | "
            f"TG {tg_str} ({snapshot.telegram_status}) | DB {snapshot.db_status}"
        )


# =============================================================================
# Keyboards & Session Management
# =============================================================================

def _stats_buttons() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("ʀᴇғʀᴇsʜ", callback_data="stats_refresh", style=ButtonStyle.PRIMARY),
            InlineKeyboardButton("ᴄʟᴏsᴇ", callback_data="stats_close", style=ButtonStyle.DANGER),
        ]
    ])


_refresh_lock = asyncio.Lock()
_last_refresh_time: dict[int, float] = {}


# =============================================================================
# AccessPolicy (Layer 5)
# =============================================================================

async def is_stats_admin(user_id: int) -> bool:
    """Centralized authorization check. Fails closed on any error."""
    if not user_id:
        return False
    owner_id = getattr(Config, "OWNER_ID", 0)
    if user_id == owner_id:
        return True
    admins = getattr(Config, "ADMIN", []) or getattr(Config, "ADMINS", [])
    if user_id in admins:
        return True
    try:
        return await admin_svc.is_admin(user_id)
    except Exception as exc:
        logger.warning(f"[stats] admin check error for {user_id}: {exc}")
        return False


async def _is_allowed(message: Message) -> bool:
    user = message.from_user
    if not user:
        return False
    return await is_stats_admin(user.id)


# =============================================================================
# Telegram Error Boundaries & Safe Edits
# =============================================================================

async def _safe_telegram_edit(
    query: CallbackQuery,
    text: str,
    buttons: InlineKeyboardMarkup,
) -> bool:
    try:
        is_media = bool(
            getattr(query.message, "photo", None)
            or getattr(query.message, "caption", None)
            or getattr(query.message, "video", None)
            or getattr(query.message, "document", None)
            or getattr(query.message, "animation", None)
        )
        if is_media:
            await query.edit_message_caption(
                caption=text,
                parse_mode=ParseMode.HTML,
                reply_markup=buttons,
            )
        else:
            await query.edit_message_text(
                text=text,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
                reply_markup=buttons,
            )
        return True
    except MessageNotModified:
        return False
    except MessageIdInvalid:
        logger.debug("[stats] message deleted or invalid during edit")
        return False
    except FloodWait as fw:
        logger.warning(f"[stats] FloodWait({fw.value}s) during edit")
        return False
    except RPCError as rpc:
        logger.warning(f"[stats] RPC error during edit: {rpc}")
        return False
    except Exception as exc:
        logger.error(f"[stats] unexpected error during edit: {exc}")
        return False


async def _build_system_stats_text(client: Client) -> str:
    """Compatibility bridge: fetches snapshot and renders UI in O(1) time."""
    snapshot = await stats_service.get_snapshot(client)
    return StatsRenderer.render(snapshot)


# =============================================================================
# StatsController & Handlers (Layer 6)
# =============================================================================

@Client.on_message(filters.command(["stats", "system", "systerm"]) & _admin_or_sudo_filter())
async def stats_command(client: Client, message: Message) -> None:
    user = message.from_user
    if not user or not await is_stats_admin(user.id):
        return

    if _on_cooldown(user.id, "stats"):
        return

    try:
        await client.send_chat_action(message.chat.id, ChatAction.TYPING)
    except Exception:
        pass

    snapshot = await stats_service.get_snapshot(client)
    text = StatsRenderer.render(snapshot)
    buttons = _stats_buttons()

    try:
        await message.reply_photo(
            photo=STATS_PIC,
            caption=text,
            parse_mode=ParseMode.HTML,
            reply_markup=buttons,
            quote=True,
        )
    except Exception as exc:
        logger.error(f"[stats] reply_photo failed: {exc}, fallback to reply_text")
        await message.reply_text(
            text=text,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
            reply_markup=buttons,
            quote=True,
        )


@Client.on_callback_query(filters.regex(r"^stats(?:_refresh|_close|:r|:c)$"), group=-1)
async def stats_callback_handler(client: Client, query: CallbackQuery) -> None:
    user = query.from_user
    user_id = user.id if user else 0
    if not user_id:
        with suppress(Exception):
            await query.answer()
        return

    # 1. Centralized permission check
    if not await is_stats_admin(user_id):
        with suppress(Exception):
            await query.answer("Oɴʟʏ ʙᴏᴛ ᴏᴡɴᴇʀ ᴀɴᴅ ᴀᴅᴍɪɴs ᴄᴀɴ ᴜsᴇ ᴛʜɪs ʙᴜᴛᴛᴏɴ !", show_alert=True)
        return

    data = query.data or ""
    action = "refresh" if data in ("stats_refresh", "stats:r") else "close"

    # Always ensure query.answer() is called safely
    answered = False
    try:
        if action == "close":
            with suppress(Exception):
                await query.message.delete()
            return

        if action == "refresh":
            # Per-user cooldown check
            now = time.monotonic()
            last_time = _last_refresh_time.get(user_id, 0.0)
            if now - last_time < REFRESH_COOLDOWN:
                with suppress(Exception):
                    await query.answer("Sᴛᴀᴛs ᴀʟʀᴇᴀᴅʏ ᴜᴘ ᴛᴏ ᴅᴀᴛᴇ !", show_alert=False)
                    answered = True
                return

            _last_refresh_time[user_id] = now

            # Clean up old timestamps if dictionary grows beyond 50 entries
            if len(_last_refresh_time) > 50:
                cutoff = now - 60.0
                expired = [uid for uid, t in _last_refresh_time.items() if t < cutoff]
                for uid in expired:
                    _last_refresh_time.pop(uid, None)

            # Coalesce concurrent refreshes
            async with _refresh_lock:
                snapshot = await stats_service.get_snapshot(client, force_refresh=True)
                text = StatsRenderer.render(snapshot)
                buttons = _stats_buttons()
                edited = await _safe_telegram_edit(query, text, buttons)

            if not edited:
                with suppress(Exception):
                    await query.answer("Sᴛᴀᴛs ᴀʟʀᴇᴀᴅʏ ᴜᴘ ᴛᴏ ᴅᴀᴛᴇ !", show_alert=False)
                    answered = True
            else:
                with suppress(Exception):
                    await query.answer("⟲ Rᴇғʀᴇsʜᴇᴅ !", show_alert=False)
                    answered = True
    finally:
        if not answered:
            with suppress(Exception):
                await query.answer()


# =============================================================================
# Lifecycle Helpers
# =============================================================================

async def init(client: Client) -> None:
    """Called on bot startup to initialize the stats subsystem."""
    await stats_service.start(client)


async def shutdown() -> None:
    """Called on bot shutdown to stop the stats subsystem."""
    await stats_service.stop()


__all__ = [
    "humanbytes",
    "format_rate",
    "format_duration",
    "init",
    "shutdown",
    "is_stats_admin",
    "stats_service",
    "SystemStatsService",
    "SystemStatsSnapshot",
    "StatsRenderer",
    "HealthState",
    "evaluate_health",
    "StatsCapabilities",
    "_build_system_stats_text",
    "_stats_buttons",
    "_is_allowed",
    "stats_command",
    "stats_callback_handler",
    "_safe_telegram_edit",
    "REFRESH_COOLDOWN",
]
