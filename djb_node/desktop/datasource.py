# SPDX-License-Identifier: Apache-2.0
"""桌面客户端数据层：协议 + 真实现 + 假实现；任何失败降级为「暂不可用」。

设计边界
========

* **纯 stdlib**：本模块不 import tkinter；无图形环境也能跑全量单测。
* **永不抛栈**：每个数据域由 :meth:`LocalDataSource._safe` 包裹；外部依赖（CLI 子进程 /
  云端 HTTP / GPU 工具 / 日志文件 / 本机状态库）任何失败都变成
  :class:`Unavailable`（含中文原因 + 下一步），UI 只渲染
  :attr:`Unavailable.text`（``暂不可用（原因）``），不会空白、不会 0 冒充无数据。
* **只读**：本层不写 daemon、不写 store；需要写的地方（接入配置）在
  :mod:`djb_node.desktop.access`，且落的是本机自有文件。
* **真实现走既有接口**：状态用 ``python -m djb_node status --json``（与托盘同一条只读路径）；
  云端只用 :class:`djb_node.api.NodeApi` 上**已存在**的只读方法（模型目录 / 绑定 / 策略 /
  能力），不臆造端点 —— 云端暂无「任务 / 收据 / 收益明细」接口时，这些视图如实显示
  「暂不可用（云端接口未接线）」并回落到本地事实。
* **可替换**：:class:`DataSource` 是协议；测试注入 :class:`FakeDataSource` /
  :class:`NullDataSource`，不需要真 CLI、真网络、真 GPU。

数据域
======
:data:`SECTIONS` 的 13 项对应 13 个视图的数据来源（视图映射见 :mod:`djb_node.desktop.views`）。
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Protocol, Sequence, runtime_checkable

from ..errors import StoreNotInitializedError
from ..platform import inproc_cli
from ..platform.no_window import subprocess_window_kwargs
from ..state import NEXT_STEP, TERMINAL_REASONS, reason_label
from .access import ACCESS_FILE, AccessConfig, FileAccessStore, mask_secret

__all__ = [
    "DATA_SOURCE_HINT", "DataSource", "FakeDataSource", "LocalDataSource", "NullDataSource",
    "ProviderError", "RingLog", "SECTIONS", "Snapshot", "UNAVAILABLE", "Unavailable",
    "benchmark", "cli_command", "gpu_devices", "local_facts", "parse_rocm_smi",
    "parse_nvidia_smi",
]

#: 统一不可用文案（基准 §3：未知/未接线 = 灰 + 「暂不可用」）
UNAVAILABLE = "暂不可用"
#: 无数据时的下一步提示
DATA_SOURCE_HINT = "稍后刷新；仍未恢复请查看日志或运行 djb diagnose"

#: 13 个数据域（顺序即视图顺序，见 :mod:`djb_node.desktop.views`）
SECTIONS: tuple[str, ...] = (
    "status", "bench", "gpu", "models", "tasks", "receipts",
    "earnings", "agent", "token_plan", "access", "yield", "account", "logs",
)
#: 日志级别（与 :data:`djb_node.facts.LOG_LEVELS` 一致 + warning/error）
LOG_LEVELS: tuple[str, ...] = ("debug", "info", "warning", "error", "critical")


def cli_command(argv: Sequence[str]) -> list[str]:
    """CLI 子进程命令行：打包后**优先用同目录 djb-node**，否则回落到 python -m。

    为什么（owner #2 / F3）：onefile 里 `sys.executable` 是桌面端自己，`-m djb_node`
    会让 CPython 在**同一份 onefile** 上再解包一次（真机约 6 s/次，首屏前两次 ⇒ ~12 s）。
    同目录的 `djb-node.exe` 是独立的控制台 onefile，仍然要解包，但复用的是同一目录的
    压缩包映像与系统缓存，实测明显更快；更重要的是：找不到兄弟文件时**行为与旧版一致**。

    桌面动作通道（``app._make_cli_runner``）与数据层（``LocalDataSource._cli_command``）
    共用这一口径：冻结包的 windowed GUI 入口（``sys.executable`` = djb-desktop.exe）
    执行 ``-m djb_node`` 是静默空操作（exit 0、stdout 空），不能当 CLI 子进程入口
    （CHG-20261217-07：0.7.5 Windows 冻结包「保存共享模型/保存接入」必失败）。
    """
    items = list(argv)
    if bool(getattr(sys, "frozen", False)):
        here = os.path.dirname(os.path.abspath(sys.executable))
        names = ("djb-node.exe",) if os.name == "nt" else ("djb-node",)
        for name in names:
            candidate = os.path.join(here, name)
            if os.path.isfile(candidate):
                return [candidate, *items]
    return [sys.executable, "-m", "djb_node", *items]


class ProviderError(RuntimeError):
    """某个数据域取数失败；消息只放**短中文原因**，不带 URL / 令牌 / 原始异常文本。

    ``auth_required``：**是不是「登录过期/无凭据」这一类**（401/403）。视图层据此把
    「重新登录」入口放到顶部横幅（R2.1 ①，原来全站 401 是死路：只显示一句
    「暂不可用（登录已过期）」，没有任何可点的下一步）。
    """

    def __init__(self, reason: str, *, hint: str = DATA_SOURCE_HINT,
                 auth_required: bool = False) -> None:
        super().__init__(reason)
        self.reason = str(reason)
        self.hint = str(hint)
        self.auth_required = bool(auth_required)

    @property
    def text(self) -> str:
        """统一口径：``暂不可用（原因）``（拼给 note 用，避免各处自己造词）。"""
        return UNAVAILABLE + "（" + self.reason + "）"


@dataclass(frozen=True)
class Unavailable:
    """「暂不可用」：有原因、有下一步；不是一个空字符串，也不是 0。"""

    reason: str
    hint: str = DATA_SOURCE_HINT
    #: 这个域是因为「登录过期 / 无凭据」才不可用（401/403）→ 顶部横幅给「重新登录」
    auth_required: bool = False

    def __post_init__(self) -> None:
        if not str(self.reason or "").strip():
            raise ValueError("Unavailable 必须给出原因")

    @property
    def text(self) -> str:
        return UNAVAILABLE + "（" + self.reason + "）"

    def to_dict(self) -> dict[str, Any]:
        return {"status": "unavailable", "reason": self.reason, "hint": self.hint,
                "text": self.text, "auth_required": self.auth_required}


@dataclass(frozen=True)
class Snapshot:
    """一次取数的结果：每个数据域要么是映射，要么是 :class:`Unavailable`。"""

    sections: Mapping[str, Any]
    fetched_at: str = ""
    source: str = "local"
    notes: tuple[str, ...] = ()

    def get(self, name: str, default: Any = None) -> Any:
        return self.sections.get(name, default)

    def ok(self, name: str) -> bool:
        return isinstance(self.sections.get(name), Mapping)

    def missing(self, name: str) -> Unavailable | None:
        value = self.sections.get(name)
        return value if isinstance(value, Unavailable) else None

    # ── R2.1 ①：401 是**整窗**状态，不是某一个数据域的状态
    def login_required(self) -> tuple[str, str]:
        """有哪个域在喊「登录过期」（401/403）→ 返回 ``(域, 原因)``；否则 ``("", "")``。

        为什么放在快照上：一轮取数里 tasks / receipts / earnings / account 会**同时** 401，
        但客户只需要一条横幅（不是四条「暂不可用」）。取第一条就够，不重复说同一件事。
        """
        for name, value in self.sections.items():
            if isinstance(value, Unavailable) and value.auth_required:
                return str(name), value.reason
        return "", ""

    @property
    def needs_login(self) -> bool:
        return bool(self.login_required()[0])

    def text_of(self, name: str, field: str = "", default: str = UNAVAILABLE) -> str:
        """渲染取值：域不可用时直接给「暂不可用（原因）」，字段缺失给 ``default``。"""
        value = self.sections.get(name)
        if isinstance(value, Unavailable):
            return value.text
        if not isinstance(value, Mapping):
            return default
        if not field:
            return default
        raw = value.get(field)
        return default if raw is None or raw == "" else str(raw)


@runtime_checkable
class DataSource(Protocol):
    """数据源协议：一次取全部（或指定）数据域；不抛异常。"""

    def snapshot(self, *, sections: Sequence[str] | None = None) -> Snapshot:
        ...


# ─────────────────────────────────────────────────────────────── 本机事实 / 跑分
def _read_meminfo() -> tuple[int, int]:
    """返回 (总内存字节, 可用字节)；读不到给 (0, 0)（调用方按不可用处理）。"""
    try:
        text = Path("/proc/meminfo").read_text(encoding="ascii", errors="ignore")
    except OSError:
        return 0, 0
    values: dict[str, int] = {}
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        chunk = rest.strip().split()
        if chunk and chunk[0].isdigit():
            values[key.strip()] = int(chunk[0]) * 1024
    return values.get("MemTotal", 0), values.get("MemAvailable", 0)


def local_facts(home: str | os.PathLike | None = None) -> dict[str, Any]:
    """本机 CPU / 内存 / 磁盘 / 系统事实（纯读取，无网络）。"""
    total_mem, avail_mem = _read_meminfo()
    disk_total = disk_free = 0
    try:
        usage = shutil.disk_usage(str(home or Path.home()))
        disk_total, disk_free = int(usage.total), int(usage.free)
    except OSError:
        pass
    load = os.getloadavg() if hasattr(os, "getloadavg") else (0.0, 0.0, 0.0)
    return {
        "cpu_count": os.cpu_count() or 0,
        "cpu_load_1m": round(float(load[0]), 2),
        "mem_total_bytes": total_mem,
        "mem_available_bytes": avail_mem,
        "disk_total_bytes": disk_total,
        "disk_free_bytes": disk_free,
        "platform": platform.platform(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }


def benchmark(*, budget_s: float = 10.0, clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    """本地跑分（本地计算，≤budget_s 秒；不联网、不读写用户数据）。

    三项：sha256 吞吐（MB/s）、浮点循环（Mops/s）、整数位运算（Mops/s）。
    每项都在 deadline 前收手，避免慢机器卡住 UI。
    """
    import hashlib
    deadline = clock() + max(0.5, float(budget_s))
    block = b"djb-daylight-signal" * 4096            # 80 KiB
    digest_mb = 0.0
    started = clock()
    while clock() < deadline:
        for _ in range(32):
            hashlib.sha256(block).digest()
            digest_mb += len(block) / (1024 * 1024)
        if clock() - started >= 0.25:
            break
    hash_seconds = max(1e-6, clock() - started)

    floats = 0
    started = clock()
    value = 1.000001
    while clock() < deadline and clock() - started < 0.25:
        for _ in range(20000):
            value = value * 1.0000001 + 0.0000001
        floats += 20000
    float_seconds = max(1e-6, clock() - started)

    integers = 0
    started = clock()
    acc = 12345
    while clock() < deadline and clock() - started < 0.25:
        for _ in range(50000):
            acc = (acc * 1103515245 + 12345) & 0x7FFFFFFF
        integers += 50000
    int_seconds = max(1e-6, clock() - started)
    return {
        "hash_mbps": round(digest_mb / hash_seconds, 1),
        "float_mops": round(floats / float_seconds / 1e6, 2),
        "int_mops": round(integers / int_seconds / 1e6, 2),
        "budget_s": float(budget_s),
        "elapsed_s": round(hash_seconds + float_seconds + int_seconds, 2),
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }


# ─────────────────────────────────────────────────────────────── GPU
def parse_nvidia_smi(text: str) -> list[dict[str, Any]]:
    """解析 ``nvidia-smi --query-gpu=... --format=csv,noheader,nounits``。"""
    devices = []
    for line in str(text or "").splitlines():
        parts = [item.strip() for item in line.split(",")]
        if len(parts) < 5 or not parts[0]:
            continue
        devices.append({"vendor": "nvidia", "name": parts[0],
                        "memory_total_mb": _to_int(parts[1]), "memory_used_mb": _to_int(parts[2]),
                        "temperature_c": _to_int(parts[3]), "utilization_pct": _to_int(parts[4])})
    return devices


def parse_rocm_smi(payload: Any) -> list[dict[str, Any]]:
    """解析 ``rocm-smi --json``；字段名随版本变化，做容错读取。"""
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            return []
    if not isinstance(payload, Mapping):
        return []
    devices = []
    for key, value in payload.items():
        if not isinstance(value, Mapping) or not str(key).lower().startswith("card"):
            continue
        name = str(value.get("Card series") or value.get("Card SKU")
                   or value.get("Card Series") or value.get("Device Name") or key)
        devices.append({
            "vendor": "amd", "name": name,
            "memory_total_mb": _to_int(value.get("VRAM Total Memory (B)"), scale=1024 * 1024),
            "memory_used_mb": _to_int(value.get("VRAM Total Used Memory (B)"), scale=1024 * 1024),
            "temperature_c": _to_int(value.get("Temperature (Sensor edge) (C)")
                                     or value.get("Temperature (Sensor junction) (C)")),
            "utilization_pct": _to_int(value.get("GPU use (%)")),
        })
    return devices


def _to_int(value: Any, *, scale: int = 1) -> int | None:
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    if number < 0 or not number < float("inf"):
        return None
    return int(number // scale) if scale != 1 else int(number)


def gpu_devices(*, run: Callable[[Sequence[str]], str] | None = None,
                which: Callable[[str], str | None] = shutil.which) -> dict[str, Any]:
    """GPU 探测：nvidia-smi 优先，rocm-smi 兜底；都没有 → 无 GPU（不是错误）。"""
    runner = run or _run_text
    attempts: list[str] = []
    if which("nvidia-smi"):
        try:
            text = runner(["nvidia-smi", "--query-gpu=name,memory.total,memory.used,"
                                      "temperature.gpu,utilization.gpu",
                           "--format=csv,noheader,nounits"])
            devices = parse_nvidia_smi(text)
            if devices:
                return {"present": True, "devices": devices, "note": "nvidia-smi"}
            attempts.append("nvidia-smi 无输出")
        except (OSError, subprocess.SubprocessError) as exc:
            attempts.append("nvidia-smi 失败：" + type(exc).__name__)
    else:
        attempts.append("没有 nvidia-smi")
    if which("rocm-smi"):
        try:
            devices = parse_rocm_smi(runner(["rocm-smi", "--json", "--showproductname",
                                             "--showmeminfo", "vram", "--showtemp", "--showuse"]))
            if devices:
                return {"present": True, "devices": devices, "note": "rocm-smi"}
            attempts.append("rocm-smi 无输出")
        except (OSError, subprocess.SubprocessError) as exc:
            attempts.append("rocm-smi 失败：" + type(exc).__name__)
    else:
        attempts.append("没有 rocm-smi")
    return {"present": False, "devices": [], "note": "本机无可用 GPU（" + "；".join(attempts) + "）"}


def _run_text(argv: Sequence[str], *, timeout: float = 4.0) -> str:
    completed = subprocess.run(list(argv), capture_output=True, text=True, timeout=timeout,
                               check=False, stdin=subprocess.DEVNULL,
                               **subprocess_window_kwargs())
    if completed.returncode != 0:
        raise ProviderError("命令返回非零")
    return completed.stdout


# ─────────────────────────────────────────────────────────────── 日志 ring buffer
class RingLog:
    """本地日志 ring buffer：尾部读 JSONL 到定长 deque，按级别筛选。

    只读、不轮转、不删除；解析失败的行记为 ``level="unknown"`` 而不是丢弃
    （否则「日志为空」和「日志坏了」无法区分）。
    """

    def __init__(self, path: str | os.PathLike, *, limit: int = 2000) -> None:
        self._path = Path(path)
        self._limit = max(1, int(limit))

    @property
    def path(self) -> Path:
        return self._path

    def tail(self, *, limit: int = 200) -> list[dict[str, Any]]:
        from collections import deque
        count = max(1, min(int(limit), self._limit))
        buffer: deque[str] = deque(maxlen=self._limit)
        try:
            with self._path.open("r", encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    buffer.append(line)
        except FileNotFoundError:
            raise ProviderError("日志文件尚未生成", hint="daemon 启动后会出现 " + self._path.name)
        except OSError as exc:
            raise ProviderError("日志不可读（" + type(exc).__name__ + "）") from None
        rows = [_parse_log_line(line) for line in list(buffer)[-count:]]
        return rows

    def read(self, *, level: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        rows = self.tail(limit=limit if not level else self._limit)
        if level and level != "all":
            wanted = str(level).lower()
            rows = [row for row in rows if str(row.get("level")) == wanted]
        return rows[-limit:]


def _parse_log_line(line: str) -> dict[str, Any]:
    text = line.strip()
    if not text:
        return {"ts": "", "level": "unknown", "event": "（空行）"}
    try:
        payload = json.loads(text)
    except ValueError:
        return {"ts": "", "level": "unknown", "event": text[:160]}
    if not isinstance(payload, Mapping):
        return {"ts": "", "level": "unknown", "event": text[:160]}
    level = str(payload.get("level") or "unknown").lower()
    return {"ts": str(payload.get("ts") or ""), "level": level,
            "event": str(payload.get("event") or ""),
            "fields": {key: value for key, value in payload.items()
                       if key not in ("ts", "level", "event", "module")}}


# ─────────────────────────────────────────────────────────────── 真实现
class LocalDataSource:
    """真实数据源：只读 CLI + 本机事实 + GPU 工具 + 日志 + 云端（可选）。

    ``runner`` / ``cloud`` / ``which`` / ``facts`` / ``bench`` / ``store_factory``
    都可注入：单测不需要真 CLI、真网络、真 GPU。
    """

    def __init__(self, home: str | os.PathLike | None = None, *,
                 runner: Callable[[Sequence[str]], Mapping[str, Any]] | None = None,
                 cloud: Any | None = None,
                 cloud_factory: Callable[[str], Any] | None = None,
                 which: Callable[[str], str | None] = shutil.which,
                 facts: Callable[[], Mapping[str, Any]] = local_facts,
                 bench: Callable[..., Mapping[str, Any]] = benchmark,
                 store_factory: Callable[[Path], Any] | None = None,
                 update_status: Callable[[], Mapping[str, Any]] | None = None,
                 clock: Callable[[], float] = time.time,
                 cli_timeout: float = 8.0,
                 log_limit: int = 2000,
                 boot: Mapping[str, Any] | None = None) -> None:
        from ..config import resolve_home
        self._home = Path(home or resolve_home(None))
        self._runner = runner or self._cli_runner
        self._cloud = cloud
        # 首启竞态（2026-11-11 正式环境实测）：桌面端先起 daemon（只等控制口 ping 通），
        # 再构造本对象；此刻 daemon 往往还没完成节点注册，client_key 尚未落盘 →
        # cloud 为 None。旧实现此后永不重建，账户页就一直停在「未登录节点」，
        # 只有重启窗口才恢复。这里留一个"每轮刷新重试一次"的装配入口。
        if cloud is None and cloud_factory is None:
            from .nodecloud import NodeCloudClient
            cloud_factory = NodeCloudClient.from_home
        self._cloud_factory = cloud_factory
        self._cloud_probed = False
        # D-2（CHG-20261219-02）：云客户端与「建成时用的凭据指纹」绑定。auth --recover /
        # 重新绑定会换 client_key，旧实现把 self._cloud 固化 → 继续拿旧 key 调
        # /node/binding/device 401（重启客户端才恢复）。注入的 cloud 不参与重建。
        self._cloud_injected = cloud is not None
        self._cloud_key = ""
        self._offline_reason = ""          # 本轮刷新已确认的「连不上」原因（跨域复用）
        self._which = which
        # 本轮快照内的 status 记忆化（见 status()）；快照外恒为 None
        self._status_cache: Mapping[str, Any] | None = None
        self._status_error: ProviderError | None = None
        self._in_snapshot = False
        # 机器画像 TTL 缓存：硬件型号不会在 60 s 内变，而 Windows 上每次采集是
        # 3 次 powershell.exe（真机 200-500 ms/次，且从 windowed 进程起会弹黑框）
        self._profile_cache: tuple[Any, float] = (None, 0.0)
        # #9（0.7.8）：收据页 60 s 本机缓存（云端 list_receipts 分页 + 本机解密 200 条，
        # 每轮刷新都重跑太贵）。受 client.snapshot_cache 开关控制；「刷新（强制重拉）」
        # 调 invalidate_receipts_cache() 清掉后真重拉。
        self._receipts_cache: dict[str, Any] | None = None
        self._gpu_cache: Any = None
        self._facts = facts
        self._bench = bench
        self._store_factory = store_factory
        # G4（RC14 P0）：账户页要显示「当前版本 / 上次检查更新结果」。这里只读**本地**
        # 记录（`Store.update_state()` + install），**不发网络请求**——真正的检查由
        # `update.check` 动作在 worker 线程里做。
        self._update_status = update_status
        self._clock = clock
        # 首启自举结果（bootstrap.start_daemon）：``reason`` / ``log`` 用来解释「节点为什么
        # 没起来」。只有 status 的话页面只能说「daemon 未运行」，真因（缺 djb-node.exe /
        # 启动超时）被吞掉——S3 客户现场就是这个现象。
        self._boot: dict[str, Any] = dict(boot or {})
        self._cli_timeout = float(cli_timeout)
        self._access = FileAccessStore(self._home / ACCESS_FILE)
        self._logs = RingLog(self._home / "logs" / "djb.log", limit=log_limit)
        self.notes: list[str] = []

    # ── 基础
    @property
    def home(self) -> Path:
        return self._home

    @property
    def access_store(self) -> FileAccessStore:
        return self._access

    @property
    def log_ring(self) -> RingLog:
        return self._logs

    def _cli_command(self, argv: Sequence[str]) -> list[str]:
        """CLI 子进程命令行：打包后**优先用同目录 djb-node**，否则回落到 python -m。

        规则与说明统一在 :func:`cli_command`（数据层与桌面动作通道共用）。
        """
        return cli_command(argv)

    def _cli_runner(self, argv: Sequence[str]) -> Mapping[str, Any]:
        """只读子进程：``python -m djb_node <argv> --json``（与托盘同一条路径）。"""
        if "--json" not in argv:
            argv = list(argv) + ["--json"]
        command = self._cli_command(argv)
        # 必须带上本数据源自己的 home：不带就会去读**真实** ~/.djb
        # （临时 home 的窗口显示别人家的节点状态，甚至因为库版本更新而整域不可用）
        env = dict(os.environ)
        if self._home:
            env["DJB_HOME"] = str(self._home)
        # 硬自检：子进程的 home 必须就是本数据源的 home。
        # 少传一次就会去读真实 ~/.djb（窗口显示别人家节点的状态），这里直接拦住。
        expected = str(self._home or "")
        if env.get("DJB_HOME", "") != expected:
            raise ProviderError("本机命令的 home 不一致（拒绝执行）")
        # 加速路径（默认关闭，见 platform.inproc_cli 的三字段开关）：同一份 CLI 代码在
        # 本进程里跑，省掉 onefile 冷启动（真机 1.5-1.6 s/次）。任何不合适都返回 None →
        # 下面原路起子进程，行为与 0.3.4 逐字一致。
        inproc = inproc_cli.call(argv, home=self._home)
        returncode, stdout, stderr = -1, "", ""
        if inproc is not None:
            returncode, stdout, stderr = inproc
        else:
            try:
                # 编码必须显式钉成 UTF-8：子进程是**我们自己**的 CLI，`cli.main()` 会
                # `_enable_utf8_stdio()` 强制以 UTF-8 写 stdout（0.2.3 修的 Windows 控制台
                # 乱码）。父进程若沿用本地代码页（中文 Windows = cp936）解码，UTF-8 中文
                # 三字节被判非法 → ``UnicodeDecodeError`` → payload 拿不到 → ``status()``
                # 报「状态回显不完整」→ 依赖 status 的 token_plan / access / account 一起
                # 变成「暂不可用」。``errors="replace"`` 是兜底：宁可屏幕上出现一个 U+FFFD，
                # 也不许因为一个坏字节把整个视图打成不可用。
                completed = subprocess.run(command, capture_output=True,
                                           encoding="utf-8", errors="replace",
                                           timeout=self._cli_timeout, check=False,
                                           env=env, stdin=subprocess.DEVNULL,
                                           **subprocess_window_kwargs())
            except subprocess.TimeoutExpired:
                raise ProviderError("本地命令超时") from None
            except OSError as exc:
                raise ProviderError("本地命令无法执行（" + type(exc).__name__ + "）") from None
            returncode, stdout, stderr = (completed.returncode, completed.stdout,
                                          completed.stderr)
        if returncode != 0:
            # 把 CLI 的原话带上来（「本机未初始化：先执行 djb init」比「退出码 3」有用得多）
            lines = [line.strip() for line in (stderr or stdout or "").splitlines()
                     if line.strip() and not line.strip().startswith("details=")]
            detail = lines[0].removeprefix("djb: ") if lines else ""
            # RC15-039 #11：CLI 的「先执行 djb init」被原样搬到界面上，客户却没有终端入口。
            # 客户端的规矩：**要么做成界面内动作，要么明说这条要去终端跑并给完整命令**。
            if "djb init" in detail:
                detail = (detail[:160] + "（这条要在终端里跑：djb init；"
                          "桌面端没有初始化入口，界面里点不到）")
            raise ProviderError(detail[:260] or "本地命令退出码 " + str(returncode))
        try:
            payload = json.loads(stdout or "{}")
        except ValueError:
            raise ProviderError("本地命令输出不是 JSON") from None
        if not isinstance(payload, Mapping):
            raise ProviderError("本地命令输出格式不符")
        return payload

    def _store(self):
        if self._store_factory is not None:
            return self._store_factory(Path(self._home) / "state.db")
        from ..store import Store
        return Store(str(Path(self._home) / "state.db"))

    def _safe(self, name: str, loader: Callable[[], Any]) -> Any:
        try:
            value = loader()
        except ProviderError as exc:
            return Unavailable(exc.reason, exc.hint, auth_required=exc.auth_required)
        except KeyError as exc:                        # 依赖模块字段改名（并行写者）
            return Unavailable(name + " 数据结构变化（缺 " + str(exc.args[0])[:24] + "）")
        except Exception as exc:                       # 任何未预期失败都不许冒泡到 UI
            return Unavailable(name + " 读取失败（" + type(exc).__name__ + "）")
        return value

    # ── 组装
    def snapshot(self, *, sections: Sequence[str] | None = None) -> Snapshot:
        wanted = tuple(sections) if sections else SECTIONS
        unknown = [name for name in wanted if name not in SECTIONS]
        if unknown:
            raise ValueError("未知数据域：" + ", ".join(unknown))
        loader = {
            "status": self._status, "bench": self._bench_section, "gpu": self._gpu,
            "models": self._models, "tasks": self._tasks, "receipts": self._receipts,
            "earnings": self._earnings, "agent": self._agent,
            "token_plan": self._token_plan_section, "access": self._access_section,
            "yield": self._yield, "account": self._account, "logs": self._logs_section,
        }
        collected: dict[str, Any] = {}
        self._offline_reason = ""
        self._cloud_probed = False         # 每轮刷新给「重新装配云端客户端」一次机会
        # status 缓存只在**这一轮快照内**有效：5 个数据域（status/tasks/earnings/
        # token_plan/yield）都要同一份 ``djb status --json``，旧实现各跑一次子进程
        # （冻结包 onefile 冷启动真机 1.6 s/次 → 一轮刷新 8 秒）。此处一轮只取一次。
        self._status_cache = None
        self._status_error = None
        self._gpu_cache = None
        self._in_snapshot = True
        try:
            for name in wanted:
                collected[name] = self._safe(name, loader[name])
        finally:
            self._in_snapshot = False
        return Snapshot(sections=collected,
                        fetched_at=time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(self._clock())),
                        source="local", notes=tuple(self.notes))

    # ── 各数据域
    def status(self) -> Mapping[str, Any]:
        """``djb status --json``：**一轮快照内只跑一次**（结果给 5 个域共用）。

        为什么记忆化：``status`` 是 13 个域里 5 个（status / tasks / earnings /
        token_plan / yield）的共同依赖，旧实现对每个域各起一次 CLI 子进程；冻结包
        onefile 冷启动真机 1.6 s/次，光这一项就吃掉 8 s（S2「点了没反应」）。
        缓存**只在一次 ``snapshot()`` 内有效**：快照外直接调 ``status()`` 永远取新值。
        失败也缓存（同一轮里不重复等同一个失败的超时）。
        """
        if self._in_snapshot:
            if self._status_cache is not None:
                return self._status_cache
            if self._status_error is not None:
                raise self._status_error
        try:
            payload = self._runner(["status"])
            if not isinstance(payload, Mapping) or "state" not in payload:
                raise ProviderError("状态回显不完整")
        except ProviderError as exc:
            if self._in_snapshot:
                self._status_error = exc
            raise
        if self._in_snapshot:
            self._status_cache = payload
        return payload

    def _status(self) -> Mapping[str, Any]:
        return dict(self.status())

    def _bench_section(self) -> Mapping[str, Any]:
        facts = dict(self._facts())
        checks = []
        try:
            from ..envcheck import check_hardware, check_runtime, check_system
            from ..config import ClientConfig, Paths
            from ..util import utcnow
            now = utcnow()
            paths = Paths(str(self._home))
            # 三个探针签名都是 (now, ...)：少传参会在界面上变成「检测失败（TypeError）」
            # check_hardware 现场采集会跑 3 次 powershell（Windows）；画像按 TTL 复用
            profile = self._machine_profile()
            for probe in (lambda: check_system(now),
                          lambda: check_hardware(now, profile=profile),
                          lambda: check_runtime(now, paths)):
                try:
                    check = probe()
                    # Check 的字段是 id/title/status/conclusion/next_step（status: ok/warn/fail/na）
                    data = check.to_dict() if hasattr(check, "to_dict") else {}
                    status = str(data.get("status") or "")
                    checks.append({
                        "id": str(data.get("id") or ""),
                        "level": {"ok": "ok", "fail": "error"}.get(status, "warn"),
                        "status": status,
                        "summary": (str(data.get("title") or "") + "："
                                    + str(data.get("conclusion") or "")).strip("："),
                        "next_step": str(data.get("next_step") or ""),
                    })
                except Exception as exc:             # 单项失败不影响其余
                    checks.append({"id": "probe", "level": "warn",
                                   "summary": "检测失败（" + type(exc).__name__ + "）",
                                   "next_step": "稍后重试"})
            _ = ClientConfig
        except ImportError:
            checks.append({"id": "envcheck", "level": "warn", "summary": "环境检测模块不可用",
                           "next_step": "升级客户端后重试"})
        return {**facts, "checks": checks,
                "gpu": self._safe("gpu", self._gpu)}

    def _gpu(self) -> Mapping[str, Any]:
        """GPU 探测（nvidia-smi / rocm-smi）。**一轮快照内只跑一次**。

        ``bench`` 域为了渲染「硬件检测」卡片会内嵌一份 gpu，``gpu`` 域自己也要一份；
        旧实现一次刷新跑两遍 ``nvidia-smi``（Windows 上 = 两个黑框 + 2×59 ms）。
        """
        if self._in_snapshot:
            cached = self._gpu_cache
            if isinstance(cached, BaseException):   # 本轮已失败过：不再探第二遍
                raise cached
            if cached is not None:
                return cached
            try:
                value = gpu_devices(which=self._which)
            except BaseException as exc:
                self._gpu_cache = exc
                raise
            self._gpu_cache = value
            return value
        return gpu_devices(which=self._which)

    #: 机器画像缓存时长（秒）：硬件型号 / 核数 / 显存不会在窗口开着的时候变
    PROFILE_TTL_S = 60.0

    def _machine_profile(self) -> dict[str, Any] | None:
        """本机机器画像（CPU/内存/磁盘/GPU 型号），TTL 内只采集一次。

        Windows 上 :func:`machine_profile.collect` 会跑 3 次 ``powershell.exe``
        （Win32_Processor / Win32_OperatingSystem / Win32_VideoController）。旧实现每次
        刷新都采一遍 → 一次刷新 3 个黑框 + 0.6-1.5 s。缓存的是**静态画像**，实时数字
        （负载 / 显存占用 / 利用率）仍由 ``check_hardware`` 现场读，不受影响。
        """
        cached, stamp = self._profile_cache
        now = time.monotonic()
        if stamp and (now - stamp) < self.PROFILE_TTL_S:
            return cached if isinstance(cached, dict) else None
        data: dict[str, Any] = {}
        try:
            from .. import machine_profile as profile_mod
            data = dict(profile_mod.collect(home=str(self._home)).to_dict())
        except Exception:
            # 采集失败给**空 dict**（不是 None）：``check_hardware(profile=None)`` 会现场
            # 再采一遍 → 失败场景反而比修复前多跑一次 powershell。空 dict 走「没有画像」
            # 的同一条分支（与旧实现 collect 失败时 check_hardware 拿到的 None 等价）。
            data = {}
        self._profile_cache = (data, now)
        return data

    def _credential_fingerprint(self) -> str:
        """当前本机节点凭据（client_key）的指纹：只用于判断「要不要重建云端客户端」。

        D-2（CHG-20261219-02）：``auth --recover`` / 重新绑定后 client_key 会变。这里只
        读本机凭据文件（不发请求），返回 sha256 前 16 位——不把明文 key 再存一份。
        没有凭据（首启未注册 / 已登出）返回空串 → 不参与重建判断。
        """
        try:
            from ..config import Paths
            from ..secure import CredentialStore
            key = CredentialStore(Paths(str(self._home))).client_key() or ""
        except Exception:
            return ""
        if not key:
            return ""
        return hashlib.sha256(str(key).encode("utf-8")).hexdigest()[:16]

    def _ensure_cloud(self) -> Any | None:
        """按本机凭据惰性装配云端客户端；同一轮刷新只尝试一次。

        首启时 daemon 刚被拉起、注册还没完成 → ``client_key`` 尚未落盘 → 首次装配
        必然拿不到客户端。等 daemon 注册完成后再点「刷新」，本方法会重新读凭据并接上，
        **不需要重启窗口**（旧实现把 None 固化在对象里，只能重启）。

        D-2（2026-12-19）：已装好的客户端若发现本机 client_key 变了（``auth --recover`` /
        重新绑定）→ 旧客户端作废、当场按新凭据重建；重建失败就如实给 None（下一轮再试），
        绝不把旧 key 客户端留给调用方（旧行为：401 直到重启客户端）。
        """
        if self._cloud is not None:
            if getattr(self, "_cloud_injected", False):
                return self._cloud
            current = self._credential_fingerprint()
            if not current or current == getattr(self, "_cloud_key", ""):
                return self._cloud
            # 凭据已变更：清掉旧客户端，下面同一轮里按新凭据重建
            self._cloud = None
            self._cloud_key = ""
            self._cloud_probed = False
        if self._cloud_probed or self._cloud_factory is None:
            return None
        self._cloud_probed = True
        fingerprint = self._credential_fingerprint()
        try:
            self._cloud = self._cloud_factory(str(self._home))
        except Exception:                  # 凭据 / 配置坏了也不该让窗口打不开
            self._cloud = None
        self._cloud_key = fingerprint if self._cloud is not None else ""
        return self._cloud

    @property
    def cloud(self) -> Any | None:
        """云端客户端（惰性装配）。RM-090 D4：桌面端设备码绑定读的就是这个属性——
        `controller._device_client()` 用 `getattr(source, "cloud", None)`；此前只有
        `_cloud`/`_ensure_cloud()`，没有公开的 `cloud` → 永远 None →
        「绑定服务未开通（当前数据源没有云端客户端）」，云端一次 `/node/binding/device`
        都收不到。没登录/没凭据时照旧返回 None（`_ensure_cloud` 的语义不变）。"""
        return self._ensure_cloud()

    def _no_cloud_reason(self) -> str:
        """没登录节点时的原因：区分「本机还没注册」与「注册了但没绑定账号」。"""
        node_id = ""
        try:
            from ..config import Paths
            from ..secure import CredentialStore
            node_id = str(CredentialStore(Paths(str(self._home))).node_id() or "")
        except Exception:
            node_id = ""
        if node_id:
            return "云端未接通 · 节点已注册但未绑定账号"
        return "云端未接通 · 本机尚未注册节点"

    def _cloud_call(self, method: str, *args: Any, **kwargs: Any) -> Any:
        cloud = self._ensure_cloud()
        if cloud is None:
            raise ProviderError(self._no_cloud_reason(), hint="完成节点绑定后重试")
        # 本轮刷新里若已经确认「连不上云端」，剩下的域直接沿用同一个原因（不再各等一次超时）
        if self._offline_reason:
            raise ProviderError(self._offline_reason, hint="网络恢复后点「刷新」重试")
        handler = getattr(cloud, method, None)

        if handler is None:
            # F29（2026-11-24 真机）：原来把方法名（model_catalog / binding …）直接打到
            # 客户屏幕上，还带「未接线」这种工程词。客户只需要知道「没开通、不是你的问题」。
            # 方法名只进日志（便于我们定位）。
            try:
                from ..logging_setup import event as _event
                _event("desktop.cloud_call.missing", method=str(method))
            except Exception:
                pass
            raise ProviderError("这项数据平台还没开通 —— 不是你的配置问题",
                                hint="本页其它块照常可用；平台开通后点「刷新」自动恢复")
        try:
            return handler(*args, **kwargs)
        except ProviderError as exc:
            if exc.reason.startswith("云端连不上"):
                self._offline_reason = exc.reason      # 网络层失败：本轮不再逐域重试
            raise                       # 已经带可读原因（401 / 服务端降级 / 未上线）
        except Exception as exc:
            raise ProviderError("云端请求失败（" + type(exc).__name__ + "）") from None

    def local_receipt(self, receipt_id: str) -> Mapping[str, Any] | None:
        """本机密封缓存里的同一条收据（校验时与云端逐字段比对）；读不到抛可读原因。"""
        from ..config import Paths
        from ..outbox import SealedReceiptBuffer
        from ..secure import CredentialStore

        try:
            store = self._store()
            key = CredentialStore(Paths(str(self._home))).buffer_key()
            return SealedReceiptBuffer(store, key).get(receipt_id)
        except Exception as exc:
            raise ProviderError("本机收据不可读（" + type(exc).__name__ + "）") from None

    def provider_signing_key_info(self) -> tuple[bytes | None, str]:
        """供方验签密钥（只读）：``node``=注册下发 signing_secret；``local``=旧随机密钥。"""
        from ..config import Paths
        from ..secure import CredentialStore

        return CredentialStore(Paths(str(self._home))).provider_signing_key_info()

    def cloud_receipt(self, receipt_id: str) -> Mapping[str, Any]:
        """拉云端单条收据（校验用）；失败抛 ``ProviderError``（视图显示暂不可用）。"""
        return self._cloud_call("receipt", receipt_id)

    def submit_payout_address(self, address: str, label: str = "") -> Mapping[str, Any]:
        """把 USDT 收款地址提交到云端（**本层唯一的写操作**，owner 方案 B）。

        与读路径彻底分开：不在 :meth:`snapshot` 里、不被 ``_safe`` 吞异常、
        **只在 worker 线程调用**（`desktop/app.py` 的 ``_ensure_payout_worker``），
        失败抛 :class:`ProviderError`（带可执行 hint）由控制器转成 toast。
        """
        return self._cloud_call("submit_payout_address", address, label)

    def _cloud_pages(self, kind: str, method: str) -> dict[str, Any]:
        """按 ``page.next_cursor`` 取全量（客户端负责翻页上限）；无 ``fetch`` 的桩只取单页。"""
        cloud = self._ensure_cloud()
        if cloud is None:
            raise ProviderError(self._no_cloud_reason(), hint="完成节点绑定后重试")
        if self._offline_reason:
            raise ProviderError(self._offline_reason, hint="网络恢复后点「刷新」重试")
        fetch = getattr(cloud, "fetch", None)

        if callable(fetch):
            try:
                payload = fetch(kind)
            except ProviderError as exc:
                if exc.reason.startswith("云端连不上"):
                    self._offline_reason = exc.reason
                raise
            rows = payload.get("items") if isinstance(payload, Mapping) else payload
            return {"rows": [row for row in (rows or []) if isinstance(row, Mapping)],
                    "next_cursor": payload.get("next_cursor") if isinstance(payload, Mapping) else None,
                    "truncated": bool(payload.get("truncated")) if isinstance(payload, Mapping) else False,
                    "page_error": str((payload.get("page_error") if isinstance(payload, Mapping)
                                       else "") or "")}
        payload = self._cloud_call(method)
        rows = _as_rows(payload)
        cursor = None
        if isinstance(payload, Mapping):
            page = payload.get("page") if isinstance(payload.get("page"), Mapping) else payload
            cursor = page.get("next_cursor") if isinstance(page, Mapping) else None
        return {"rows": rows, "next_cursor": cursor, "truncated": False}

    def _local_models(self) -> list[dict[str, Any]]:
        try:
            payload = self._runner(["model-sync", "status"])
        except ProviderError as exc:
            self.notes.append("本地模型清单不可用：" + exc.reason)
            return []
        rows = payload.get("applied") or payload.get("models") or []
        return [row for row in rows if isinstance(row, Mapping)]

    def _models(self) -> Mapping[str, Any]:
        catalog_rows: list[dict[str, Any]] = []
        error: Unavailable | None = None
        try:
            catalog = self._cloud_call("model_catalog")
        except ProviderError as exc:
            error = Unavailable(exc.reason, exc.hint, auth_required=exc.auth_required)
        else:
            for row in _as_rows(catalog):
                catalog_rows.append({
                    "id": str(row.get("id") or row.get("model") or ""),
                    "context": row.get("context") or row.get("context_length"),
                    "offered": bool(row.get("offerable", True)),
                    "reason": str(row.get("incompatible_reason") or ""),
                })
        local = [{"id": str(row.get("model") or row.get("id") or ""),
                  "state": str(row.get("state") or row.get("status") or "")} for row in self._local_models()]
        try:
            probe = self._probe_section()
        except Exception as exc:                    # 库没初始化：探针块如实不可用
            probe = {"rows": [], "unavailable": "探针结论读不到（" + type(exc).__name__
                     + "：" + str(exc)[:60] + "）", "note": ""}
        if not catalog_rows and not local and not probe["rows"]:
            raise ProviderError(error.reason if error else "模型目录为空",
                                hint=error.hint if error else DATA_SOURCE_HINT)
        return {"catalog": catalog_rows, "local": local,
                "online": error is None,
                "probe": probe,
                "note": "" if error is None else error.text}

    @staticmethod
    def _probe_rows(manager: Any, moment: Any) -> list[dict[str, Any]]:
        """``probe_details()`` × 上游清单 → 页面行（补 ``upstream_id`` / ``base_url``）。

        单独拆出来是为了能脱离 sqlite 测「投影不做二次判定」：这里**只搬运**，
        ``announceable`` / ``fresh`` / ``inference_ok`` 等一律原样透传。
        """
        rows: list[dict[str, Any]] = []
        for record in manager.list():
            for detail in manager.probe_details(record.id, now=moment):
                rows.append(dict(detail, upstream_id=record.id, base_url=record.base_url,
                                 protocol=record.protocol,
                                 upstream_state=record.state,
                                 upstream_enabled=bool(record.enabled)))
        return rows

    def _probe_section(self) -> Mapping[str, Any]:
        """「模型与探针」的数据域：**纯投影** ``UpstreamManager.probe_details()``。

        E8 的结论是「探针明细已经在本机，只是没有 UI」——这里一行代码都不重算门控，
        直接把 ``inference_ok / stream_ok / usage_ok / probe_error_class / probe_age_s /
        fresh / announceable`` 摊平，并补上 ``upstream_id`` 与 ``base_url``（``probe_details``
        只有模型维度，页面要按上游分组，也才能说清「哪个 Key 的哪个模型不行」）。

        两个新鲜窗口都带上（E16）：``PROBE_FRESH_S`` 管容量公告、
        ``PROBE_FRESH_AFTER_S`` 管报价——页脚那句解释的数字只能来自 facts
        （CHG-20261121-PROBE-DAILY 起是 25 h / 24 h55m，**别在这里写死数字**）。
        """
        from .. import facts as facts_mod
        from ..config import Paths
        from ..secure import CredentialStore
        from ..upstream import UpstreamManager
        from ..util import utcnow

        store = self._store()
        manager = UpstreamManager(store, CredentialStore(Paths(str(self._home))))
        rows = self._probe_rows(manager, utcnow())
        return {"rows": rows,
                "periodic_s": facts_mod.PROBE_PERIODIC_DEFAULT_S,
                "fresh_window_s": facts_mod.PROBE_FRESH_S,
                "quote_window_s": facts_mod.PROBE_FRESH_AFTER_S,
                "note": ""}

    def _tasks(self) -> Mapping[str, Any]:
        status = self._safe("status", self._status)
        inflight = status.get("inflight") if isinstance(status, Mapping) else None
        rows = [row for row in inflight if isinstance(row, Mapping)] if isinstance(inflight, list) else []
        try:
            pages = self._cloud_pages("tasks", "list_tasks")
        except ProviderError as exc:
            if not rows:
                raise ProviderError(exc.reason, hint="本地也没有在途任务；有任务时再刷新") from None
            return {"rows": rows, "origin": "local",
                    "note": "云端任务列表暂不可用：" + exc.reason}
        note = _more_note(pages)
        return {"rows": pages["rows"], "origin": "cloud", "note": note,
                "next_cursor": pages["next_cursor"]}

    #: 收据页本机缓存 TTL（秒）：60 s 内重复刷新不再打云端（CHG-20261219-02 §17.5 / #9）
    RECEIPTS_CACHE_TTL_S = 60

    def invalidate_receipts_cache(self) -> None:
        """「刷新（强制重拉）」：清掉收据 60 s 缓存，下一次取数真的重新请求云端。"""
        self._receipts_cache = None

    def _receipts_cache_enabled(self) -> bool:
        """跟 ``client.snapshot_cache`` 同一开关：关掉 → 每次刷新都实时取数（旧行为）。"""
        try:
            from . import client_flags
            return bool(client_flags.enabled(client_flags.CACHE_FLAG))
        except Exception:
            return False

    def _receipts(self) -> Mapping[str, Any]:
        cached = getattr(self, "_receipts_cache", None)
        cache_on = self._receipts_cache_enabled()
        if cache_on and cached is not None:
            age = float(self._clock()) - float(cached.get("at") or 0.0)
            if 0 <= age < self.RECEIPTS_CACHE_TTL_S:
                payload = dict(cached.get("payload") or {})
                payload["cache"] = {"fetched_at": cached.get("fetched_at") or "",
                                    "age_s": int(age),
                                    "ttl_s": self.RECEIPTS_CACHE_TTL_S, "cached": True}
                return payload
        rows: list[dict[str, Any]] = []
        origin = "local"
        note = ""
        next_cursor = None
        cloud_error: ProviderError | None = None
        try:
            pages = self._cloud_pages("receipts", "list_receipts")
        except ProviderError as exc:
            cloud_error = exc
            note = "云端收据暂不可用：" + exc.reason
            # 设计 09「超时/离线：读上次缓存 + 黄条」：TTL 已过的旧缓存也要拿来顶一下
            # （比只剩本机行更接近真实账单），并在 cache 上标 stale + 原因 → 视图出黄条。
            stale = getattr(self, "_receipts_cache", None)
            stale_payload = (stale or {}).get("payload") if isinstance(stale, Mapping) else None
            if cache_on and isinstance(stale_payload, Mapping) and stale_payload.get("rows"):
                payload = dict(stale_payload)
                payload["note"] = note
                try:
                    age_s = max(0, int(float(self._clock()) - float(stale.get("at") or 0.0)))
                except (TypeError, ValueError):
                    age_s = 0
                payload["cache"] = {"fetched_at": stale.get("fetched_at") or "",
                                    "age_s": age_s, "ttl_s": self.RECEIPTS_CACHE_TTL_S,
                                    "cached": True, "stale": True,
                                    "reason": str(exc.reason or "")}
                return payload
        else:
            rows, origin, next_cursor = pages["rows"], "cloud", pages["next_cursor"]
            note = _more_note(pages)
        local_rows, local_note, local_ok = self._local_receipts()
        if not rows:
            if origin == "local":
                rows = local_rows
            elif local_rows:
                rows = local_rows
                origin = "local"
        if rows and origin == "cloud":
            # 云端受理结果 ≠ 本机校验结论：逐条看本机有没有副本、对不对得上
            own = {str(row.get("receipt_id") or ""): row for row in local_rows}
            for row in rows:
                row.setdefault("local_check", _receipt_local_check(
                    row, own.get(str(row.get("receipt_id") or ""))))
        elif rows:
            # 行本来就来自本机（云端不可用回退）：没有云端受理记录可比对，
            # 不能说「一致/已验证」；如实标 local_only，由视图写「仅本机」。
            for row in rows:
                row["local_check"] = "local_only" if origin == "local" else "no_local"
        if not rows and not local_ok:
            # 两边都读不到：不能说「0 张」，那是把缺数据说成零
            raise ProviderError("；".join(filter(None, (note, local_note))),
                                hint="daemon 起来后再刷新；云端收据需要登录节点")
        if not rows and cloud_error is not None:
            # 云端取不到、本地也没有：如实说「暂不可用（原因）」，不是「还没有收据」
            raise ProviderError(cloud_error.reason, hint=cloud_error.hint)
        if not rows and not note:
            note = "还没有收据"
        if local_note and not rows:
            # 「还没有收据」+「本机库没初始化」不是两件事，别读成两条警告
            note = local_note if note == "还没有收据" else "；".join((note, local_note))
        payload = {"rows": rows, "origin": origin, "note": note, "next_cursor": next_cursor}
        fetched_at = time.strftime("%H:%M", time.localtime(float(self._clock())))
        payload["cache"] = {"fetched_at": fetched_at, "age_s": 0,
                            "ttl_s": self.RECEIPTS_CACHE_TTL_S, "cached": False}
        if cache_on:
            self._receipts_cache = {
                "at": float(self._clock()), "fetched_at": fetched_at,
                "payload": {key: value for key, value in payload.items() if key != "cache"}}
        return payload

    def _local_receipts(self) -> tuple[list[dict[str, Any]], str, bool]:
        """本机密封收据（解密后的明文行）；返回 ``(rows, 提示, 是否可读)``。"""
        try:
            store = self._store()
        except StoreNotInitializedError:
            # 本机还没跑过 daemon：这是「本机没有收据」，不是错误
            return [], "本机收据库尚未初始化（daemon 未启动过）", True
        except Exception as exc:
            return [], "本地收据不可读（" + type(exc).__name__ + "）", False
        try:
            from ..config import Paths
            from ..outbox import SealedReceiptBuffer
            from ..secure import CredentialStore

            buffer = SealedReceiptBuffer(store, CredentialStore(Paths(str(self._home))).buffer_key())
            rows: list[dict[str, Any]] = []
            recent = getattr(store, "recent_receipts", None)
            items = (recent(limit=200) if callable(recent)
                     else store.receipts(limit=200))
            for item in items:
                receipt_id = str(getattr(item, "receipt_id", "") or "")
                try:
                    decoded = buffer.decode(item.sealed) if receipt_id else None
                except Exception:                    # 单条解不开只影响这一条，别整库判死
                    decoded = None
                if isinstance(decoded, Mapping):
                    row = dict(decoded)
                    row.setdefault("buffered_at", str(getattr(item, "buffered_at", "") or ""))
                    row.setdefault("created_at", row["buffered_at"])
                    rows.append(row)
                else:
                    # 有密封行但解不开（密钥换了 / 数据坏了）：标成 sealed_only，
                    # 由比对逻辑说「本机不可读」，而不是假装「本机没有副本」。
                    rows.append({"receipt_id": receipt_id,
                                 "buffered_at": str(getattr(item, "buffered_at", "") or ""),
                                 "_sealed_only": True})
            return rows, "", True
        except Exception as exc:
            return [], "本地收据不可读（" + type(exc).__name__ + "）", False

    def _earnings(self) -> Mapping[str, Any]:
        status = self._safe("status", self._status)
        data = status if isinstance(status, Mapping) else {}
        balance = data.get("balance")
        today = data.get("today_earnings")
        try:
            payload = self._cloud_call("earnings")
        except ProviderError as exc:
            if balance is None and today is None:
                raise ProviderError(exc.reason, hint="完成后台结算并登录节点后重试") from None
            return {"balance": balance, "today": today, "currency": "USDT",
                    "pending": None, "settled": None, "payouts": [],
                    "online": False, "note": "结算明细暂不可用：" + exc.reason}
        rows = payload if isinstance(payload, Mapping) else {}
        balance_text, balance_note = None, ""
        try:
            balance = self._cloud_call("node_balance")
        except ProviderError as exc:
            balance_note = exc.reason            # 未绑定/取不到都如实说，不写 0
        else:
            balance_text = (balance or {}).get("balance")
            balance_note = str((balance or {}).get("note") or "")
        # 客户端已把 *_minor（micro-USD）归一化成「至少 2 位、最多 6 位」文本；
        # 这里只补「本地 status 有、云端没有」的字段（例如余额额度），不反向覆盖云端值。
        def pick(key: str, fallback: Any) -> Any:
            value = rows.get(key)
            return fallback if value is None else value

        return {"balance": balance_text, "balance_note": balance_note,
                "today": pick("today", today),
                "currency": str(rows.get("currency") or "USDT"),
                "pending": rows.get("pending"), "settled": rows.get("settled"),
                "corrected": rows.get("corrected"),
                "settled_minor": rows.get("settled_minor"),
                "pending_minor": rows.get("pending_minor"),
                "next_settlement_at": rows.get("next_settlement_at"),
                "payouts": [row for row in (rows.get("payouts") or []) if isinstance(row, Mapping)],
                "online": True, "note": str(rows.get("note") or "")}

    def _agent(self) -> Mapping[str, Any]:
        config = self._access.load()
        return {
            "upstream": {"openai": config.openai_base_url,
                         "anthropic": config.anthropic_base_url},
            "downlink": {"url": config.agent_downlink_url,
                         "token": mask_secret(config.scoped_token)},
            "note": "下行令牌只读展示；轮换请到服务端控制台。",
        }

    def _upstream_capacity_detail(self) -> dict[str, Mapping[str, Any]]:
        """逐上游的「模型数 / 已验证模型数 / 最大 QPS」——与公告同一套门控。

        口径说明（避免两处公式漂移）：

        * 「已验证」= :meth:`UpstreamManager.announceable_models` 的口径（模型级 L2 通过 +
          结论新鲜 + 模型与上游都启用 + 上游不是 ``rejected``）；
        * 「最大 QPS」= ``announce_capacity`` 分摊出来的**同一个** per-model 值 × 该上游的
          已验证模型数 —— per-model 值直接读 ``announce_capacity`` 的结果，不在这里重算。

        返回的行是本机库里的**全部**上游（含停用），这才是「我接入了哪些」的权威清单：
        状态子进程偶尔只回 ``state`` 而不带 ``upstreams``（daemon 没起时就是如此），
        只信它会把已有上游显示成「0 条」。
        """
        from ..config import Paths
        from ..secure import CredentialStore
        from ..upstream import UpstreamManager
        from ..util import utcnow

        store = self._store()
        manager = UpstreamManager(store, CredentialStore(Paths(str(self._home))))
        moment = utcnow()
        live = {(record.id, entry.id) for record, entry in manager.announceable_models(moment)}
        entries = manager.announce_capacity(store.profile(), now=moment)
        per_model = max([float(entry.get("max_qps") or 0.0) for entry in entries], default=0.0)
        detail: dict[str, Mapping[str, Any]] = {}
        for record in manager.list():
            approved = [model for model in record.model_ids() if (record.id, model) in live]
            detail[record.id] = {"access_type": record.access_type,
                                 "state": record.state,
                                 "enabled": bool(record.enabled),
                                 "upstream_kind": record.upstream_kind,
                                 "model_count": len(record.models),
                                 "verified_models": len(approved),
                                 "max_qps": round(per_model * len(approved), 2),
                                 "last_probe_at": record.last_probe_at,
                                 "base_url": record.base_url,
                                 "protocol": record.protocol,
                                 # RC14 I：逐模型底价的「行」= 上游申报过的模型（含停用）
                                 "models": _model_rows(record, live)}
        return detail

    def _token_plan_section(self) -> Mapping[str, Any]:
        """「共享 Token Plan」的聚合数据域（**只读，且只用既有取数路径**）。

        来源只有两处，都不新造接口：

        * ``djb status --json``（与状态栏同一条只读子进程）：``profile.limits``（每日/并发上限）、
          ``limits``（日/周/月窗口的 used/limit）、``upstreams``（申报过的上游）、``node``；
        * 本机状态库 + :class:`UpstreamManager`（与公告同源）：每条上游的已验证模型数 / 最大 QPS。

        降级口径：daemon 没跑（status 取不到）但本机库可读时，只给上游清单并如实说明
        「预算/在线状态读不到」；两边都读不到才整域「暂不可用」——绝不把缺数据说成 0 条上游。
        """
        from .. import facts as facts_mod

        status = self._safe("status", self._status)
        info: Mapping[str, Any] = status if isinstance(status, Mapping) else {}
        profile = info.get("profile") if isinstance(info.get("profile"), Mapping) else {}
        limits = profile.get("limits") if isinstance(profile.get("limits"), Mapping) else {}
        node = info.get("node") if isinstance(info.get("node"), Mapping) else {}
        usage = [row for row in (info.get("limits") or []) if isinstance(row, Mapping)]
        base_rows = [row for row in (info.get("upstreams") or []) if isinstance(row, Mapping)]
        detail: dict[str, Mapping[str, Any]] = {}
        store_error = ""
        try:
            detail = self._upstream_capacity_detail()
        except Exception as exc:                    # 库没初始化 / 版本不符：页面照样能开
            store_error = type(exc).__name__
        if isinstance(status, Unavailable):
            if not detail:
                raise ProviderError(status.reason, hint=status.hint)
            note = ("daemon 状态暂不可用（" + status.reason
                    + "）：在线状态与预算读不到，上游清单来自本机库。")
        elif store_error:
            note = ("上游明细暂不可用（" + store_error + "）：只显示申报记录，"
                    "已验证模型数与 QPS 缺省。")
        else:
            note = ""
        rows: list[dict[str, Any]] = []
        if detail:
            # 库里有清单 → 以库为准（状态子进程可能压根没带 upstreams 字段）
            for identifier, item in detail.items():
                rows.append(dict(item, id=identifier))
        else:
            for row in base_rows:
                rows.append({"id": str(row.get("id") or ""),
                             "access_type": str(row.get("access_type") or ""),
                             "state": str(row.get("state") or ""),
                             "enabled": bool(row.get("enabled", True)),
                             "upstream_kind": row.get("upstream_kind"),
                             # 状态里只给「申报了几个模型」；库里才有「已验证几个」
                             "model_count": row.get("models"),
                             "verified_models": None, "max_qps": None,
                             "last_probe_at": None})
        # CR-20261119-CLIENT-TOKENPLAN-NOOP F5：第 1 步回显**已保存**的那条接入。
        # 只回显请求地址与协议（配置里本来就能读）；密钥永不回显，只报「本机已存」。
        # 多于一条上游时不猜（留空 + 客户自己选），避免把 A 家的地址贴到 B 家的行上。
        saved = [item for item in detail.values() if str(item.get("base_url") or "")]
        saved_base = str(saved[0].get("base_url") or "") if len(saved) == 1 else ""
        saved_protocol = str(saved[0].get("protocol") or "") if len(saved) == 1 else ""
        return {"upstreams": rows, "limits": dict(limits), "usage": usage,
                "preset": str(profile.get("preset") or ""),
                "node": {"node_id": node.get("node_id"), "bound": node.get("bound")},
                "models": self._bid_models(detail),
                "bids": self._bids_block(),
                # 第 1 步的输入初值：协议默认 openai-chat（与 facts 一致）；链接回显已保存的
                # 那条（没有就留空），密钥输入框永不预填（空 = 不改），只报「本机是否已存」。
                "protocol": saved_protocol or facts_mod.DEFAULT_UPSTREAM_PROTOCOL,
                "base_url": saved_base,
                # 旧实现只看 ``status`` 里的行（它没有 protocol 字段）→ 存了也永远显示「未保存」
                "secret_seen": "本机已存（不显示）" if any(
                    item.get("protocol") for item in detail.values()) else "未保存",
                "discover_note": "",
                "note": note}

    # ── RC14 I/J：一 Key 多模型 + 逐模型底价（**只读投影**，写入在 controller）
    @staticmethod
    def _bid_models(detail: Mapping[str, Mapping[str, Any]]
                    ) -> list[dict[str, Any]]:
        """页面的「模型」清单：每个上游的已申报模型（含 canonical / enabled）。

        ``detail`` 来自 :meth:`_upstream_capacity_detail`；没有明细就给空数组——
        页面据此说「还没有上游」，绝不编造模型。
        """
        rows: list[dict[str, Any]] = []
        for upstream_id, item in (detail or {}).items():
            for model in item.get("models") or []:
                if not isinstance(model, Mapping):
                    continue
                rows.append({"model": str(model.get("model") or ""),
                             "upstream_id": str(upstream_id),
                             "canonical": model.get("canonical"),
                             "enabled": bool(model.get("enabled", True)),
                             "announceable": model.get("announceable"),
                             "probe_error_class": model.get("probe_error_class")})
        return [row for row in rows if row["model"]]

    def _bids_block(self) -> Mapping[str, Any]:
        """本地底价账本 + 上报闸门 + 云端覆盖（云端没开通就如实说「待云端开通」）。"""
        from .. import bids as bids_mod
        from .. import facts as facts_mod
        from ..config import Paths, feature_flag, load_config
        block: dict[str, Any] = {"rows": {}, "report_blocker": "", "cloud": None,
                                 "flag": facts_mod.UPSTREAM_BID_FLAG,
                                 "unit": "USD / 百万 token"}
        try:
            book = bids_mod.BidBook(self._store())
            block["rows"] = book.load()
            # v2：三价单独给一份，UI 用它渲染三列；旧 rows 保持 v1 形状（兼容旧调用方）
            block["vectors"] = book.load_vectors()
            try:
                include_vectors = bool(feature_flag(
                    load_config(Paths(str(self._home))), facts_mod.PRICE_VECTOR_FLAG))
            except Exception:
                include_vectors = False
            payload = book.report_payload(include_vectors=include_vectors)
            block["preview"] = payload
        except Exception as exc:            # 库坏了：底价区降级，不影响整页
            block["unavailable"] = "本地底价读不到（" + type(exc).__name__ + "）"
            # 2026-11-20 真机：界面上只看到「未设价」，账本里明明有价 —— 就是因为
            # 这里把异常吞成空 dict，界面上没有任何痕迹。事件里留下类型和首行原因，
            # 视图再把 unavailable 显示出来，两处一起定位。
            try:
                from ..logging_setup import event as _event
                _event("desktop.bids.unavailable", error=type(exc).__name__,
                       detail=str(exc).splitlines()[0][:160] if str(exc) else "")
            except Exception:
                pass
            block["preview"] = {"models": [], "reason": "unavailable"}
            return block
        try:
            config = load_config(Paths(str(self._home)))
            block["report_blocker"] = bids_mod.report_blocker(config)
            block["flag_on"] = bids_mod.report_enabled(config)
        except Exception as exc:            # 配置读不到：底价仍在本机；报错要带类型，不能再被吞成假结论
            detail = str(exc).splitlines()[0][:160] if str(exc) else ""
            block["report_blocker"] = ("本机配置读不到（" + type(exc).__name__
                                       + "）：无法确认网关地址（底价只保存在本机，未上报）")
            block["config_error"] = type(exc).__name__
            block["flag_on"] = False
            try:
                from ..logging_setup import event as _event
                _event("desktop.bids.config_unavailable", error=type(exc).__name__,
                       detail=detail)
            except Exception:
                pass
        # 云端覆盖 / 生效来源（CHG §2.3：node/pricing/suggested 的 source / fallback_from）
        # 云端未开通 → 不写「未知」了事，也不假装「未覆盖」；给「待云端开通」。
        suggested = self._pricing_source()
        if isinstance(suggested, Mapping):
            block["cloud"] = dict(suggested)
        return block

    def _pricing_source(self) -> Mapping[str, Any]:
        """``GET /node/pricing/suggested`` 的来源 + 逐模型建议价（只读本机缓存）。

        S3 起 daemon 会把云端 payload 落到 ``rc14/suggested_prices``；桌面**不发请求**。
        没缓存 = pending（待云端开通）；缓存 state=empty = 云端暂无已发布建议价。
        """
        try:
            store = self._store()
            cached = store.get_kv("rc14/pricing_source")
            prices = store.get_kv("rc14/suggested_prices")
        except Exception:
            cached, prices = None, None
        models = []
        if isinstance(prices, Mapping) and isinstance(prices.get("models"), list):
            models = [row for row in prices["models"] if isinstance(row, Mapping)]
        if isinstance(cached, Mapping) and cached.get("source"):
            state = str(cached.get("state") or "ok")
            result = {"state": state, "source": str(cached.get("source")),
                      "fallback_from": cached.get("fallback_from"),
                      "expires_at": cached.get("expires_at"), "models": models}
            if state == "empty":
                result["text"] = "云端暂无已发布建议价"
            return result
        return {"state": "pending", "text": "待云端开通", "models": []}

    def bids_store(self) -> Any:
        """底价账本用的 store（给 controller 的 ``BidBook``；坏库让调用方自己降级）。"""
        return self._store()

    def discover_upstream_models(self, base_url: str, protocol: str, secret: str
                                 ) -> Mapping[str, Any]:
        """``GET {base}/models`` 拉清单（RC14 I/J 第 2 步），**不写盘**。

        复用 :func:`djb_node.relay.discover_models` 与 ``parse_models_payload``（解耦
        relay 开关：这里只是发现，不落 relay 配置）。网络调用只允许在 worker 线程发生，
        所以本方法由 controller 的 ``discover_via`` 钩子调用，Tk 主线程不碰。

        失败一律**返回**结果（不抛）：401/403 → ``unauthorized``；404 → ``no_models_api``；
        非 JSON/缺 data → ``invalid_payload``；网络 → ``unreachable``。
        """
        from .. import facts as facts_mod
        from .. import relay as relay_mod
        from .. import upstream as upstream_mod

        base = str(base_url or "").strip().rstrip("/")
        if not base:
            raise ProviderError("上游端点不能为空", hint="填到 /v1 就行，例如 https://api.openai.com/v1")
        proto = str(protocol or facts_mod.DEFAULT_UPSTREAM_PROTOCOL).strip()
        if proto not in facts_mod.UPSTREAM_PROTOCOLS:
            raise ProviderError("协议只能是 " + " / ".join(facts_mod.UPSTREAM_PROTOCOLS),
                                hint="下拉里选一个（openai-chat / anthropic-messages）")
        profile = relay_mod.RelayProfile(upstream_id="discover", base_url=base)
        result = relay_mod.discover_models(profile, str(secret or "").strip() or None)
        rows = [{"model": item.upstream_model_id,
                 "canonical": item.canonical,
                 "state": item.state,
                 "candidates": list(item.candidates)}
                for item in result.models]
        note = _DISCOVER_NOTE.get(str(result.error_class or ""), "")
        if result.error_class == "unreachable":
            # 2026-12-17 真人测试：只说「连不上这个链接」无法定位是域名拼错、证书
            # 还是超时。带上目标 host 与底层原因（不泄露 URL 路径/密钥）。
            from urllib.parse import urlparse

            host = urlparse(base).hostname or ""
            detail = dict(getattr(result, "detail", {}) or {})
            why = []
            if detail.get("verify_failed"):
                why.append("证书校验失败")
            elif detail.get("exc_type"):
                why.append(str(detail.get("exc_type")))
                if detail.get("exc_msg"):
                    why.append(str(detail.get("exc_msg"))[:80])
            if host:
                note += "（目标域名 " + host + ("；" + "：".join(why) if why else "") + "）"
        if result.error_class is None and not rows:
            note = "上游返回 0 个模型：检查这个 Key 的权限，或改用「手动填模型」。"
        return {"base_url": base, "protocol": proto,
                "models": rows,
                "rejected": [dict(item) for item in result.rejected],
                "error_class": result.error_class,
                "detail": dict(getattr(result, "detail", {}) or {}),
                "http_status": result.http_status,
                "latency_ms": result.latency_ms,
                "mapped": sum(1 for row in rows if row["state"] == "mapped"),
                "total": len(rows),
                "note": note}

    def _resolve_node_id(self, config: AccessConfig) -> tuple[str, str]:
        """节点标识的三级回退：``access.json`` → 本机凭据 → 状态库 ``kv("node")``。

        为什么需要回退：注册只写凭据（``secure.py`` 的 ``CredentialStore.set_node``）和
        状态库（``daemon.py`` 的 ``store.set_kv("node", …)``），**不写** ``access.json``；
        而接入配置页历史上只读 ``AccessConfig.node_id``（手填字段）→ 注册成功的机器上
        GUI 永远显示「—」，客户拿不到网页端绑定要填的节点 ID。

        返回 ``(node_id, source)``；``source`` ∈ ``{"config","credentials","store",""}``，
        供视图区分「用户手填（可编辑）」与「服务端下发（只读）」。
        任何一级读不到都只是往下走，绝不抛栈（页面必须能打开）。
        """
        if config.node_id:
            return str(config.node_id), "config"
        try:
            from ..config import Paths
            from ..secure import CredentialStore
            stored = CredentialStore(Paths(str(self._home))).node_id()
        except Exception:                  # 凭据文件坏了 / 密钥环不可用：继续降级
            stored = None
        if stored:
            return str(stored), "credentials"
        try:
            node = self._store().get_kv("node")
        except Exception:                  # 没有 state.db / schema 未建：当没有
            node = None
        if isinstance(node, Mapping):
            value = str(node.get("node_id") or "")
            if value:
                return value, "store"
        return "", ""

    def _access_section(self) -> Mapping[str, Any]:
        config = self._access.load()
        binding: Mapping[str, Any] | None = None
        note = ""
        # 先解析节点 ID，再用**解析结果**查云端绑定状态：旧实现只拿 ``config.node_id``
        # （用户手填字段），而注册成功根本不写 access.json → 真机上一注册过就永远查不到，
        # 绑定卡恒为「暂不可用」。这是 S3 的第二个真 bug。
        resolved, source = self._resolve_node_id(config)
        if resolved:
            try:
                binding = self._cloud_call("binding", resolved)
            except ProviderError as exc:
                note = "云端绑定状态暂不可用：" + exc.reason
        # USDT 收款地址的**云端**状态（owner 2026-11-13 方案 B：客户端直接提交云端）。
        # 取数走既有 `_cloud_call`（同一套 401/网络降级口径），读不到就 ok=False，
        # 由视图说「暂时读不到云端状态」——绝不把读不到渲染成「已生效」。
        payout: dict[str, Any] = {"ok": False, "reason": "", "hint": "", "data": {},
                                  "can_submit": False, "disabled": False}
        try:
            cloud_row = self._cloud_call("payout_address")
        except ProviderError as exc:
            # 404/40401 是「平台还没开放」，不是故障：单独标出来，页面说清「未开放」而不是
            # 「读不到」——两者对客户的含义完全不同（后者会让人反复点重试）。
            payout.update({"ok": False, "reason": exc.reason, "hint": exc.hint,
                           "disabled": "未开放" in exc.reason})
        else:
            payout.update({"ok": True,
                           "data": dict(cloud_row) if isinstance(cloud_row, Mapping) else {}})
        # 「能不能提交」只看本机有没有节点凭据（纯本地读，不发请求）：没有就置灰说下一步；
        # 云端未开放时也置灰——省掉一次注定失败的往返，文案直接说等平台开启。
        payout["can_submit"] = (self._ensure_cloud() is not None
                                and not payout["disabled"])
        # 文件不存在 ≠ 通过校验：没保存过就说没保存过，避免「通过校验」误导
        saved = bool(getattr(self._access, "path", None)
                     and Path(self._access.path).exists())
        status = self._safe("status", self._status)
        info: Mapping[str, Any] = status if isinstance(status, Mapping) else {}
        return {"config": config.display(), "valid": _valid(config) if saved else None,
                "saved": saved, "binding": binding,
                # 只增字段：``config`` 投影保持原样（秘密仍掩码），供旧调用方无痛
                "node_id": resolved, "node_id_source": source,
                # 三级回退每一级的可观测结论 + 节点进程状态：空 ID 时客户能自己看出卡在哪
                "node_id_diag": self._node_id_diag(config, info, resolved),
                "daemon": self._daemon_diag(info),
                "payout": payout,
                "note": note, "path": str(self._access.path)}

    def _daemon_diag(self, info: Mapping[str, Any]) -> dict[str, Any]:
        """节点进程的可展示状态：没跑就说没跑 + **真因** + 下一步（不吞成空白）。

        真因优先取自举结果（``start_daemon`` 的 ``no-cli`` / ``timeout``）：``status``
        只知道「daemon 未运行」，不知道「同目录没有 djb-node.exe」。

        审计 P1-3：``stop()`` 会把 reason 清成 None，于是 retired / account_frozen 这类
        **云端终态**在停机后丢失，「重新注册这台机器」永远置灰（自锁）。这里在 stopped
        态回退读 ``last_reason``——**只认终态**，其余原因仍按「停了就是停了」展示。
        """
        running = bool(info.get("daemon_running"))
        reason = str(info.get("reason_label") or info.get("reason") or "")
        next_step = str(info.get("next_step") or "")
        code = str(info.get("reason") or "")
        # 停机态的终态回退（只加展示，不改状态机语义）；运行中永远以当前 reason 为准
        carried = (str(info.get("last_reason") or "")
                   if not running and not code else "")
        if carried in TERMINAL_REASONS:
            code = carried
            reason = (str(info.get("last_reason_label") or reason_label(carried))
                      + "（上次停机时的结论：本机进程停了，云端结论没变）")
            next_step = NEXT_STEP.get(carried) or next_step
        if not running:
            from ..bootstrap import daemon_reason_text
            boot_reason = str(self._boot.get("reason") or "")
            boot_log = str(self._boot.get("log") or "")
            # 终态比较具体（清退/冻结），不许被一句「启动超时」盖掉
            if boot_reason and boot_reason != "already-running" and not carried:
                text = daemon_reason_text(boot_reason, boot_log)
                if text:
                    reason = text
                    next_step = next_step or "按上面这句处理后点「刷新」"
            if not reason:
                reason = "节点进程没在跑，且没拿到原因（看 logs/djb.log）"
        return {"running": running,
                "state": str(info.get("state") or "unknown"),
                # reason 是**给人看**的标签（「已清退」），reason_code 是判据（"retired"）；
                # 界面要按原因分支时必须用 code，拿标签比对会永远不命中（真机踩过）。
                "reason": reason, "reason_code": code,
                "next_step": next_step}

    def _node_id_diag(self, config: AccessConfig, info: Mapping[str, Any],
                      resolved: str) -> list[dict[str, Any]]:
        """节点 ID 三级回退的**逐级结论**（ok / 原因 / 下一步）——排障时不用猜。

        顺序与 :meth:`_resolve_node_id` 一致：access.json（手填）→ 本机凭据（注册下发）
        → 状态库 ``kv("node")``。每一级都写明「读到了什么」或「为什么读不到」，
        并给出客户能自己执行的下一步（而不是只留一句「先启动一次」）。
        """
        levels: list[dict[str, Any]] = []
        manual = str(getattr(config, "node_id", "") or "")
        levels.append({"level": "access.json（手填）", "ok": bool(manual),
                       "reason": "" if manual else "接入配置里没有手填节点 ID（正常：注册不会写这里）",
                       "next_step": "" if manual else "不用管这一级，看下面两级"})
        credentials = info.get("credentials") if isinstance(info.get("credentials"), Mapping) else {}
        cred_node = str(credentials.get("node_id") or "") if credentials else ""
        if not credentials:
            # status 取不到（daemon 没跑 / CLI 失败）：自己读一次凭据文件
            try:
                from ..config import Paths
                from ..secure import CredentialStore
                cred_node = str(CredentialStore(Paths(str(self._home))).node_id() or "")
                cred_reason = "" if cred_node else "本机凭据里没有 node_id"
            except Exception as exc:
                cred_node = ""
                cred_reason = "本机凭据读不到（" + type(exc).__name__ + "）"
        elif cred_node:
            cred_reason = ""
        elif credentials.get("file_mode") == "0o0" or not credentials.get("client_key_set"):
            cred_reason = "从未成功注册（没有 client_key / node_id）"
        else:
            cred_reason = "凭据里没有 node_id 字段"
        levels.append({"level": "本机凭据（注册下发）", "ok": bool(cred_node),
                       "reason": cred_reason,
                       "next_step": "" if cred_node else
                       # 审计 P1-4：旧文案让客户点「启动节点」，可界面里**没有**这颗按钮
                       # （全仓 grep 只有文案）。改成两条都真能走的路：重开客户端会自动
                       # 拉起节点（bootstrap.start_daemon），装 CLI 的可在终端 djb start。
                       ("先让节点进程跑起来并完成注册：退出并重新打开客户端会自动启动节点；"
                        "或在终端 djb start；"
                        "仍失败看日志 logs/djb.log 里的注册报错")})
        store_node = ""
        store_reason = ""
        try:
            node = self._store().get_kv("node")
            if isinstance(node, Mapping):
                store_node = str(node.get("node_id") or "")
                store_reason = "" if store_node else "状态库有 node 记录但没有 node_id"
            else:
                store_reason = "状态库里没有 node 记录（注册未成功）"
        except Exception as exc:
            if type(exc).__name__ == "StoreNotInitializedError":
                store_reason = "本机状态库还没建（首次启动时会自动初始化）"
            else:
                store_reason = "状态库读不到（" + type(exc).__name__ + "）"
        levels.append({"level": "状态库 kv(node)", "ok": bool(store_node),
                       "reason": store_reason,
                       "next_step": "" if store_node else "与上一级同因：先完成注册"})
        if resolved:
            # 已经拿到值：只保留「哪一级给的」，理由不再重要（页面不显示噪音）
            for row in levels:
                if row["ok"]:
                    row["reason"] = "命中"
        return levels

    def _yield(self) -> Mapping[str, Any]:
        status = self._safe("status", self._status)
        data = status if isinstance(status, Mapping) else {}
        mode = "unknown"
        preset = ""
        try:
            store = self._store()
            stored = store.get_kv("yield_mode")
            if isinstance(stored, str) and stored:
                mode = stored
            # RC15-039 #17：档位 = ``djb limits --preset`` 写进本机配置的 ``profile.preset``
            # （旧「模式」卡读的是 kv 里的另一个键，跟切档不是一回事）。
            preset = str(getattr(store.profile(), "preset", "") or "")
        except Exception:
            pass
        # #10（0.7.8）：接单控制开关（client.tray.control.enabled，含到期强制关）。
        # 关/过期 → 界面给说明块（不是灰按钮）；求值失败按关闭处理（fail-closed）。
        control_on: bool | None = None
        try:
            from ..config import Paths, load_config
            from ..tray.actions import control_enabled
            control_on = bool(control_enabled(load_config(Paths(str(self._home)))))
        except Exception:
            try:
                from ..tray.actions import control_enabled
                control_on = bool(control_enabled(None))
            except Exception:
                control_on = None
        return {"state": data.get("state") or "unknown",
                "reason": data.get("reason"),
                "reason_label": data.get("reason_label"),
                "accepting": data.get("accepting"),
                "accepting_source": data.get("accepting_source"),
                "heartbeat_at": data.get("heartbeat_at"),
                "mode": mode,
                "preset": preset,
                "control_enabled": control_on,
                "yield_enabled": data.get("yield_enabled")}

    def _account(self) -> Mapping[str, Any]:
        config = self._access.load()
        profile: Mapping[str, Any] | None = None
        note = ""
        try:
            profile = self._cloud_call("profile")
        except ProviderError as exc:
            note = "账户资料暂不可用：" + exc.reason
        security = {}
        try:
            from ..secure import CredentialStore
            from ..config import Paths
            credentials = CredentialStore(Paths(str(self._home)))
            security = {"node_id": credentials.node_id() or config.node_id or None,
                        "storage": str(credentials.describe().get("storage") or "")}
        except Exception as exc:
            note = (note + "；" if note else "") + "本机凭据状态不可读（" + type(exc).__name__ + "）"
        if profile is None and not security:
            raise ProviderError("节点资料未接线", hint="登录后重试")
        return {"profile": profile, "security": security, "note": note,
                "update": self._update_detail()}

    def _update_detail(self) -> Mapping[str, Any]:
        """本机更新状态（版本 / 渠道 / 上次检查 / 上次结果）——**纯本地读**，不联网。

        读不到就 ``Unavailable``（附原因），界面显示「暂不可用（原因）」；
        **绝不写 0 / 「最新」冒充已知**（客户会以为「我刚检查过、是最新版」）。
        """
        try:
            getter = self._update_status
            if getter is None:
                from ..update import open_manager
                getter = lambda: open_manager(self._home).status()      # noqa: E731
            status = dict(getter() or {})
        except Exception as exc:                  # 未初始化 / 库读不了 / 配置坏了
            # 注意：**不**让整个账户页变成「暂不可用」（账户信息本身还在）；
            # 只把「更新」这一块标成不可用并写明原因，界面显示「暂不可用（原因）」。
            return {"unavailable": "更新状态不可读（" + type(exc).__name__ + "："
                                   + str(exc)[:60] + "）",
                    "hint": "运行 djb update --status 排查；不影响本机现有功能",
                    "current_version": None, "channel": None, "verify_state": "",
                    "checked_at": "", "next_version": "", "bucket": None,
                    "edition": "", "source_kind": "", "note": ""}
        # 2026-11-19 真机：account 版本卡写 0.3.15，而程序实际是 0.3.16。
        # 根因就在这里——``update.status()`` 已经给出 ``package_version``（实际在跑的程序版本）
        # 与 ``install_record_version``（安装记录），但本投影只搬了 ``current_version``，
        # 于是视图层拿不到 package_version，回落到安装记录（手工换包/升级后记录会滞后）。
        return {"current_version": status.get("current_version"),
                "package_version": status.get("package_version"),
                "install_record_version": status.get("install_record_version"),
                "channel": status.get("channel"), "verify_state": status.get("verify_state") or "",
                "checked_at": status.get("checked_at") or "",
                "next_version": status.get("next_version") or "",
                "bucket": status.get("bucket"), "edition": status.get("edition") or "",
                "source_kind": status.get("source_kind") or "", "note": ""}

    def _logs_section(self) -> Mapping[str, Any]:
        rows = self._logs.tail(limit=200)
        # ``total`` = 筛选**前**的行数（筛选在 controller 层叠加）：卡片要说清
        # 「3 行」是筛出来的还是本来就只有 3 行——旧实现只有「尾部 200 行」，看不出来。
        return {"rows": rows, "path": str(self._logs.path),
                "levels": list(LOG_LEVELS), "total": len(rows), "note": ""}


#: 「读取模型清单」失败时的可操作文案（RC14 I：每种失败都要说下一步）
_DISCOVER_NOTE: dict[str, str] = {
    "": "读到模型清单了：填「最低申报价」再点「保存这一行」。",
    "unauthorized": "密钥无效，或这个 Key 没有读模型列表的权限（401/403）。",
    "http_404": "这个链接没有 /models 接口（404），改用「手动填模型」。",
    "invalid_payload": "上游返回的不是标准模型清单（需要 data[].id）。",
    "unreachable": "连不上这个链接：检查域名、代理与网络后重试。",
}


def _model_rows(record: Any, live: set[tuple[str, str]]) -> list[dict[str, Any]]:
    """``record.models`` → 逐模型行（``model/canonical/enabled/announceable``）。

    ``announceable`` 直接来自调用方算好的 ``live`` 集合（与公告同一套门控），
    这里**不重算**：两处各算一遍必然漂移。
    """
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in getattr(record, "models", None) or ():
        if not isinstance(entry, Mapping):
            continue
        model = str(entry.get("id") or entry.get("model") or "").strip()
        if not model or model in seen:
            continue
        seen.add(model)
        rows.append({"model": model,
                     "canonical": entry.get("canonical"),
                     "enabled": bool(entry.get("enabled", True)),
                     "announceable": (record.id, model) in live})
    return rows


def _sig_prefix(receipt: Mapping[str, Any]) -> str:
    """本机供方签名摘要前 8 位（与云端掩码 ``hash`` 同一口径；形态 ``hmac-sha256:<hex>``）。"""
    signature = str(receipt.get("sig_provider") or receipt.get("hash") or "")
    digest = signature.rsplit(":", 1)[-1].strip().lower()
    return digest[:8] if len(digest) >= 8 else ""


def _hash_prefix(value: Any, size: int = 8) -> str:
    """云端 ``hash`` 是掩码过的（前 8 位 + …）；本机是全量，比较只能比前缀。"""
    text = str(value or "").strip().rstrip("…").strip().lower()
    return text[:size]


def _receipt_local_check(cloud: Mapping[str, Any], local: Mapping[str, Any] | None) -> str:
    """本机副本 vs 云端受理行：``match`` / ``mismatch`` / ``no_local`` / ``unreadable``。

    比的是**供方签名摘要前缀**（本机 ``sig_provider`` 的 digest vs 云端脱敏 ``hash``）；
    摘要读不到就退回比 task_id / tokens——但绝不能在没比到签名的情况下说「一致」。
    """
    if not local:
        return "no_local"
    if local.get("_sealed_only"):
        return "unreadable"
    mine_hash = _sig_prefix(local)
    theirs_hash = _hash_prefix(cloud.get("hash"))
    if mine_hash and theirs_hash:
        if mine_hash != theirs_hash:
            return "mismatch"
    elif theirs_hash and not mine_hash:
        # 本机没有可比对的签名摘要：不能说「一致」，只能说本机读不全
        return "unreadable"
    if str(local.get("task_id") or "") and str(cloud.get("task_id") or ""):
        if str(local.get("task_id")) != str(cloud.get("task_id")):
            return "mismatch"
    return "match"


def _more_note(pages: Mapping[str, Any]) -> str:
    """翻页没拉全就如实说：到上限、或云端直接拒了游标（两种原因别混成一句）。"""
    count = len(pages.get("rows") or [])
    if pages.get("page_error"):
        return ("已显示前 " + str(count) + " 条：云端拒绝了翻页游标（"
                + str(pages.get("page_error")) + "），后面的暂时拉不到")
    if pages.get("truncated") and pages.get("next_cursor"):
        return "已显示前 " + str(count) + " 条，还有更多（本轮未全部拉取）"
    return ""


def _valid(config: AccessConfig) -> bool:
    try:
        config.validate()
    except ValueError:
        return False
    return True


def _as_rows(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, Mapping):
        for key in ("items", "rows", "data", "models", "receipts", "tasks"):
            value = payload.get(key)
            if isinstance(value, list):
                return [row for row in value if isinstance(row, Mapping)]
        return []
    if isinstance(payload, (list, tuple)):
        return [row for row in payload if isinstance(row, Mapping)]
    return []


# ─────────────────────────────────────────────────────────────── 假实现
class NullDataSource:
    """全部不可用：验证「无网络 / 无 GPU / 无权限」时 UI 不抛栈、不空白。"""

    def __init__(self, reason: str = "测试注入：无数据源") -> None:
        self.reason = reason

    def snapshot(self, *, sections: Sequence[str] | None = None) -> Snapshot:
        wanted = tuple(sections) if sections else SECTIONS
        return Snapshot(sections={name: Unavailable(self.reason) for name in wanted},
                        fetched_at="", source="null")


class FakeDataSource:
    """测试注入：给定每个数据域的值；未给的域返回「暂不可用（测试未提供）」。"""

    def __init__(self, sections: Mapping[str, Any] | None = None, *,
                 fetched_at: str = "2026-11-01T12:00:00+0800", source: str = "fake") -> None:
        self._sections = dict(sections or {})
        self._fetched_at = fetched_at
        self._source = source
        self.calls = 0

    def snapshot(self, *, sections: Sequence[str] | None = None) -> Snapshot:
        self.calls += 1
        wanted = tuple(sections) if sections else SECTIONS
        collected: dict[str, Any] = {}
        for name in wanted:
            if name in self._sections:
                collected[name] = self._sections[name]
            else:
                collected[name] = Unavailable("测试未提供 " + name)
        return Snapshot(sections=collected, fetched_at=self._fetched_at, source=self._source)
