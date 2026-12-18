# SPDX-License-Identifier: Apache-2.0
"""窗口逻辑（**不含 Tk**）：视图切换、刷新、动作路由、草稿编辑、保存回读。

Tk 层（:mod:`djb_node.desktop.app`）只做三件事：把 :class:`View` 画出来、
把点击交回 :meth:`DesktopController.action`、把结果消息放进状态栏。因此无图形环境
也能跑全部逻辑测试（注入 :class:`~djb_node.desktop.datasource.FakeDataSource`）。

动作口径
========

* 能真做且能回读的才置为可用：刷新 / 跑分 / 复制 / 打开日志目录 / 保存接入配置 /
  暂停·恢复（走既有 ``tray.actions.apply_control`` 的确认 + 回读三重校验）。
* 云端还没有的接口（模型意向上报、收据校验、出款导出、2FA、登出）**不假装成功**：
  返回「暂不可用（原因）」并说明改动未上报。
* 保存类动作先校验、再落盘、再回读，最后询问 daemon 是否重载；重载不支持就如实说
  「重启 daemon 后生效」。
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field, replace
import time
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence

from .access import (RELOAD_DAEMON_DOWN, RELOAD_FAILED, RELOAD_OK, RELOAD_UNSUPPORTED,
                     AccessConfig, AccessService, FileAccessStore, SaveResult, mask_secret,
                     validate_address, validate_payout_address)
from .datasource import (LOG_LEVELS, SECTIONS, DataSource, LocalDataSource, ProviderError,
                         Snapshot, Unavailable, benchmark)
from .views import (BIND_RECOVER_FAILED_TEMPLATE, BIND_RECOVER_RETRY_LABEL,
                    BIND_RECOVER_SUCCESS_TEXT, BIND_RECOVER_WEB_LABEL,
                    BIND_RECOVERING_TEXT, REPORT_SKIP_TEXT, VIEW_KEYS, VIEW_TITLES,
                    YIELD_PRESET_BY_KEY, YIELD_PRESET_BY_LABEL, View,
                    _suggested_price_values, build_view, public_reason,
                    token_plan_recommended_step)
from .. import facts
from ..errors import UsageError

__all__ = ["ActionResult", "ControlOutcome", "DesktopController", "LocalControlChannel",
           "SUB_CONTROL", "SUB_RECEIPTS", "SUB_TASKS"]

#: 详情抽屉的数据域（点表格行时展示）
SUB_TASKS = "tasks"
SUB_RECEIPTS = "receipts"
SUB_CONTROL = "control"

# RC15-039 #32：状态条是键盘用户第一眼看到的一行，新加的 Tab 路径要在这里露面
# （↑↓/Home/End/Enter 是表格内的键，写在表格下面；Tab 是全窗的，写在这里）
DEFAULT_MESSAGE = ("就绪：F5 刷新 · Tab 走焦点 · PageUp/PageDown 翻页 · Ctrl+1…9 切换视图 · F11 最大化 · 关闭窗口不会停止 daemon")


@dataclass(frozen=True)
class ControlOutcome:
    """暂停/恢复的结果：``verified`` 只能是「回读确认过」的状态。"""

    verified: bool
    message: str
    state: str = "unknown"


@dataclass(frozen=True)
class ActionResult:
    """动作结果：``effect`` 让 Tk 层知道要不要复制文本 / 打开目录 / 切视图。"""

    message: str
    ok: bool = True
    effect: str = ""
    payload: str = ""
    #: 字段级错误（配置字段名 → 一句话）：渲染层写在字段下方并聚焦第一个（RC15-039 #1）。
    #: 默认空 = 没有字段错误（0.3.7 行为，只落状态栏）。只加不改。
    fields: Mapping[str, str] = field(default_factory=dict)


class ControlChannel(Protocol):
    """暂停/恢复通道（默认走 daemon 控制套接字；测试注入替身）。"""

    def control(self, action: str, confirm: Callable[[str], bool]) -> ControlOutcome:
        ...


class LocalControlChannel:
    """真实现：复用 :func:`djb_node.tray.actions.apply_control`（确认 + 前置检查 + 回读）。"""

    def __init__(self, home: str | os.PathLike | None = None, *,
                 config: Any | None = None) -> None:
        self._home = home
        self._config = config

    def control(self, action: str, confirm: Callable[[str], bool]) -> ControlOutcome:
        from ..daemon import ControlClient
        from ..config import Paths, load_config, resolve_home
        from ..tray.actions import apply_control, control_enabled
        from ..tray.model import TrayAction
        # home=None 时必须用 resolve_home()（Windows = %APPDATA%\DJB）：写死 ~/.djb 会连到
        # 不存在的控制口 → 暂停 / 继续永远「控制通道未接通」。
        paths = Paths(os.fspath(self._home)) if self._home else Paths(resolve_home())
        config = self._config if self._config is not None else load_config(paths)
        client = ControlClient(paths)
        tray_action = TrayAction.PAUSE if action == "pause" else TrayAction.RESUME
        result = apply_control(tray_action,
                               call=lambda payload, timeout=5.0: client.call(payload,
                                                                             timeout=timeout),
                               enabled=lambda: control_enabled(config),
                               confirm=confirm)
        return ControlOutcome(result.verified, result.message, result.state)


#: 绑定码一次性、10 分钟有效（``supply.BINDING_CODE_TTL_S``）。失败文案必须把
#: 「下一步做什么」写清楚：2026-11-18 客户报障时服务端确实回了「绑定码已过期」，
#: 但客户端只在状态条闪一行小字，客户看到的是「点 OK 没反应」。
BIND_CODE_HINT = "；绑定码一次性、10 分钟有效——请到网页端「节点」页重新生成后再粘贴"
_BIND_CODE_REASONS = ("binding_code_expired", "binding_code_mismatch", "40905", "过期", "失效")

#: R8-F6：一次性上报失败分类 → **下一步**（只按异常类型；不解析服务端文案）
_BID_REPORT_NEXT_STEP = {
    "auth": "节点密钥失效（可能已在网页端解绑）：到「账户与安全」重新绑定后再试",
    "forbidden": "云端拒绝（403）：节点可能未审核或被冻结，先看「账户与安全」的节点状态",
    "conflict": "云端状态冲突（409）：先刷新看云端现有报价，不要连续重试",
    "rate_limit": "云端限流（429）：等一两分钟再试，不要连续点击",
    "network": "网络/网关不通：检查网络与「接入配置」里的服务器地址后重试",
    "invalid": "参数被云端拒绝（400/422）：核对模型名、价格、TTL 是否符合云端口径",
    "verify": "协议校验失败：客户端版本可能过旧，先更新再试",
    "other": "未知失败：详情见日志（djb logs）",
}


def _minor_price_text(minor: Any) -> str:
    """整数分 → 人读的 USD/1M 价格（35 → ``0.35``；不经过 float）。"""
    from decimal import Decimal

    try:
        return format(Decimal(int(minor)) / 100, "f")
    except (ArithmeticError, TypeError, ValueError):
        return str(minor)


def _clock_text(value: Any) -> str:
    """ISO8601 / ``datetime`` → 本地 ``HH:MM``；解析不了返回空串（不猜）。"""
    from datetime import datetime

    if isinstance(value, datetime):
        moment = value
    else:
        text = str(value or "").strip()
        if not text:
            return ""
        try:
            moment = datetime.fromisoformat(
                text[:-1] + "+00:00" if text.endswith("Z") else text)
        except ValueError:
            return ""
    try:
        return moment.astimezone().strftime("%H:%M")
    except (OSError, ValueError):                      # pragma: no cover - 怪时区
        return ""


def _skip_reason_text(skipped: Mapping[str, Any]) -> str:
    """把 ``QuotePlan.skipped`` 翻成「模型已停用 ×2，探针未通过 ×1」这种人话。"""
    parts: list[str] = []
    for reason, count in sorted((skipped or {}).items()):
        label = REPORT_SKIP_TEXT.get(str(reason), str(reason))
        parts.append(label + " ×" + str(count))
    return "，".join(parts)


def _now_iso() -> str:
    """界面状态里的时间戳（本地时区，精确到秒；**不写日志、不进快照**）。"""
    from datetime import datetime
    return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S%z")


def _host_of(base_url: str) -> str:
    """从请求地址里取 host:port 给人看（不带 userinfo/path/query/fragment）。"""
    text = str(base_url or "").strip()
    if not text:
        return "（未填地址）"
    if "://" not in text:
        # R3-F1（0.7.6）：无 scheme 的裸串（把 Key 误填进「请求地址」等）绝不按 hostname
        # 回显 —— 旧实现补 "//" 后会把 sk-xxx 小写成 host 露在界面/日志里。
        return "（地址格式无法识别）"
    try:
        from urllib.parse import urlsplit
        parsed = urlsplit(text)
        host = parsed.hostname or ""
        if host:
            if ":" in host:                            # IPv6 字面量
                host = "[" + host + "]"
            port = parsed.port
            return host + (":" + str(port) if port else "")
    except ValueError:
        pass
    # 解析失败也不把原文（可能含凭据）写到界面；只留一个占位
    return "（地址格式无法识别）"


def _connectivity_next_step(error_class: str, status: Any) -> str:
    """联通失败的**下一步**：按错误类别给可执行动作（不是一句「失败了」）。"""
    code = str(error_class or "")
    if code in ("unauthorized", "forbidden") or status in (401, 403):
        return "下一步：密钥不对或没有权限 —— 重新粘一次 Key（注意别带空格），再点「① 测试联通」"
    if code == "no_models_api" or status == 404:
        return ("下一步：地址要指到兼容 OpenAI 的 /v1（例如 https://api.openai.com/v1），"
                "不要带 /chat/completions")
    if code in ("invalid_payload", "bad_json"):
        return "下一步：这个地址回的不是模型列表 —— 确认是 OpenAI 兼容网关，而不是网页首页"
    if code in ("unreachable", "timeout", "tls_error", "connection"):
        return "下一步：本机连不上这个域名 —— 查网络/代理/证书，或换一个能访问的地址"
    return "下一步：核对「请求地址 / 协议 / 密钥」三项后重试；本次未保存任何配置"


def _cooldown_suffix(controller: Any, exc: Any) -> str:
    """失败文案后缀：冷却类错误补上「可再改时间 X（来自云端上一轮返回）」。"""
    from . import payout as payout_mod

    text = str(getattr(exc, "reason", "") or "") + " " + str(getattr(exc, "hint", "") or "")
    if "冷却" not in text and "cooldown" not in text:
        return ""
    try:
        access = controller.snapshot.get("access") or {}
        row = ((access.get("payout") or {}).get("data")) or {}
    except Exception:                              # 快照还没取过：不编造时刻
        return ""
    # 「变更 24h 冷却」是**改地址**的门槛 → 用 change_notice；`cooldown_until` 是
    # 「新地址 72h 准入冷却」（可出款时间），两者不同，2026-11-18 owner 抓到过混用。
    notice = payout_mod.change_notice(row) or payout_mod.cooldown_notice(row)
    return ("；云端记录：" + notice) if notice else ""


#: 「这台节点已经绑在**别的**账户上」→ 必须先解绑（云端 INV-08）。2026-11-18 owner 要求
#: 这类失败要说清「下一步是什么」，而不是把 409 原文丢给客户。
_BIND_OTHER_ACCOUNT_REASONS = ("node_already_bound", "already_bound", "account_mismatch",
                               "绑定其它账户", "已绑定其它账户")
#: 「换账户冷却中」：**平台当前没有这条规则**，但客户端先按 reason 前缀认——
#: 以后云端加冷却期（reason 形如 ``rebind_cooldown`` / ``binding_cooldown``，可带
#: ``available_at``）时，老客户端也不需要再升级就能显示可再绑时间。
_BIND_COOLDOWN_REASONS = ("rebind_cooldown", "binding_cooldown", "switch_cooldown",
                          "换绑冷却", "更换账户冷却")
BIND_SWITCH_HINT = ("；这台节点已经绑在**别的**账户上：先在网页端「节点」页解绑（或用本页"
                    "「解绑这台电脑」），再用新账户生成新的绑定码；解绑后可以立即重绑，"
                    "当前平台对更换账户没有等待期")


def _bind_failure_hint(text: str, *, available_at: str = "") -> str:
    """按失败原因给**下一步**：码过期 → 重新生成；已绑别的账户 → 先解绑；冷却 → 给时刻。"""
    lowered = str(text or "")
    if any(word in lowered for word in _BIND_COOLDOWN_REASONS):
        when = str(available_at or "").strip()
        tail = ("（可再绑时间：" + when + "）") if when else "（云端会返回可再绑时间）"
        return "；更换账户冷却中" + tail + "，冷却结束后再生成新码"
    if any(word in lowered for word in _BIND_OTHER_ACCOUNT_REASONS):
        return BIND_SWITCH_HINT
    if any(word in lowered for word in _BIND_CODE_REASONS):
        return BIND_CODE_HINT
    return ""


def _recovery_reason(exc: BaseException) -> str:
    """自动恢复失败原因的**客户语言**版本（内部词一律不回显）。"""
    name = type(exc).__name__
    if name in ("TimeoutExpired", "TimeoutError"):
        return "本机命令超时"
    reason = str(getattr(exc, "reason", "") or "").strip()
    if reason:
        return public_reason(reason)
    return public_reason(str(exc), default="本机命令没跑通")


def _recovery_cause(reason: object) -> str:
    """把「自动恢复失败」的原因收敛成**一句原因**（去重前缀 + 掐掉 CLI 自带的下一步尾巴）。

    CLI ``auth --recover`` 的失败 message 是
    ``自动恢复失败：<因>；下一步：重试一次，或到网页端解绑后重新绑定``，
    而本页模板自己还会写一遍「自动恢复失败：{reason}；点此重试 / 到网页端解绑后重新绑定」
    并给下一步 hint —— 不归一就会叠成「自动恢复失败：自动恢复失败：…；下一步：…」（
    2026-12-18 0.7.6 真机）。
    """
    text = public_reason(reason)
    prefix = "自动恢复失败："
    if text.startswith(prefix):
        text = text[len(prefix):].strip()
    for marker in ("；下一步：", "；下一步:"):
        if marker in text:
            text = text.split(marker, 1)[0].strip()
    return text or public_reason(None)


def _bind_already_bound_message(bound_at: Any) -> str:
    """「已经绑定该账户」的**成功**提示：重复绑定没有副作用，但要说清「本来就绑着」。"""
    stamp = str(bound_at or "").strip()
    tail = ("（绑定于 " + stamp + "）") if stamp else ""
    return ("这台电脑本来就绑在你的账户上" + tail
            + "，这次绑定没有产生新变化（重复绑定不会重复占用节点名额）。")


@dataclass
class DesktopController:
    """13 视图的状态机：唯一入口 ``show`` / ``action`` / ``refresh``。"""

    source: DataSource
    access: AccessService | None = None
    control: ControlChannel | None = None
    bus: Any | None = None
    benchmark_runner: Callable[..., Mapping[str, Any]] = benchmark
    cli: Callable[[Sequence[str]], Any] | None = None
    #: 一次性绑定码输入通道（GUI 注入 simpledialog；无输入通道时动作返回「暂不可用」）
    ask_code: Callable[[], str | None] | None = None
    save_path: Callable[[str], str | None] | None = None
    selected: dict[str, str] = field(default_factory=dict)
    log_level: str = "all"
    #: #9（0.7.8）：收据页筛选（时间默认近 7 天）——**本机视图状态**，不写配置、不发请求。
    receipt_filters: dict[str, str] = field(default_factory=lambda: {
        "time": "7d", "state": "all", "check": "all", "model": "all", "q": ""})
    #: RC15-039 #4：自动刷新开关（**本机界面状态**，不是服务端配置）。默认开；
    #: GUI 侧负责按 10s/60s 落一次刷新，并把偏好存进 desktop-prefs.json。
    auto_refresh: bool = True
    #: RC15-039 #17/M7：最近一次**切档成功且回读一致**的档位；空 = 从来没回读过。
    #: 只决定「已回读」四个字出不出现，不参与任何判断。
    preset_readback: str = ""
    message: str = DEFAULT_MESSAGE
    view: str = "overview"
    drafts: dict[str, str] = field(default_factory=dict)
    #: 异步刷新通道（GUI 侧注入 worker）；None = 同步刷新（单测 / 无 Tk 环境）
    refresh_via: Callable[[Sequence[str] | None], Any] | None = None
    benchmark: Mapping[str, Any] | None = None
    #: G4（RC14 P0）：更新检查/安装走独立 worker（网络 + 签名校验，绝不在主线程）
    update_via: Callable[[str], Any] | None = None
    #: 探针异步通道（RC14 D）：返回 True = 已派给 worker（网络在 worker 线程里跑）
    probe_via: Callable[[], Any] | None = None
    #: 图 08（0.7.8 / #8）：探测进度 ``{state, done, total, current}`` —— worker 线程逐上游写，
    #: 主线程轮询重画（按钮「⟳ 探测中… N/M」+ 进度条 + 当前行「探测中…」）。None = 不在探测。
    probe_progress: dict[str, Any] | None = None
    #: RC14 C：设备码绑定 —— 设备流程状态（``djb_node.device_flow.DeviceFlow``）
    device_flow: Any | None = None
    #: R8（F1）：节点密钥自动恢复的界面状态 —— ""（正常）/ "recovering" / "failed"。
    #: 只存**界面状态**，密钥只在 CLI 子进程里换（本层不读不写凭据）。
    binding_recovery: str = ""
    #: 恢复失败时给客户看的原因（已过 :func:`views.public_reason`，无内部词）
    binding_recovery_reason: str = ""
    #: 设备流程异步通道：``(flow) -> bool``；返回 True = 已派给 worker（轮询不在主线程）
    device_via: Callable[[Any], Any] | None = None
    #: 设备流程**状态变化**通知：``(flow) -> None``。app 用它做两件事——
    #: 状态一到 ``pending`` 就打开浏览器确认页、以及每次变化都刷新账户页
    #: （2026-11-19 客户报障「在浏览器确认绑定点了没反应」：以前只有全流程跑完才回一次，
    #: 中间状态没有任何界面反馈）。默认 None = 老行为。
    device_notify: Callable[[Any], Any] | None = None
    #: RC14 B：首次引导状态（``djb_node.onboarding.OnboardingStore``；None = 未接本机目录）
    onboarding: Any | None = None
    #: 当前引导步骤（1..3；4 = 完成页；None = 不显示面板）
    onboarding_step: int | None = None
    #: RC14 B 读取模型清单（``GET {base}/models``）的异步通道；返回 True = 已派给 worker。
    #: 签名 ``(base_url, protocol, secret) -> bool``；没有通道时**同步**跑（单测/无 Tk）。
    discover_via: Callable[[str, str, str], Any] | None = None
    #: 最近一次「读取模型清单」的结果（``datasource.discover_upstream_models`` 原样）
    last_discover: Mapping[str, Any] | None = None
    #: R2.1 ③：联通测试的**界面状态**（唯一来源；视图只读，不自己记）
    #: 形状：``{"state": "running"|"ok"|"fail", "text": …, "next": …, "at": …, "target": …}``
    connectivity: Mapping[str, Any] | None = None
    #: 联通测试异步通道 ``(payload) -> bool``；返回 True = 已派给 worker。
    #: 没有通道（单测/无 Tk）就**同步**跑一次，行为与旧版一致但会立刻写状态。
    connectivity_via: Callable[[Mapping[str, Any]], Any] | None = None
    #: R8（F6）：一次性上报的界面状态（唯一来源；视图只读）。
    #: 形状：``{"state": "idle"|"running"|"ok"|"fail", "text": …, "at": …}``
    bid_report: Mapping[str, Any] | None = None
    #: 五步向导当前步：0=全部；1=绑定电脑，2=接入模型服务，3=读取模型，4=设置价格，5=开始共享。
    #: 只影响页面显示，不改任何数据；默认 0 保留完整页面（旧截图/测试不抖动）。
    token_plan_step: int = 0
    #: True = 用户显式点了单个步骤（临时看那一屏）；业务成功后清除，回到推荐步。
    token_plan_step_explicit: bool = False
    #: True = 用户点了「显示全部」；只是视图状态，不锁自动步骤（0.7.4）。
    token_plan_show_all: bool = False
    #: True = 正在看「开始共享」独立确认页（TOKENPLAN v1，仅 ui_v2 开时使用）。
    token_plan_confirm: bool = False
    #: #5（0.7.8 / 设计 05）：贡献显示页（第 6 屏）的本机状态。只在**本进程内存**里，
    #: 不落盘、不改账本/契约；形状：``{started_at, published_at, expires_at, ttl_s,
    #: models, auto, paused, stopped}``（时间都是 epoch 秒）。重启后自然回到普通向导。
    token_plan_contrib: dict[str, Any] | None = None
    #: CR-20261119-CLIENT-TOKENPLAN-NOOP F3：最近一次「读取模型清单」的**人话结论**
    #: （读到几个 + 有没有落成上游）。写进视图 note，不再依赖会被下一次刷新播报覆盖的状态条。
    discover_message: str = ""
    #: 造 UpdateManager 的工厂（默认按本机 home 装；单测注入假管理器）
    update_factory: Callable[[], Any] | None = None
    #: 最近一次检查结果（``check()`` 原样 payload；界面/日志都用它）
    last_update: Mapping[str, Any] | None = None
    #: R2.4 S3/S4：本机数据目录（非空 = 允许读/写快照缓存；demo/无目录时为空）
    cache_home: str | None = None
    #: 当前画面是不是「上次的快照」（状态条要如实说「缓存」，不许冒充新数据）
    stale_from_cache: bool = False
    _snapshot: Snapshot | None = None

    # ── 快照 / 视图
    @property
    def snapshot(self) -> Snapshot:
        if self._snapshot is None:
            self._snapshot = self.source.snapshot()
        return self._snapshot

    # ── R2.4 S4：启动先画缓存（零网络首屏）
    def prime_from_cache(self) -> bool:
        """用上次的快照**先把窗口画出来**；返回 ``True`` = 用上了缓存。

        只在启动时调用一次：拿不到缓存就返回 ``False``，调用方照旧走实时取数。
        用上缓存时 ``stale_from_cache=True``，界面状态条必须写「缓存 + 正在刷新」。
        """
        from . import snapshot_cache

        cached = snapshot_cache.load(self.cache_home)
        if not cached:
            return False
        self._snapshot = Snapshot(sections=cached["sections"],
                                  fetched_at=str(cached.get("fetched_at") or ""),
                                  source="cache")
        self.stale_from_cache = True
        stamp = str(cached.get("fetched_at") or "")
        self.message = ("已就绪：显示 " + (stamp.split(" ")[-1] if " " in stamp else stamp or "上次")
                        + " 的快照（缓存），正在后台刷新…")
        return True

    @property
    def views(self) -> dict[str, View]:
        return {key: build_view(key, self._snapshot_for_views()) for key in VIEW_KEYS}

    def _snapshot_for_views(self) -> Snapshot:
        """在快照上叠加本层产生的状态（跑分结果 / 日志级别筛选）。"""
        base = self.snapshot
        sections = dict(base.sections)
        if self.benchmark is not None:
            bench = sections.get("bench")
            merged = dict(bench) if isinstance(bench, Mapping) else {}
            merged["benchmark"] = dict(self.benchmark)
            sections["bench"] = merged
        # 图 08（0.7.8 / #8）：探测进度由本层注入 models 页（视图只读，不持有流程状态）
        if self.probe_progress is not None:
            models = sections.get("models")
            merged_models = dict(models) if isinstance(models, Mapping) else {}
            merged_models["probe_progress"] = dict(self.probe_progress)
            sections["models"] = merged_models
        # #9（0.7.8）：收据页筛选状态由本层注入（视图只读；过滤在视图里本机做）
        receipts = sections.get("receipts")
        if isinstance(receipts, Mapping):
            merged_receipts = dict(receipts)
            merged_receipts["filter"] = dict(self.receipt_filters or {})
            sections["receipts"] = merged_receipts
        # RC14 B：账户页的「重新运行首次引导」入口由**开关**决定（默认关 → 按钮隐藏）
        onboarding_meta = {"enabled": self.onboarding_enabled(),
                           "visible": self.onboarding_visible(),
                           "step": self.onboarding_step}
        access = sections.get("access")
        merged_access = dict(access) if isinstance(access, Mapping) else {}
        merged_access["onboarding"] = onboarding_meta
        sections["access"] = merged_access
        # RC14 C：设备码状态由本层注入账户页（视图层不持有流程状态）
        flow = self.device_flow
        account = sections.get("account")
        merged_account = dict(account) if isinstance(account, Mapping) else {}
        merged_account["device_flow"] = {
            "enabled": self.device_flow_enabled(),
            **((flow.as_dict() if hasattr(flow, "as_dict") else dict(flow))
               if isinstance(flow, Mapping) or hasattr(flow, "as_dict") else {}),
        }
        # R8（F1）：密钥自动恢复状态也由本层注入（视图只读，不持有流程状态）。
        merged_account["binding_recovery"] = {
            "state": str(self.binding_recovery or ""),
            "reason": str(self.binding_recovery_reason or ""),
        }
        sections["account"] = merged_account
        # RC14 I：Token Plan 页的「选中行 + 该行已存底价」由本层注入（视图层不持有选中态）
        plan = sections.get("token_plan")
        if isinstance(plan, Mapping):
            merged_plan = dict(plan)
            selected_model = str(self.selected.get("token_plan") or "")
            merged_plan["selected_model"] = selected_model
            if selected_model:
                try:
                    merged_plan["selected_price"] = self._bids().price_of(selected_model)
                except Exception:
                    merged_plan["selected_price"] = ""
            # R2.1 ③：联通测试状态也由本层注入（视图只读，不自己记「进行中」）
            merged_plan["connectivity"] = self.connectivity_state()
            if self.discover_message:
                # F3：发现结论（含「已添加上游 / 未保存」）优先，且**常驻页面**
                merged_plan["discover_note"] = self.discover_message
            elif self.last_discover is not None:
                merged_plan["discover_note"] = str(
                    (self.last_discover or {}).get("note") or "")
                merged_plan["base_url"] = str(
                    (self.last_discover or {}).get("base_url") or "")
                merged_plan["protocol"] = str(
                    (self.last_discover or {}).get("protocol") or
                    merged_plan.get("protocol") or "")
            # R8（F6）：一次性上报结果常驻本页（状态条会被下一轮刷新覆盖）
            merged_plan["report"] = dict(self.bid_report
                                         or {"state": "idle", "text": "", "at": ""})
            # 持续共享（daemon 自动续报）：只读本机 flag，视图不自己猜
            merged_plan["auto_report"] = self.auto_report_state()
            # 五步向导当前步：0=全部（默认保留完整表格），1..5=只看这一步
            merged_plan["step"] = int(self.token_plan_step or 0)
            merged_plan["step_explicit"] = bool(self.token_plan_step_explicit)
            merged_plan["show_all"] = bool(self.token_plan_show_all)
            merged_plan["confirm_open"] = bool(self.token_plan_confirm)
            merged_plan["contrib"] = dict(self.token_plan_contrib) if self.token_plan_contrib else {}
            # TOKENPLAN v1（默认关）：关 → 视图走 0.6.x 旧单页；开 → 五步向导 + 1 主 1 次
            merged_plan["ui_v2"] = self.tokenplan_ui_v2_enabled()
            try:
                fee_bps, fee_mode, fee_source = self._service_fee_snapshot()
                merged_plan["fee_snapshot"] = {
                    "fee_bps": fee_bps, "fee_mode": fee_mode, "source": fee_source}
                merged_plan["fee_bps"] = fee_bps
                merged_plan["fee_mode"] = fee_mode
            except Exception:
                pass
            sections["token_plan"] = merged_plan
        access_sec = sections.get("access")
        if isinstance(access_sec, Mapping):
            sections["access"] = {**access_sec, "auto_refresh": bool(self.auto_refresh)}
        yield_sec = sections.get("yield")
        if isinstance(yield_sec, Mapping):
            # RC15-039 复核 M7：首屏只说「本机配置」，「已回读」只在切档成功且回读一致后出现
            sections["yield"] = {
                **yield_sec,
                # 审计 P2-4：选中态由本层注入（视图层不持有选中态），「切到选中的档位」
                # 的启用条件要靠它——没选行时置灰 + 说原因，而不是点了才提示。
                "selected": str(self.selected.get("yield") or ""),
                "readback_ok": bool(self.preset_readback)
                and str(self.preset_readback) == str(yield_sec.get("preset") or ""),
            }
        receipts_sec = sections.get("receipts")
        if isinstance(receipts_sec, Mapping):
            # 审计 P2-4：同上（「校验选中收据」）
            sections["receipts"] = {**receipts_sec,
                                    "selected": str(self.selected.get("receipts") or "")}
        if isinstance(sections.get("token_plan"), Mapping):
            # 推荐步与视图同一个纯函数口径；业务成功后视图自动落到这里。
            rec = token_plan_recommended_step(Snapshot(sections=sections))
            sections["token_plan"] = {**sections["token_plan"],
                                      "recommended_step": int(rec)}
        logs = sections.get("logs")
        if isinstance(logs, Mapping):
            # RC15-039 #5：级别筛选是**真的**筛（旧实现只有一句页脚承诺，页面照旧全量）。
            # ``total`` 保留筛选前的行数：卡片要能说清「这 3 行是筛出来的」。
            level = str(self.log_level or "all")
            all_rows = [row for row in (logs.get("rows") or []) if isinstance(row, Mapping)]
            rows = ([row for row in all_rows if str(row.get("level")) == level]
                    if level != "all" else all_rows)
            sections["logs"] = {**logs, "rows": rows, "level": level,
                                "total": logs.get("total", len(all_rows))}
        return Snapshot(sections=sections, fetched_at=base.fetched_at, source=base.source,
                        notes=base.notes)

    def current(self) -> View:
        return build_view(self.view, self._snapshot_for_views())

    def show(self, key: str) -> View:
        if key not in VIEW_KEYS:
            raise ValueError("未知视图：" + str(key))
        self.view = key
        return self.current()

    def set_boot(self, boot: Mapping[str, Any] | None) -> None:
        """回填首启自举结论（供「先出窗口、后跑自举」的启动顺序使用）。

        2026-11-19 真机实测：``djb-desktop.exe`` onefile 解包约 6 s，自举（ensure_ready +
        start_daemon 等控制口）再叠数秒。原实现把自举放在窗口创建之前，客户观感是
        「双击后十几秒没反应」。现在先画窗口，自举完再回填这里并重画，否则
        「节点进程」字段会一直停在「未运行」。
        """
        source = getattr(self, "source", None)
        if source is None:
            return
        try:
            source._boot = dict(boot or {})           # noqa: SLF001 - 同包私有字段
        except Exception:                              # pragma: no cover - 数据源不可写
            pass

    def next_view(self, step: int = 1) -> View:
        index = (VIEW_KEYS.index(self.view) + int(step)) % len(VIEW_KEYS)
        return self.show(VIEW_KEYS[index])

    def refresh(self, sections: Sequence[str] | None = None) -> View:
        """**同步**刷新（单测 / ``--shot`` / 没有事件循环时用）。

        交互路径见 :meth:`request_refresh`：GUI 里取数在 worker 线程跑，
        主线程只调 :meth:`apply_refresh`（Tk 不是线程安全的）。
        """
        names = tuple(sections) if sections else SECTIONS
        try:
            fresh = self.source.snapshot(sections=sections)
        except Exception as exc:                       # 数据层理论上不抛；兜底不让窗口空白
            return self.apply_refresh(None, sections=names, error=exc)
        return self.apply_refresh(fresh, sections=sections)

    def request_refresh(self, sections: Sequence[str] | None = None) -> bool:
        """动作内部请求刷新：接了异步通道就交给它（不阻塞 Tk 主线程），否则同步刷。

        返回 ``True`` = 已交给异步通道（结果稍后到）；``False`` = 已经同步刷完。
        """
        hook = self.refresh_via
        if hook is not None:
            try:
                hook(sections)
            except Exception:                          # 异步通道坏了也不许把动作打崩
                self.refresh(sections)
                return False
            return True
        self.refresh(sections)
        return False

    def apply_refresh(self, fresh: Any = None, *, sections: Sequence[str] | None = None,
                      error: BaseException | None = None, quiet: bool = False) -> View:
        """把一次取数结果落到快照上（**必须在主线程调用**）。

        * ``error``：取数整体失败 → 只把这次点名的域标成「刷新失败（类型）」，
          其它域保留上一次结果（老口径一字不改：界面不空白、不静默）；
        * ``sections``：只刷部分域时**必须合并**进旧快照——数据源只返回被点名的域，
          直接替换会把其它 12 页一起变成「暂不可用」；
        * ``fresh is None`` 且无 error：按「没取到数据」处理，同样保留旧结果。
        """
        names = tuple(sections) if sections else SECTIONS
        kept = self.message if quiet else None
        if error is not None:
            merged = dict(self._snapshot.sections) if self._snapshot is not None else {}
            merged.update({name: Unavailable("刷新失败（" + type(error).__name__ + "）")
                           for name in names})
            self._snapshot = Snapshot(sections=merged, source="error")
            self.message = "刷新失败：界面保留上一次结果，详情见日志。"
        elif fresh is None:
            self.message = "刷新失败：没有取到数据；界面保留上一次结果，详情见日志。"
        else:
            if sections and self._snapshot is not None:
                merged = dict(self._snapshot.sections)
                merged.update(fresh.sections)
                self._snapshot = Snapshot(sections=merged,
                                          fetched_at=fresh.fetched_at or self._snapshot.fetched_at,
                                          source=fresh.source, notes=fresh.notes)
            else:
                self._snapshot = fresh
            self.message = "已刷新：" + (self._snapshot.fetched_at or "刚刚")
            self.stale_from_cache = False
            if self.cache_home:
                from . import snapshot_cache

                snapshot_cache.save(self.cache_home, self._snapshot.sections,
                                    fetched_at=self._snapshot.fetched_at)
        if quiet:
            # RC15-039 #4：自动刷新是后台动作。**成功**时保留客户正在读的那句（例如
            # 「未保存：…」），失败时保留上面刚写的失败说明——两种都不进托盘广播。
            if error is None and fresh is not None and kept is not None:
                self.message = str(kept)
            return self.current()
        self._publish()
        return self.current()

    def _publish(self) -> None:
        """把 status 投影广播给托盘（谁回读到新状态谁广播）。"""
        bus = self.bus
        if bus is None:
            return
        status = self.snapshot.get("status")
        if isinstance(status, Mapping):
            yield_state = self.snapshot.get("yield")
            mode = str(yield_state.get("mode") or "") if isinstance(yield_state, Mapping) else ""
            try:
                bus.publish_status(status, mode=mode, source="window")
            except Exception:
                pass

    # ── 草稿编辑（接入配置 / Agent 上行地址）
    def draft_value(self, key: str) -> str:
        return self.drafts.get(key, "")

    def set_draft(self, key: str, value: str) -> None:
        self.drafts[str(key)] = str(value)

    #: 「留空 = 不改」的字段：秘密字段（空 = 保留原值）与**掩码回填**字段。
    #: ``usdt_address`` 属于后者：接入页的输入框不预填掩码（``Field.prefill=False``），
    #: 用户没动它就是空串——若照常合并会把已保存的收款地址**清空**（比原来的「掩码写回」
    #: 更糟）。要改地址就填新值，点「提交到云端」；本版次不提供 UI 清空（没有这个需求）。
    KEEP_WHEN_EMPTY = ("node_secret", "api_key", "scoped_token", "usdt_address")

    def _config_for_save(self) -> tuple[AccessConfig, list[str]]:
        """把草稿合并进当前配置；``KEEP_WHEN_EMPTY`` 里的字段空值表示「保持不变」。"""
        service = self._service()
        current = service.load()
        warnings: list[str] = []
        changes: dict[str, str] = {}
        for key, value in self.drafts.items():
            text = str(value or "")
            if key in self.KEEP_WHEN_EMPTY and not text.strip():
                continue                               # 空 = 不覆盖已有值
            changes[key] = text.strip() if key != "price_note" else text
        known = {name for name in AccessConfig().__dict__ if name != "extra"}
        unknown = [key for key in changes if key not in known]
        if unknown:
            warnings.append("草稿字段不被支持：" + "、".join(unknown))
        accepted = {key: value for key, value in changes.items() if key in known}
        try:
            updated = replace(current, **accepted)
        except (TypeError, ValueError) as exc:
            warnings.append("草稿合并失败：" + type(exc).__name__)
            updated = current
        return updated, warnings

    def _service(self) -> AccessService:
        if self.access is None:
            self.access = AccessService(FileAccessStore())
        return self.access

    def save_access(self) -> ActionResult:
        # CL-P2-02（0.6.3）：保存收款地址与提交统一到 Polygon 口径。老配置**读取**仍兼容
        # TRC20（validate_address），但客户一旦在本页填写/改动地址，保存阶段就拒绝
        # TRC20 与错误 checksum，不再「先保存成功、提交才被拦」。
        draft = str(self.drafts.get("usdt_address") or "").strip()
        saved = str(self._service().load().usdt_address or "").strip()
        if draft and draft != saved:
            # 只校验**这次改动**：老配置里的 TRC20 仍可读、可继续保存其它字段；
            # 客户真把地址填成 TRC20/错 checksum 时才在保存阶段拦。
            try:
                self.drafts["usdt_address"] = validate_payout_address(draft)
            except ValueError as exc:
                return ActionResult("保存失败：" + str(exc) + "（配置未改动）", ok=False,
                                    effect="access",
                                    fields={"usdt_address": str(exc)})
        config, warnings = self._config_for_save()
        result: SaveResult = self._service().save(config)
        if result.saved and result.readback_ok:
            self.drafts.clear()
            self.refresh(sections=("access", "agent"))
        prefix = ("；".join(warnings) + "。") if warnings else ""
        # RC15-039 #1：校验失败时把**逐字段**原因一起回投，渲染层写在字段下方并聚焦第一个；
        # 成功时 ``field_errors`` 为空 → 上一轮的红字随渲染一起清掉（不留残留）。
        return ActionResult(prefix + result.message, ok=result.effective,
                            effect="access", payload=result.reload,
                            fields=dict(result.field_errors or {}))

    def save_agent(self) -> ActionResult:
        """Agent 上行地址编辑后保存（同一份本机配置，走同一保存+回读路径）。"""
        return self.save_access()

    def probe_reload(self) -> ActionResult:
        """只请求重载、不改配置；用于「保存后 daemon 没重载」的补救。"""
        service = self._service()
        state = service.reload()
        from .access import RELOAD_TEXT
        message = RELOAD_TEXT.get(state, RELOAD_TEXT[RELOAD_FAILED])
        detail = getattr(service, "last_reload_detail", "")
        if detail:
            message += "（" + detail + "）"
        return ActionResult(message, ok=state == RELOAD_OK, effect="reload", payload=state)

    # ── 动作路由
    def action(self, key: str, *, confirm: Callable[[str], bool] | None = None) -> ActionResult:
        handler = getattr(self, "_act_" + str(key).replace(".", "_"), None)
        if handler is None:
            result = ActionResult("暂不可用（未接线动作：" + str(key) + "）", ok=False)
        else:
            try:
                result = handler(confirm=confirm or (lambda _m: False))
            except ProviderError as exc:
                result = ActionResult("暂不可用（" + exc.reason + "）", ok=False)
            except Exception as exc:                   # 动作失败不许冒栈到 UI
                result = ActionResult("操作失败（" + type(exc).__name__ + "）；未生效。", ok=False)
        self.message = result.message
        return result

    # 真做的动作
    def _act_refresh(self, *, confirm=None) -> ActionResult:
        if self.request_refresh(None):
            return ActionResult("正在刷新…", effect="refresh")
        return ActionResult(self.message, effect="refresh")

    # ── 探针（RC14 D）：手动补一次体检，明细回「模型与探针」页
    def _act_probe_run(self, *, confirm=None) -> ActionResult:
        """「立即探测」：逐上游跑 ``djb upstream probe``（**网络 + 服务端回报，必须走 worker**）。

        与「检查更新」同一套通道（``probe_via``）：主线程只负责派发与播报。
        """
        hook = self.probe_via
        if hook is not None:
            # 图 08 ②：点击 200ms 内就要有反馈 —— 先写「探测中」进度（total 待 worker
            # 列完上游再填），**再**派发 worker。顺序不能反：worker 可能在 hook() 里
            # 同步跑完（写 done / None），主线程事后又盖回 {"state":"probing"} →
            # 按钮永久卡「⟳ 探测中…」（rev-node 复核 P1）。
            self.probe_progress = {"state": "probing", "done": 0, "total": 0,
                                   "current": ""}
            try:
                started = hook()
            except Exception:                      # 异步通道坏了 → 回落同步
                started = False
            if started:
                return ActionResult("正在探测上游（L1 列表 + L2 推理 / L3 流式，通常 10 秒内）…",
                                    effect="probe", payload={"state": "probing"})
            self.probe_progress = None               # 没派发出去 → 走同步
        return self.run_probe()

    def run_probe(self) -> ActionResult:
        """worker 侧：逐个上游探测，并把结论翻成一条人话（不碰控件）。

        所有出口（cli 未接通 / ``upstream list`` 抛错 / 没有上游 / 遍历异常 / 正常完成）
        都必须离开 ``probing``：``finally`` 兜底清掉残留的 probing，否则「立即探测」
        按钮会一直停在「⟳ 探测中…」。
        """
        try:
            return self._run_probe_once()
        finally:
            progress = self.probe_progress
            if isinstance(progress, Mapping) and progress.get("state") == "probing":
                self.probe_progress = None

    def _run_probe_once(self) -> ActionResult:
        """``run_probe`` 的本体（出口清理统一由 ``run_probe`` 的 ``finally`` 兜底）。"""
        if self.cli is None:
            return ActionResult("暂不可用（本机命令通道未接通）；没有发起探测。", ok=False)
        try:
            listing = self.cli(["upstream", "list"])
        except ProviderError as exc:
            return ActionResult("探测未开始：" + exc.reason, ok=False)
        except Exception as exc:
            return ActionResult("探测未开始（" + type(exc).__name__ + "）", ok=False)
        rows = listing.get("upstreams") if isinstance(listing, Mapping) else None
        ids = [str(item.get("id")) for item in (rows or [])
               if isinstance(item, Mapping) and item.get("id")]
        if not ids:
            self.probe_progress = None
            return ActionResult("还没有接入任何上游：先去「提供 Token Plan」填请求地址与密钥。",
                                ok=False)
        verified = failed = 0
        reasons: list[str] = []
        total = len(ids)
        for index, identifier in enumerate(ids):
            # 图 08 ③：每完成一个上游 N+1、进度条前进、当前行「最近探测」→「探测中…」
            self.probe_progress = {"state": "probing", "done": index, "total": total,
                                   "current": identifier}
            try:
                payload = self.cli(["upstream", "probe", "--id", identifier])
            except Exception as exc:
                failed += 1
                reasons.append(identifier + "：" + type(exc).__name__)
                continue
            checks = payload.get("model_checks") if isinstance(payload, Mapping) else None
            passed = sum(1 for item in (checks or [])
                         if isinstance(item, Mapping) and item.get("ok"))
            if passed:
                verified += 1
            else:
                failed += 1
                error = str(payload.get("error_class") or "") if isinstance(payload, Mapping) else ""
                reasons.append(identifier + ("：" + error if error else "：没有模型通过"))
        self.probe_progress = {"state": "done", "done": total, "total": total, "current": "",
                               "verified": verified, "failed": failed}
        parts = ["探测完成：" + str(verified) + " 个上游有模型通过"]
        if failed:
            parts.append(str(failed) + " 个没通过（" + "；".join(reasons[:3])
                         + ("…" if len(reasons) > 3 else "") + "）"
                         + "：先看「原因」列逐条修（改 Key / 改链接 / 等上游）")
        parts.append("明细见下表")
        return ActionResult("；".join(parts) + "。", ok=bool(verified) or not failed,
                            effect="probe",
                            payload={"state": "done", "verified": verified, "failed": failed})

    def _act_bench_run(self, *, confirm=None) -> ActionResult:
        try:
            result = dict(self.benchmark_runner(budget_s=10.0))
        except Exception as exc:
            return ActionResult("跑分失败（" + type(exc).__name__ + "）；本机计算未完成。", ok=False)
        self.benchmark = result
        return ActionResult("跑分完成：sha256 " + str(result.get("hash_mbps")) + " MB/s，用时 "
                            + str(result.get("elapsed_s")) + " s。", effect="bench")

    def _act_bench_copy(self, *, confirm=None) -> ActionResult:
        lines = [("sha256", "hash_mbps"), ("float", "float_mops"), ("int", "int_mops")]
        data = self.benchmark or {}
        if not data:
            return ActionResult("暂不可用（还没有跑分结果，先点「开始跑分」）", ok=False)
        text = "  ".join(name + "=" + str(data.get(key)) for name, key in lines)
        return ActionResult("已复制跑分结果。", effect="copy", payload=text)

    def _act_gpu_refresh(self, *, confirm=None) -> ActionResult:
        """G2-1（RC14 P0）：照 :meth:`_act_refresh` 走异步通道，**不在 Tk 主线程取数**。

        ``gpu`` 域要跑 ``nvidia-smi``/``rocm-smi``（各 ``timeout=4.0``，两次尝试 ≤8 s），
        同步刷会把窗口冻住，客户看到的是「点了像卡住」。
        """
        if self.request_refresh(("gpu",)):
            return ActionResult("正在刷新 GPU 信息…（可以继续拖动/切页）", effect="refresh")
        return ActionResult("已刷新 GPU 信息。", effect="refresh")

    def _act_tasks_refresh(self, *, confirm=None) -> ActionResult:
        """G2-2（RC14 P0）：同 :meth:`_act_gpu_refresh`（任务域含 CLI 子进程，≤8 s）。"""
        if self.request_refresh(("tasks",)):
            return ActionResult("正在刷新任务队列…（可以继续拖动/切页）", effect="refresh")
        return ActionResult("已刷新任务队列。", effect="refresh")

    def _act_logs_copy(self, *, confirm=None) -> ActionResult:
        view = self.current()
        if view.table is None or not view.table.rows:
            return ActionResult("暂不可用（当前筛选下没有日志行）", ok=False)
        text = "\n".join(" | ".join(row.cells) for row in view.table.rows)
        return ActionResult("已复制 " + str(len(view.table.rows)) + " 行日志。",
                            effect="copy", payload=text)

    def _act_logs_open_dir(self, *, confirm=None) -> ActionResult:
        logs = self.snapshot.get("logs")
        path = str(logs.get("path") if isinstance(logs, Mapping) else "")
        if not path:
            return ActionResult("暂不可用（日志路径未知）", ok=False)
        return ActionResult("日志目录：" + os.path.dirname(path), effect="open_dir",
                            payload=os.path.dirname(path))

    def _act_access_save(self, *, confirm=None) -> ActionResult:
        return self.save_access()

    def _act_access_submit_payout(self, *, confirm=None) -> ActionResult:
        """「提交到云端」：本地先校验（格式 + **链**），**不发请求**。

        真正的 ``POST`` 在 worker 线程里由 :meth:`submit_payout` 执行（Tk 主线程不碰网络，
        S2 口径）；这里只把「能提交什么」判清楚，返回 ``effect="payout_submit"`` 让渲染层
        去派发。TRC20 在本地就拦下并说清楚，不把请求打到云端等 409——客户会误以为重试就行。
        """
        from . import payout as payout_mod

        address = self.payout_address()
        if not address:
            return ActionResult("暂不可用（先填 USDT 收款地址，再点「提交到云端」）", ok=False,
                                fields={"usdt_address": "先填 USDT 收款地址（Polygon，0x 开头 42 位）"})
        try:
            # CL-P1-07 / CL-P2-02：保存/提交同一个 Polygon 口径；混合大小写做 EIP-55。
            address = validate_payout_address(address)
        except ValueError as exc:
            # RC15-039 #1：地址错误写在**地址字段下方**（本页内可见），不只落状态栏
            return ActionResult("提交失败：" + str(exc) + "（未发送到云端）", ok=False,
                                fields={"usdt_address": str(exc)})
        blocked = payout_mod.submit_blocker(address)   # 链闸：只放行 0x（Polygon）
        if blocked:
            return ActionResult(blocked + "（未发送到云端）", ok=False,
                                fields={"usdt_address": blocked})
        if not callable(getattr(self.source, "submit_payout_address", None)):
            return ActionResult("暂不可用（当前数据源不支持提交收款地址）；地址未变更。", ok=False)
        # CL-P1-07：资金相邻动作必须二次确认——完整地址 + 链 + 冷却，确认前不产生
        # payout_submit、不写日志。确认框由 app._confirm 提供；无 confirm 一律拒绝。
        message = ("请再核对一遍 USDT 收款地址（提交后进入云端审核；地址变更后有 72 小时出款冷却，"
                   "24 小时内不能再次修改）："
                   "\n\n" + address
                   + "\n\n链：Polygon PoS / ERC20\n"
                   "地址填错会导致收款丢失。现在提交？")
        if not callable(confirm) or not confirm(message):
            return ActionResult("已取消提交（地址未变更）。", ok=False, effect="cancelled")
        return ActionResult("正在提交收款地址到云端…（可以继续操作）",
                            effect="payout_submit", payload=address)

    def payout_address(self) -> str:
        """要提交的收款地址：草稿优先（用户刚填的），否则用已保存的配置值。"""
        draft = str(self.drafts.get("usdt_address") or "").strip()
        if draft:
            return draft
        try:
            return str(self._service().load().usdt_address or "").strip()
        except Exception:                          # 配置坏了：当没填（动作会说下一步）
            return ""

    def submit_payout(self, address: str) -> ActionResult:
        """**在 worker 线程里**提交收款地址（由 ``app._ensure_payout_worker`` 调用）。

        本地闸重判一次（防御：调用方可能绕过动作直接调），再调数据层；任何失败都带
        「地址未变更」——客户最怕的是「不知道到底改没改」。
        """
        from . import payout as payout_mod

        try:
            address = validate_payout_address(address)   # 防御：调用方绕过动作直接调
        except ValueError as exc:
            return ActionResult("提交失败：" + str(exc) + "（未发送到云端）", ok=False)
        blocked = payout_mod.submit_blocker(address)
        if blocked:
            return ActionResult("提交失败：" + blocked + "（未发送到云端）", ok=False)
        handler = getattr(self.source, "submit_payout_address", None)
        if not callable(handler):
            return ActionResult("暂不可用（当前数据源不支持提交收款地址）；地址未变更。",
                                ok=False)
        try:
            data = handler(address)
        except ProviderError as exc:
            hint = ("；" + exc.hint) if exc.hint else ""
            # 2026-11-18 客户要求：**更换**收款地址被冷却挡住时，必须把「什么时候能再改」
            # 说出来。云端 409 只回「24h 冷却未结束」（不带时刻），而本机上一轮 GET 已经
            # 拿到了 cooldown_until —— 现成的事实不许浪费。
            return ActionResult("提交失败：" + exc.reason + hint + _cooldown_suffix(self, exc)
                                + "（地址未变更）", ok=False)
        except Exception as exc:                   # 数据层理论上有归一，兜底不冒栈
            return ActionResult("提交失败（" + type(exc).__name__ + "）；地址未变更。", ok=False)
        return ActionResult(payout_mod.submit_message(data), ok=True)

    def _act_access_reset_node(self, *, confirm=None) -> ActionResult:
        """清退恢复：重启本机节点进程，让同一台机器**重新注册**一次。

        背景（2026-11-19 真机实测 + 云端 214）：``retired`` 在服务端不可逆，旧实现
        同指纹注册幂等返回同一 node_id，于是「重装」也只会拿回死节点。云端 214 起，
        同指纹再注册会**新建** node_id（旧节点留作审计档案）。本机要做的只有一件事：
        停掉持有旧身份的 daemon，再启动一次（注册发生在启动时）。
        """
        access = self.snapshot.get("access")
        daemon = access.get("daemon") if isinstance(access, Mapping) else {}
        reason = str((daemon or {}).get("reason_code") or "")
        if reason != "retired":
            return ActionResult("这台节点没有被清退，不需要重新注册。", ok=False,
                                effect="noop")
        if not confirm("这台节点已被云端清退（不可逆）。重新注册会用**同一台机器**开一个"
                       "新节点 ID（旧节点保留为档案，不会复活），之后要重新绑定网页端才能"
                       "接单。现在重启节点并重新注册？"):
            return ActionResult("已取消重新注册（节点进程未改动）。", ok=False,
                                effect="cancelled")
        if self.cli is None:
            return ActionResult("暂不可用（本机命令通道未接通）；节点进程未改动。", ok=False)
        try:
            self.cli(["stop"])
            self.cli(["start"])
        except ProviderError as exc:
            return ActionResult("重新注册未完成：" + exc.reason
                                + "；看「接入配置」页的注册状态与 logs/djb.log", ok=False)
        except Exception as exc:
            return ActionResult("重新注册未完成（" + type(exc).__name__
                                + "）；看「接入配置」页的注册状态与 logs/djb.log", ok=False)
        self.request_refresh(None)
        return ActionResult("已重启节点并重新注册：刷新后看「节点标识」是否变成新的 ID；"
                            "变了就回「账户与安全」用网页端绑定码绑定这个新节点。",
                            effect="refresh")

    def _act_access_copy_node_id(self, *, confirm=None) -> ActionResult:
        """复制节点标识（网页端绑定要填的那个）：只读快照，不写真机、不发请求。

        节点 ID 由服务端在注册时下发，落在本机凭据 / 状态库里（``datasource._resolve_node_id``
        已做三级回退）；这里只把它交给剪贴板，取不到就说清下一步。
        """
        access = self.snapshot.get("access")
        node_id = str(access.get("node_id") or "") if isinstance(access, Mapping) else ""
        if not node_id:
            # 旧文案「先启动一次客户端」在 3 级回退全空时是**误导**：客户已经启动了，
            # 真因是「节点进程没起来 / 注册没成功」。这里说清「去哪儿看原因」。
            daemon = access.get("daemon") if isinstance(access, Mapping) else None
            reason = str((daemon or {}).get("reason") or "") if isinstance(daemon, Mapping) else ""
            detail = ("；节点进程原因：" + reason) if reason else "；原因见「接入配置」页的注册状态"
            return ActionResult("暂不可用（还没有节点 ID" + detail + "）", ok=False)
        from .views import mask_node_id

        return ActionResult("已复制节点 ID（" + mask_node_id(node_id) + "）：粘到网页端绑定框即可",
                            effect="copy", payload=node_id)

    def _act_agent_save(self, *, confirm=None) -> ActionResult:
        return self.save_agent()

    def _act_agent_copy_prompt(self, *, confirm=None) -> ActionResult:
        """把 A2 提示词整段交给剪贴板（``effect="copy"``，不写文件、不发请求）。

        为什么需要它：提示词落在 ``View.notes`` 里时，Tk 的 Label **不可用鼠标选中**，
        客户只能靠 ``--export-text`` 去导出——「三步入门」的第 ② 步当场就断了。
        复制走的是全仓既有的 copy 通道（``app._apply_result`` → ``copy_text``），
        所以这里只要把文本作为 ``payload`` 返回，不需要动渲染层。
        """
        from . import views as _views                   # 延迟导入：避免投影层 ↔ 控制器循环
        # 按当前快照填 MODEL（模型清单首项）；没有模型就是占位「<可替换为你的模型 ID>」——
        # 页面显示的那段与这里复制出去的是**同一份**（views.agent_prompt_for）。
        builder = getattr(_views, "agent_prompt_for", None)
        text = str(builder(self.snapshot) if callable(builder)
                   else getattr(_views, "A2_PROMPT", "") or "")
        if not text.strip():
            return ActionResult("暂不可用（本版本没有内置 A2 提示词）。", ok=False)
        return ActionResult(f"已复制 A2 提示词（{len(text.splitlines())} 行），"
                            "粘给你自己的 Agent 即可。", effect="copy", payload=text)

    def _act_access_reload(self, *, confirm=None) -> ActionResult:
        return self.probe_reload()

    # 共享 Token Plan 页：主操作只是「换视图 + 复用接入配置页的保存/回读」，
    # 不发新请求、不写真机配置 —— 真正的写入仍走 access.save 的那条老路。
    def _act_token_plan_open_access(self, *, confirm=None) -> ActionResult:
        return ActionResult("已切到「接入配置」：在那里添加上游凭据、或完成节点绑定。",
                            effect="goto", payload="access")

    # ── RC14 I/J：一 Key 多模型 + 逐模型底价
    def _bids(self):
        """底价账本（懒建：只有真用到时才碰本机库）。"""
        from .. import bids as bids_mod

        store = getattr(self.source, "bids_store", None)
        if callable(store):
            return bids_mod.BidBook(store())
        store = getattr(self.source, "_store", None)
        if callable(store):
            try:
                return bids_mod.BidBook(store())
            except Exception:
                return bids_mod.BidBook(None)
        return bids_mod.BidBook(None)

    def _service_fee_snapshot(self) -> tuple[int, str, str]:
        """服务端费率快照优先；读不到才回退默认策略（文案仍写「以成交时服务端快照为准」）。"""
        for attr in ("service_fee_snapshot", "fee_snapshot"):
            value = getattr(self.source, attr, None)
            if callable(value):
                try:
                    value = value()
                except Exception:
                    continue
            parsed = _parse_fee_snapshot(value)
            if parsed is not None:
                return parsed
        try:
            snapshot = self.snapshot
        except Exception:
            snapshot = None
        sections = (snapshot if isinstance(snapshot, Mapping)
                    else getattr(snapshot, "sections", None) if snapshot is not None
                    else None)
        if isinstance(sections, Mapping):
            for section in ("token_plan", "billing", "account", "earnings"):
                parsed = _find_fee_snapshot(sections.get(section))
                if parsed is not None:
                    return parsed
            parsed = _find_fee_snapshot(sections)
            if parsed is not None:
                return parsed
        try:
            store = getattr(self._bids(), "store", None)
        except Exception:
            store = None
        if store is not None:
            for key in (facts.FEE_SNAPSHOT_KV, "rc14/fee_snapshot",
                        "quotes/fee_snapshot", facts.PRICING_SYNC_KV):
                try:
                    raw = store.get_kv(key, None)
                except Exception:
                    continue
                parsed = _parse_fee_snapshot(raw)
                if parsed is not None:
                    return parsed
        return facts.SERVICE_FEE_BPS, "add", facts.SERVICE_FEE_SOURCE

    # ── RC14 C 设备码自动绑定
    def _device_client(self):
        return getattr(self.source, "cloud", None)

    # ── R2.1 ①：401 不是死路 —— 顶部横幅的「重新登录」只发一条**界面内**动作
    def _act_auth_relogin(self, *, confirm=None) -> ActionResult:
        """「重新登录」：能自动绑定就走设备码，否则退回手输绑定码（两条都在界面内）。

        为什么不是 ``djb auth --pair``：客户没有终端入口（报告 P0-1）。这里只**派发**，
        真正的网络/轮询在 worker（设备码）或一次性输入框（绑定码）里完成；
        登录完成后由 app 层回到用户原来那一页（``effect="relogin"``）。
        """
        if self.device_flow_enabled():
            return ActionResult(
                "正在重新登录：浏览器里点「确认」就完成，本机会自动回到你原来的页面。",
                effect="relogin", payload="device")
        return ActionResult(
            "自动绑定没开通：请在网页端生成绑定码，粘到这一页完成重新登录"
            "（本机数据不受影响）。", effect="relogin", payload="code")

    def device_flow_enabled(self) -> bool:
        from .. import facts as facts_mod
        from ..config import Paths, feature_flag, load_config

        home = getattr(self.source, "_home", None)
        if not home:
            return False
        try:
            return bool(feature_flag(load_config(Paths(str(home))),
                                     facts_mod.DEVICE_FLOW_FLAG))
        except Exception:
            return False

    def run_device_flow(self, *, stop: Any = None) -> ActionResult:
        """同步跑设备码流程（worker 与无事件循环环境共用；网络在调用方线程）。"""
        from .. import device_flow as flow_mod

        client = self._device_client()
        if client is None or not callable(getattr(client, "device_start", None)):
            flow = flow_mod.unavailable("当前数据源没有云端客户端")
            self.device_flow = flow
            return ActionResult(flow.hint, ok=False, payload=flow.as_dict())

        def post(path: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
            if path.endswith("/poll"):
                return client.device_poll(str(body.get("device_code") or ""))
            node_id = str(body.get("node_id") or "")
            try:
                return client.device_start(node_id)
            except TypeError:            # 旧测试桩/旧客户端不接收参数
                return client.device_start()

        access = self.snapshot.get("access")
        node_id = str(access.get("node_id") or "") if isinstance(access, Mapping) else ""
        if not node_id:
            account = self.snapshot.get("account")
            security = account.get("security") if isinstance(account, Mapping) else None
            node_id = str((security or {}).get("node_id") or "")
        # R8（F3）：云端 verify_url 是相对路径（/activate）→ 用网关基址拼绝对地址再打开；
        # 网关地址从注入的云端客户端取（测试桩没有就是空，此时宁可不打开也不打开相对路径）。
        base_url = str(getattr(client, "base_url", "") or "")
        runner = flow_mod.DeviceFlowRunner(post, sleep=time.sleep, clock=time.monotonic,
                                          on_update=self._device_update, stop=stop,
                                          node_id=node_id, base_url=base_url)
        flow = runner.run()
        self.device_flow = flow
        return self._device_result(flow)

    def _device_update(self, flow: Any) -> None:
        self.device_flow = flow
        notify = self.device_notify
        if callable(notify):
            try:
                notify(flow)
            except Exception:                     # 通知坏了不许打断绑定流程
                pass

    def _device_result(self, flow: Any) -> ActionResult:
        from .. import device_flow as flow_mod

        if flow.state == "approved":
            # 2026-11-22 P0 防线：云端只回 approved、没有 node_id 时不能显示成功。
            # 0.5.8 的假绑定就是“approved=成功”，但节点实际 unbound。
            if not str(getattr(flow, "bound_node_id", "") or "").strip():
                return ActionResult("云端已批准，但没有返回节点 ID；本次不能算绑定成功。"
                                    "请升级到 0.5.9+ 后重新发起，或改用「手输绑定码」。",
                                    ok=False, payload=flow.as_dict())
            # 0.7.6（REL-20261218-RM-088）：绑定成功要解除手动步骤锁 —— 否则客户上次
            # 点过「显示全部」/某一步，绑完还停在旧屏，看不到推荐的第 2 步。
            self._resume_token_plan_auto()
            # 绑定成功后重新取数：绑定状态/收款面板都要立刻反映
            return ActionResult("绑定成功：这台电脑已经绑到你的账户（" + flow.user_code + "）"
                                "（USDT 收款地址是另一件事：在本页「③ 提交 USDT 收款地址」"
                                "里单独提交才生效）",
                                effect="refresh", payload=flow.as_dict())
        if flow.state == "unavailable":
            return ActionResult(flow_mod.NOT_OPEN_TEXT + "（" + (flow.reason or "云端没有响应")
                                + "）", ok=False, payload=flow.as_dict())
        text = {"denied": "这次绑定被拒绝（网页端点的是拒绝）",
                "expired": flow.reason or "绑定码已过期"}.get(
                    flow.state, "还没在网页确认（" + flow.user_code + "）")
        hint = ("；" + flow.hint) if flow.hint else ""
        return ActionResult(text + hint + "（本次未绑定）", ok=False, payload=flow.as_dict())

    def _act_account_bind_device(self, *, confirm=None) -> ActionResult:
        """「在浏览器确认绑定」：开关默认关；关着就只指向老的手输码路径。"""
        from .. import device_flow as flow_mod
        # 2026-11-20：这条动作原来**一行日志都不写**，真机「点了没反应」时无从判断
        # 是没触发、被开关挡住、还是网络卡住。入口先落一条事件（只记事实，不记凭据）。
        try:
            from ..logging_setup import event as _event
            _event("desktop.device_flow.request", level="info",
                   enabled=bool(self.device_flow_enabled()))
        except Exception:                                  # pragma: no cover - 日志不可用
            pass

        # 0.7.6（REL-20261218-RM-088）：密钥已失效（41201 client_key_revoked 等）时
        # 先走自动恢复（与手输绑定码 `account.bind` 同一口径），不拿旧钥硬试。
        if self._binding_key_invalid():
            return self.recover_binding()

        if not self.device_flow_enabled():
            # RC15-039 #11：以前甩半条 CLI（`djb auth --bind`）当解决方案——客户没有终端
            # 在手边，也没有「绑定码」参数。界面内本来就有这条动作，直接指过去。
            return ActionResult("自动绑定开关关闭（client.binding.device_flow.enabled）："
                                "改用界面里的「手输绑定码」：在网页端生成绑定码，"
                                "回到这一页点「手输绑定码」把码粘进去。", ok=False)
        hook = self.device_via
        if hook is not None:
            try:
                if hook(None):
                    return ActionResult("正在向云端申请绑定码…（可以继续操作）", effect="refresh")
            except Exception:
                pass                                   # 通道坏了：退回同步，别把动作打崩
        return self.run_device_flow()

    def _act_account_bind_device_cancel(self, *, confirm=None) -> ActionResult:
        """「停止等待」：只结束本地轮询，不发任何请求。"""
        flow = self.device_flow
        if flow is None or getattr(flow, "state", "") != "pending":
            return ActionResult("现在没有正在等待的绑定", ok=False)
        flow.state = "expired"
        flow.reason = "已停止等待（没在网页确认）"
        flow.hint = "要重试就再点「在浏览器确认绑定」"
        flow.events.append("cancelled")
        return ActionResult("已停止等待绑定；随时可以重新点「在浏览器确认绑定」",
                            effect="refresh")

    # ── R2.1 ④：收款地址复制（统一复制组件的「地址」一格）
    def _act_account_copy_address(self, *, confirm=None) -> ActionResult:
        """复制**本机已存**的收款地址（只读快照，不写配置、不提交云端）。

        为什么不是「复制云端那个」：云端地址是提交后才有的只读结果，客户真正要粘的是
        自己钱包里的地址（填进钱包/发给对方），本机这份才是他的输入。
        """
        address = self.payout_address()
        if not address:
            return ActionResult("还没有收款地址：先在上面填 Polygon（0x 开头 42 位）再保存",
                               ok=False)
        shown = address if len(address) <= 12 else address[:6] + "…" + address[-4:]
        return ActionResult("已复制收款地址 " + shown + "（Polygon / ERC20）",
                            effect="copy", payload=address)

    def _act_account_copy_verify_url(self, *, confirm=None) -> ActionResult:
        from .views import format_short_code

        flow = self.device_flow
        url = str(getattr(flow, "confirm_url", "")
                  or getattr(flow, "verify_url", "") or "")
        if not url:
            return ActionResult("还没有确认链接：先点「在浏览器确认绑定」", ok=False)
        return ActionResult("已复制一键确认链接（打开后点「确认绑定」即可，"
                            "绑定码 " + format_short_code(getattr(flow, "user_code", "")) + "）",
                            effect="copy", payload=url)

    # ── R2.1 ②：绑定码可复制（绑定码**只用于绑定**，一次性 + 10 分钟）
    def _act_account_copy_short_code(self, *, confirm=None) -> ActionResult:
        """把当前绑定码交给剪贴板（``effect="copy"``）；没有绑定码就说下一步。

        绑定码来自设备流程（``device_flow.user_code``，云端契约 ``^[A-Z2-9]{8}$``）。
        已经绑定完成 / 绑定码过期时**不复制旧码**——旧码粘到网页端只会报「无效」，客户
        会以为客户端坏了；这里如实说「重新生成一个」。
        """
        from .views import format_short_code

        flow = self.device_flow
        code = format_short_code(getattr(flow, "user_code", ""))
        if not code or not str(getattr(flow, "user_code", "") or "").strip():
            return ActionResult("还没有绑定码：点「在浏览器确认绑定」生成一个"
                               "（绑定码一次性、10 分钟有效）", ok=False)
        state = str(getattr(flow, "state", "") or "")
        if state in ("approved", "bound"):
            return ActionResult("这台的绑定已经完成，绑定码已失效：不用再复制"
                               "（要绑另一台电脑就在那台上重新生成）", ok=False)
        return ActionResult("已复制绑定码 " + code + "（10 分钟内一次性，只用于绑定）",
                            effect="copy", payload=code)

    # ── RC14 B 首次引导（应用内面板，不是模态；每步都能跳）
    def _onboarding_store(self):
        from ..onboarding import OnboardingStore

        if self.onboarding is not None:
            return self.onboarding
        home = getattr(self.source, "_home", None)
        if not home:
            return None
        self.onboarding = OnboardingStore(str(home))
        return self.onboarding

    def onboarding_state(self):
        store = self._onboarding_store()
        return store.load() if store is not None else None

    def onboarding_enabled(self) -> bool:
        """开关（默认关）：关 → 不渲染面板，状态文件保留但不读。"""
        from .. import facts as facts_mod
        from ..config import Paths, feature_flag, load_config

        home = getattr(self.source, "_home", None)
        if not home:
            return False
        try:
            return bool(feature_flag(load_config(Paths(str(home))),
                                     facts_mod.ONBOARDING_FLAG))
        except Exception:
            return False

    def tokenplan_ui_v2_enabled(self) -> bool:
        """TOKENPLAN v1 五步向导/1 主 1 次动作条（默认关：关 → 旧单页）。"""
        from .. import facts as facts_mod

        return self._client_flag(facts_mod.TOKENPLAN_UI_FLAG)

    def price_vector_enabled(self) -> bool:
        """TOKENPLAN v1 三价报价/上报（默认关：关 → 只发 price_min）。"""
        from .. import facts as facts_mod

        return self._client_flag(facts_mod.PRICE_VECTOR_FLAG)

    def _client_flag(self, name: str) -> bool:
        from ..config import Paths, feature_flag, load_config

        home = getattr(self.source, "_home", None)
        if not home:
            return False
        try:
            return bool(feature_flag(load_config(Paths(str(home))), name))
        except Exception:
            return False

    def onboarding_visible(self) -> bool:
        if not self.onboarding_enabled():
            return False
        if self.onboarding_step is not None:
            return True
        state = self.onboarding_state()
        return bool(state is not None and state.should_show())

    def onboarding_panel(self):
        """当前该显示的面板（不需要显示就返回 None）。"""
        if not self.onboarding_visible():
            return None
        from .views import onboarding_panel

        step = self.onboarding_step
        if step is None:
            state = self.onboarding_state()
            step = (state.last_step if state is not None else 1) or 1
        # 审计 P1-2：第 2 步挂哪个绑定动作，由设备码开关决定（不猜、不写死）
        return onboarding_panel(step, bound=self._bound_flag(),
                                upstream_count=self._upstream_count(),
                                device_on=self.device_flow_enabled())

    def _bound_flag(self) -> bool | None:
        """引导流程的绑定态：走 :func:`views.binding_state`——**不许有第二个判定源**（#9）。"""
        from .views import binding_state

        return binding_state(self.snapshot)[0]

    def _upstream_count(self) -> int:
        sections = self.snapshot.sections
        plan = sections.get("token_plan") if isinstance(sections.get("token_plan"), Mapping) else {}
        rows = plan.get("upstreams")
        return len(rows) if isinstance(rows, list) else 0

    def _onboarding_move(self, step: int, *, skip: bool = False) -> ActionResult:
        store = self._onboarding_store()
        if store is None:
            return ActionResult("引导状态不可用（没有本机配置目录）", ok=False)
        state = store.load()
        if skip:
            state = store.skip_step(step, state)
        state = store.touch_step(step, state)
        self.onboarding_step = step
        self.refresh(sections=("account", "overview"))
        label = ("已跳过第 " + str(step) + " 步" if skip else "第 " + str(step) + " 步")
        return ActionResult(label + "（进度只记在本机 desktop/onboarding.json，跳过不写凭据）",
                            effect="refresh")

    def _act_onboarding_next(self, *, confirm=None) -> ActionResult:
        current = self.onboarding_step or 1
        panel_total = 3
        if current >= panel_total:
            self.onboarding_step = panel_total + 1
            store = self._onboarding_store()
            if store is not None:
                store.touch_step(panel_total + 1)
            return ActionResult("引导最后一步了：下面是完成页", effect="refresh")
        return self._onboarding_move(current + 1)

    def _act_onboarding_back(self, *, confirm=None) -> ActionResult:
        current = self.onboarding_step or 1
        return self._onboarding_move(max(1, current - 1))

    def _act_onboarding_skip(self, *, confirm=None) -> ActionResult:
        """「跳过这一步」：**任意步都可用**；写盘失败不阻断，只把话说清楚。"""
        current = self.onboarding_step or 1
        store = self._onboarding_store()
        saved = True
        if store is not None:
            saved = store.save(store.skip_step(current))
        self.onboarding_step = current + 1
        if saved and store is not None:
            store.touch_step(min(self.onboarding_step, 3))   # 进度只记 1..3
        self.refresh(sections=("account", "overview"))
        if not saved:
            return ActionResult("引导进度没存上（磁盘不可写），下次还会出现；本步已跳过",
                                ok=True, effect="refresh")
        return ActionResult("已跳过第 " + str(current) + " 步（进度只记在本机 "
                            "desktop/onboarding.json，跳过不写凭据）", effect="refresh")

    def _act_onboarding_skip_all(self, *, confirm=None) -> ActionResult:
        store = self._onboarding_store()
        if store is not None:
            store.skip_all()
        self.onboarding_step = None
        return ActionResult("已跳过首次引导：主界面照常可用；要再跑一次，"
                            "去「账户与安全 → 重新运行首次引导」（或 djb onboarding --reset）",
                            effect="refresh")

    def _act_onboarding_finish(self, *, confirm=None) -> ActionResult:
        store = self._onboarding_store()
        done = store.complete() if store is not None else None
        self.onboarding_step = None
        if done is None:
            return ActionResult("引导结束（进度未能写盘，下次启动可能还会出现）", ok=True,
                                effect="refresh")
        return ActionResult("引导完成：随时可在「账户与安全」重新运行", effect="refresh")

    def _act_onboarding_rerun(self, *, confirm=None) -> ActionResult:
        """「重新运行首次引导」（完成页与账户页共用）：清 dismissed、保留 completed 历史。"""
        store = self._onboarding_store()
        if store is None:
            return ActionResult("引导状态不可用（没有本机配置目录）", ok=False)
        state = store.load()
        state.dismissed_at = None
        store.save(state)
        self.onboarding_step = 1
        self.refresh(sections=("account",))
        return ActionResult("已重新开始首次引导（第 1 步，可随时跳过）", effect="refresh")

    def _act_account_rerun_onboarding(self, *, confirm=None) -> ActionResult:
        if not self.onboarding_enabled():
            return ActionResult("首次引导开关关闭（client.onboarding.enabled）："
                                "先 djb flags --enable client.onboarding.enabled 再重跑", ok=False)
        return self._act_onboarding_rerun(confirm=confirm)

    def _act_token_plan_discover(self, *, confirm=None) -> ActionResult:
        """第 2 步：``GET {base}/models`` 拉清单（**网络在 worker 线程**，主线程不等）。"""
        base_url = str(self.drafts.get("base_url") or "").strip()
        protocol = str(self.drafts.get("protocol") or "").strip()
        secret = str(self.drafts.get("upstream_secret") or "").strip()
        if not base_url:
            return ActionResult("先填「请求地址」（例如 https://api.openai.com/v1）", ok=False)
        hook = self.discover_via
        if hook is not None:
            try:
                if hook(base_url, protocol, secret):
                    return ActionResult("正在读取模型清单…（可以继续操作）", effect="refresh")
            except Exception:
                pass                                   # 异步通道坏了：退回同步，别把动作打崩
        return self.run_discover(base_url, protocol, secret)

    def run_discover(self, base_url: str, protocol: str, secret: str) -> ActionResult:
        """读取模型清单，**并把读到的清单落成一条 A1 上游**（worker 与无事件循环环境共用）。

        CR-20261119-CLIENT-TOKENPLAN-NOOP F1：0.3.10–0.3.13 只把清单放进内存
        （``datasource.discover_upstream_models`` 明写「不写盘」），桌面端从来没有调用过
        ``djb upstream add`` —— 于是模型表永远是空的、「保存这一行」永远置灰、客户点完
        只看到页面被清空。这里补上落地这一跳：密钥只走 stdin（``--secret-stdin``），
        不进 argv / 不进日志 / 不进报告。
        """
        fn = getattr(self.source, "discover_upstream_models", None)
        if not callable(fn):
            self.discover_message = ""
            return ActionResult("暂不可用（当前数据源不支持读取模型清单）", ok=False)
        try:
            result = fn(base_url, protocol, secret)
        except ProviderError as exc:
            self.discover_message = ""
            return ActionResult("读取失败：" + exc.reason, ok=False)
        except UsageError as exc:
            # 配置校验错误（例如 http:// 非回环、URL 带凭据）是**用户可改**的输入问题：
            # 旧实现落到下面 except Exception，只显示「读取失败（RelayError）」，把真正
            # 原因藏掉。这里把 DjbError.message 原样透出（校验文案不回显 URL/密钥）。
            note = str(exc.message or "").strip() or "请求地址或协议不合法"
            self.discover_message = ""
            self.connectivity = {
                "state": "fail", "target": _host_of(base_url),
                "text": "读取失败：" + note,
                "next": "按提示修正「请求地址 / 协议」后重试（未保存任何配置）",
                "at": _now_iso()}
            return ActionResult("读取失败：" + note, ok=False, effect="connectivity")
        except Exception as exc:
            self.discover_message = ""
            return ActionResult("读取失败（" + type(exc).__name__ + "）；未保存任何配置。",
                                ok=False)
        self.last_discover = result
        error = str((result or {}).get("error_class") or "")
        if error:
            self.discover_message = ""
            note = str((result or {}).get("note") or error)
            # 让失败结论留在页面上（第 3 步「联通性」字段），不能只闪一条 toast；
            # 同时把目标 host 写清楚，方便核对是不是填错了请求地址。
            self.connectivity = {
                "state": "fail", "target": _host_of(base_url),
                "text": "读取失败：" + note,
                "next": "核对请求地址（通常以 /v1 结尾）、密钥与网络后，点下面按钮重试",
                "at": _now_iso()}
            return ActionResult("读取失败：" + note, ok=False, effect="connectivity")
        total = int((result or {}).get("total") or 0)
        models = [str(row.get("model") or "") for row in (result or {}).get("models") or []
                  if str(row.get("model") or "")]
        head = ("读到 " + str(total) + " 个模型（能对上目录 "
                + str((result or {}).get("mapped") or 0) + " 个）。")
        target = _host_of(str((result or {}).get("base_url") or base_url))
        latency = (result or {}).get("latency_ms")
        took = (" / " + str(int(latency)) + " ms") if isinstance(latency, (int, float)) else ""
        if not models:
            self.discover_message = head + " 上游没有返回任何模型，未创建接入。"
            # 已经连通但 0 模型：不能保留旧的「连不上」失败态；按 _DISCOVER_NOTE 口径说明。
            self.connectivity = {
                "state": "idle", "target": target,
                "text": "已连通，但上游返回 0 个模型：检查这个 Key 的权限，或改用「手动填模型」。",
                "next": "检查这个 Key 的权限，或改用「手动填模型」",
                "at": _now_iso()}
            return ActionResult(self.discover_message, effect="refresh",
                                payload={"state": "done", "models": [], "forget": []})
        # 读到了模型 = 联通成功。必须覆盖旧 fail，否则重试成功后确认页仍判定「还没测通」。
        self.connectivity = {
            "state": "ok", "target": target,
            "text": "联通正常：读到 " + str(total) + " 个模型（能对上目录 "
                    + str((result or {}).get("mapped") or 0) + " 个）" + took,
            "next": "下一步：确认模型清单已保存，继续设置底价并确认开始共享",
            "at": _now_iso(), "total": total,
            "mapped": int((result or {}).get("mapped") or 0)}
        if isinstance(latency, (int, float)):
            self.connectivity["latency_ms"] = latency
        saved, forget = self._save_discovered_upstream(
            str((result or {}).get("base_url") or base_url),
            str((result or {}).get("protocol") or protocol), secret, models)
        self.discover_message = head + " " + saved
        if "失败" not in saved and "不可用" not in saved:
            self._resume_token_plan_auto()
        return ActionResult(self.discover_message, effect="refresh",
                            payload={"state": "done", "models": models, "forget": forget})

    # ── CR-20261119-CLIENT-TOKENPLAN-NOOP：把「读到的清单」落成一条 A1 上游
    def _upstream_endpoints(self) -> dict[str, str] | None:
        """本机已有上游的 ``base_url → id``；拿不到就 ``None``（宁可不动，也不重复添加）。"""
        if self.cli is None:
            return None
        try:
            payload = self.cli(["upstream", "list"])
        except Exception:                              # noqa: BLE001 - 读不到就当不可用
            return None
        rows = payload.get("upstreams") if isinstance(payload, Mapping) else None
        endpoints: dict[str, str] = {}
        for row in rows or []:
            if not isinstance(row, Mapping):
                continue
            base = str(row.get("base_url") or "").strip().rstrip("/")
            if base:
                endpoints[base] = str(row.get("id") or "")
        return endpoints

    def _cli_with_stdin(self, argv: Sequence[str], stdin_text: str) -> Mapping[str, Any]:
        """跑一条**需要 stdin** 的本机命令（密钥因此不出现在 argv 里）。"""
        runner = self.cli
        if runner is None:
            raise ProviderError("本机命令通道未接通")
        try:
            payload = runner(argv, stdin_text=stdin_text)
        except TypeError as exc:
            # 老注入点只收一个参数：**绝不**退化成把密钥塞进 argv。
            raise ProviderError("本机命令通道不支持安全写入密钥（不会把密钥放进命令行）") from exc
        return payload if isinstance(payload, Mapping) else {}

    def _save_discovered_upstream(self, base_url: str, protocol: str, secret: str,
                                  models: Sequence[str]) -> tuple[str, list[str]]:
        """把清单落成 A1 上游；返回（人话结论, 成功后要从表单里忘掉的字段）。"""
        base = str(base_url or "").strip().rstrip("/")
        existing = self._upstream_endpoints()
        if existing is None:
            return ("本机命令通道不可用：模型清单只显示，没有被保存（未创建上游）。", [])
        if base and base in existing:
            return ("这个请求地址已经接入过（" + existing[base]
                    + "），没有重复添加。", ["upstream_secret"])
        argv = ["upstream", "add", "--access", "A1", "--base-url", base,
                "--models", ",".join(str(item) for item in models),
                "--protocol", str(protocol or "openai-chat"),
                "--secret-stdin"]
        try:
            payload = self._cli_with_stdin(argv, str(secret or "") + "\n")
        except ProviderError as exc:
            return ("清单读到了，但保存接入失败：" + str(exc.reason)
                    + "（没有创建上游）。", [])
        upstream = payload.get("upstream")
        identifier = str(upstream.get("id") or "") if isinstance(upstream, Mapping) else ""
        declared = payload.get("declare")
        declared = declared if isinstance(declared, Mapping) else {}
        tail = ("已申报到云端" if declared.get("declared") else
                "暂未申报（" + str(declared.get("reason") or "服务端未确认") + "）")
        return ("已添加上游 " + (identifier or "（新）") + "（A1 · " + base + "）；"
                + tail + "。", ["upstream_secret"])

    def _act_token_plan_save_price(self, *, confirm=None) -> ActionResult:
        """第 3 步：把三价（或旧单价格）写进选中那一行（本地账本，不上报）。"""
        model = str(self.selected.get("token_plan") or "").strip()
        price = str(self.drafts.get("min_price") or "").strip()
        miss = str(self.drafts.get("price_in_cache_miss") or "").strip()
        hit = str(self.drafts.get("price_in_cache_hit") or "").strip()
        out = str(self.drafts.get("price_out") or "").strip()
        three = any((miss, hit, out))
        if not model:
            return ActionResult("先在上面的表格里选一行模型", ok=False)
        # RM-078（P0）：第 4 步的输入框在没选行/没预填时可能全空。旧逻辑会把「全空」
        # 当成「移除这一行价格」——客户只是想看看，点一下保存就把已有报价删了。
        # 现在：全空且这一行本来有价 → 明确拒绝，并告诉他删除不是保存的副作用。
        if not three and not price:
            try:
                existing = (self._bids().vector_prices() or {}).get(model) or {}
            except Exception:                          # 账本读不到就按「没有旧价」处理
                existing = {}
            if existing:
                return ActionResult(
                    "三价都是空：本次没有保存，也没有删除「" + model
                    + "」已有的价格。要改价请填未命中/命中/输出；"
                    "本次没有改动任何价格。",
                    ok=False)
            return ActionResult("三价都是空：没有可保存的价格（这一行仍未设价）", ok=False)
        # 2026-11-20 owner：**设价时必须提醒 15% 分成**。
        # 这里把三件事一次说清：最低价的含义（低于不成交）、高于时按最优价成交、
        # 平台费加在客户侧（你按报价结算）。费率来自 facts（服务端策略快照口径）。
        if confirm is not None and (three or str(price or "").strip()):
            fee, fee_mode, fee_source = self._service_fee_snapshot()
            quote_text = (("未命中 " + miss + " / 命中 " + hit + " / 输出 " + out)
                          if three else str(price).strip())
            source_note = ("" if fee_source == facts.SERVICE_FEE_SOURCE
                           else "，当前服务端快照=" + fee_source)
            text = ("保存「" + model + "」的三价 " + quote_text + " USD / 百万 token？\n\n"
                    "成交规则：低于这个价不成交；撮合到更高价时按**最优价**成交（你按成交价结算）。\n\n"
                    "平台服务费 " + format(facts.service_fee_percent(fee), "g") + "%"
                    "（fee_mode=" + fee_mode + "，" + str(fee) + "bp，以成交时服务端快照为准"
                    + source_note + "）：\n"
                    "    客户实付 = 你的报价 × " + format(1 + fee / 10000.0, "g") + "\n"
                    + (("    例：报价 " + str(price).strip() + " → 客户实付约 "
                        + facts.customer_pay_text(str(price).strip(), fee_bps=fee) + "\n\n")
                       if not three else "\n")
                    + "平台费不从你的报价里倒扣。")
            try:
                if not confirm(text):
                    return ActionResult("已取消保存（价格未变）", ok=False, effect="cancelled")
            except TypeError:                      # 测试里的 confirm 可能只收位置参数
                pass
        try:
            if three:
                saved = self._bids().set_prices(model, miss, hit, out)
            else:
                saved = {"price_out": self._bids().set_price(model, price)}
        except ValueError as exc:
            return ActionResult(str(exc), ok=False)
        except RuntimeError as exc:
            return ActionResult("保存失败：" + str(exc), ok=False)
        for key in ("min_price", "price_in_cache_miss", "price_in_cache_hit", "price_out"):
            self.drafts.pop(key, None)
        # 保存/移除都算业务成功：解除手动步骤锁，由推荐步决定下一步
        # （全部设完价 → 自动到第 5 步；还有未设价 → 留在第 4 步）。
        self._resume_token_plan_auto()
        if not any(saved.values()):
            return ActionResult("已移除「" + model + "」的底价（这一行不再申报）",
                                effect="refresh")
        if three:
            detail = ("未命中 " + str(saved.get("price_in_cache_miss"))
                      + " / 命中 " + str(saved.get("price_in_cache_hit"))
                      + " / 输出 " + str(saved.get("price_out")))
        else:
            detail = "输出 " + str(saved.get("price_out"))
        return ActionResult("已保存「" + model + "」三价：" + detail
                            + " USD / 百万 token（只在本机，未上报）", effect="refresh")

    def _act_token_plan_apply_suggested_price(self, *, confirm=None) -> ActionResult:
        """把云端建议价填进三价输入框（不落盘；用户仍需点保存并确认）。"""
        model = str(self.selected.get("token_plan") or "").strip()
        if not model:
            return ActionResult("先在上面的表格里选一行模型，再采用建议价", ok=False)
        plan = self.snapshot.get("token_plan")
        bids = plan.get("bids") if isinstance(plan, Mapping) else None
        cloud = bids.get("cloud") if isinstance(bids, Mapping) else None
        if not isinstance(cloud, Mapping) or str(cloud.get("state") or "") != "ok":
            return ActionResult("云端建议价暂缺（不补 0）：请手动填写三价，或稍后刷新再试",
                                ok=False)
        row = None
        for item in cloud.get("models") or []:
            if isinstance(item, Mapping) and str(item.get("model") or "") == model:
                row = item
                break
        values = _suggested_price_values(row)
        if not values:
            return ActionResult("「" + model + "」没有可用的云端建议价（不补 0）：请手动填写",
                                ok=False)
        return ActionResult(
            "已按云端建议价填入「" + model + "」：请核对三价后点「保存这一行价格」；"
            "灰色建议价不会自动提交。",
            effect="apply_price", payload=values)

    def _act_token_plan_goto_step_4(self, *, confirm=None) -> ActionResult:
        """#4（0.7.8）：第 3 步的「下一步：逐模型设置价格」→ 第 4 步（模型清单一屏）。"""
        return self._go_step(4)

    def _act_token_plan_apply_suggested_all(self, *, confirm=None) -> ActionResult:
        """#4（0.7.8 / 设计 04）：「按照推荐价格（全部）」——把云端建议价写进本机三价。

        只改**本机账本**（不自动上报），一次确认；没有建议价的模型跳过不动（不补 0）。
        """
        plan = self.snapshot.get("token_plan")
        bids = plan.get("bids") if isinstance(plan, Mapping) else None
        cloud = bids.get("cloud") if isinstance(bids, Mapping) else None
        if not isinstance(cloud, Mapping) or str(cloud.get("state") or "") != "ok":
            return ActionResult("云端建议价暂缺（不补 0）：请手动逐行填写三价，或稍后刷新再试",
                                ok=False)
        wanted: list[tuple[str, dict[str, str]]] = []
        for row in cloud.get("models") or []:
            if not isinstance(row, Mapping):
                continue
            model = str(row.get("model") or "").strip()
            values = _suggested_price_values(row)
            if model and values:
                wanted.append((model, values))
        if not wanted:
            return ActionResult("云端建议价里没有可用的模型（不补 0）：请手动填写", ok=False)
        fee_bps, _fee_mode, _fee_source = self._service_fee_snapshot()
        text = ("把 " + str(len(wanted)) + " 个模型的云端建议价写进本机三价？\n\n"
                + "、".join(model for model, _values in wanted[:8])
                + ("（等 " + str(len(wanted)) + " 个）" if len(wanted) > 8 else "") + "\n\n"
                + "只保存在本机账本，不会自动上报；平台服务费 "
                + format(facts.service_fee_percent(fee_bps), "g") + "%（"
                + str(fee_bps) + "bp，以成交时服务端快照为准）。")
        if confirm is not None and not confirm(text):
            return ActionResult("已取消：没有改动任何价格", ok=False, effect="cancelled")
        saved: list[str] = []
        skipped: list[str] = []
        try:
            book = self._bids()
            for model, values in wanted:
                miss = str(values.get("price_in_cache_miss") or "")
                hit = str(values.get("price_in_cache_hit") or "")
                out = str(values.get("price_out") or "")
                if not (miss and out):
                    skipped.append(model)
                    continue
                book.set_prices(model, miss, hit or "0", out)
                saved.append(model)
        except (ValueError, RuntimeError) as exc:
            return ActionResult("按建议价保存失败：" + str(exc), ok=False)
        if not saved:
            return ActionResult("云端建议价不完整（缺未命中或输出价）：没有改动任何价格",
                                ok=False)
        self._resume_token_plan_auto()
        return ActionResult("已按云端建议价写入 " + str(len(saved)) + " 个模型的三价（只在本机，"
                            + "未上报）" + (("；" + str(len(skipped)) + " 个缺建议价未改动")
                                          if skipped else ""), effect="refresh")

    def _act_token_plan_stop_share(self, *, confirm=None) -> ActionResult:
        """#4（0.7.8）：模型行内「停止共享」= 撤这一行的底价（不再申报；模型与上游不变）。"""
        model = str(self.selected.get("token_plan") or "").strip()
        if not model:
            return ActionResult("先在模型清单里选中一行，再点「停止共享」", ok=False)
        text = ("停止共享「" + model + "」？\n\n"
                "只会移除本机这一行的底价（下次上报不再带它，云端按 TTL 到期自动撤下）；"
                "模型与上游接入都保持不变，随时可以再设价恢复共享。")
        if confirm is not None and not confirm(text):
            return ActionResult("已取消：没有改动任何价格", ok=False, effect="cancelled")
        if self.cli is None:
            return ActionResult("本机命令通道未接通：没有改动任何价格", ok=False)
        try:
            self.cli(["bid", "remove", "--model", model, "--json"])
        except Exception as exc:                     # noqa: BLE001 - 失败要给人话
            return ActionResult("停止共享失败：" + str(exc) + "（价格未改动）", ok=False)
        self._resume_token_plan_auto()
        return ActionResult("已停止共享「" + model + "」：本机底价已移除（下次上报不再带它）",
                            effect="refresh")

    def _act_token_plan_remove_upstream(self, *, confirm=None) -> ActionResult:
        """#4（0.7.8 / 设计 04）：第 2 步底部「删除这个模型服务（停止共享）」。

        二次确认 → ``djb upstream remove --id … --yes``（删上游 + 本地凭据）。危险动作。
        """
        plan = self.snapshot.get("token_plan")
        upstreams = plan.get("upstreams") if isinstance(plan, Mapping) else None
        identifiers = [str(item.get("id") or "") for item in (upstreams or [])
                       if isinstance(item, Mapping) and item.get("id")]
        target = str(self.selected.get("token_plan_upstream") or "").strip()
        if target not in identifiers:
            target = identifiers[0] if len(identifiers) == 1 else ""
        if not target:
            return ActionResult("先选中要删除的那条模型服务（上游）；" +
                                ("有多条上游时必须先选中一条" if identifiers
                                 else "当前还没有已保存的模型服务"), ok=False)
        text = ("删除模型服务「" + target + "」？\n\n"
                "这会同时删除本机保存的密钥（凭据）与该上游的模型清单；"
                "它下面所有模型的共享都会停止，已上报的价格到期自动撤下。\n"
                "删掉后要重新填地址与密钥才能再共享（不可撤销）。")
        if confirm is not None and not confirm(text):
            return ActionResult("已取消：没有删除任何内容", ok=False, effect="cancelled")
        if self.cli is None:
            return ActionResult("本机命令通道未接通：没有删除任何内容", ok=False)
        try:
            self.cli(["upstream", "remove", "--id", target, "--yes"])
        except Exception as exc:                     # noqa: BLE001 - 失败要给人话
            return ActionResult("删除失败：" + str(exc) + "（上游未改动）", ok=False)
        self._resume_token_plan_auto()
        return ActionResult("已删除模型服务「" + target + "」（上游与本地凭据已删除）",
                            effect="refresh")

    def _act_token_plan_open_price_drawer(self, *, confirm=None) -> ActionResult:
        """第 3 步：打开当前行的三价抽屉（视图层 effect=price_drawer 渲染）。"""
        model = str(self.selected.get("token_plan") or "").strip()
        if not model:
            return ActionResult("先在上面的表格里选一行模型，再打开三价抽屉", ok=False)
        try:
            vector = (self._bids().vector_prices() or {}).get(model) or {}
        except Exception:
            vector = {}
        # #4（0.7.8 / 设计 04）：弹窗里每格右边给「建议 x」+「按照推荐价格」按钮用
        suggested: dict[str, str] = {}
        plan = self.snapshot.get("token_plan")
        bids = plan.get("bids") if isinstance(plan, Mapping) else None
        cloud = bids.get("cloud") if isinstance(bids, Mapping) else None
        if isinstance(cloud, Mapping) and str(cloud.get("state") or "") == "ok":
            for row in cloud.get("models") or []:
                if isinstance(row, Mapping) and str(row.get("model") or "") == model:
                    suggested = _suggested_price_values(row)
                    break
        return ActionResult("设置「" + model + "」的三价（未命中 / 命中 / 输出）。",
                            effect="price_drawer",
                            payload={"model": model,
                                     "price_in_cache_miss": str(vector.get("price_in_cache_miss") or ""),
                                     "price_in_cache_hit": str(vector.get("price_in_cache_hit") or ""),
                                     "price_out": str(vector.get("price_out") or ""),
                                     "suggested": suggested})

    def _act_token_plan_preview_report(self, *, confirm=None) -> ActionResult:
        """预览「将上报什么」：把本地账本摊成契约形状（不发请求）。"""
        book = self._bids()
        payload = book.report_payload(include_vectors=self.price_vector_enabled())
        models = payload.get("models") or []
        if not models:
            return ActionResult("本地还没有任何底价：先在表格里选行、填三价、保存", ok=False)
        try:
            vectors = book.vector_prices() if self.price_vector_enabled() else {}
        except Exception:
            vectors = {}
        lines = []
        for item in models[:6]:
            model = str(item.get("model"))
            vector = vectors.get(model) or {}
            if vector:
                lines.append(model + "=" + str(vector.get("price_in_cache_miss")) + "/"
                             + str(vector.get("price_in_cache_hit")) + "/"
                             + str(vector.get("price_out")))
            else:
                lines.append(model + "=" + str(item.get("min_price")))
        more = "（等 " + str(len(models)) + " 个）" if len(models) > 6 else ""
        return ActionResult("将上报 " + str(len(models)) + " 个模型的三价（未命中/命中/输出）："
                            + "、".join(lines) + more
                            + "；上报目标：" + " / ".join(payload.get("paths") or ())
                            + "（只预览，不会发送；点「上报到云端」才真正提交）",
                            payload={"state": "preview", "payload": payload})

    def _act_token_plan_confirm_open(self, *, confirm=None) -> ActionResult:
        """TOKENPLAN v1：打开独立确认页（不再用弹窗）。"""
        self.token_plan_confirm = True
        return ActionResult("已打开「确认开始共享」页：核对模型与价格后再确认。",
                            effect="refresh")

    def _act_token_plan_confirm_back(self, *, confirm=None) -> ActionResult:
        self.token_plan_confirm = False
        self._resume_token_plan_auto()
        return ActionResult("已返回第 5 步：开始共享。", effect="refresh")

    def _act_token_plan_confirm_share(self, *, confirm=None) -> ActionResult:
        """确认页的「确认开始共享」：弹**一次**「开始共享？」确认 → 一次性上报（#5）。

        设计 05 的入口：点「确认开始共享」→ 弹窗「开始共享？」（N 模型 · TTL · 可停止）→
        上报 → 进贡献显示页（第 6 屏）。在 Tk 里 ``confirm`` 就是模态确认框；
        没有 confirm 通道（单测/CLI）时保持旧的「直接上报」行为。
        """
        self.token_plan_confirm = False
        return self._act_token_plan_report(
            confirm=confirm if confirm is not None else (lambda _message: True),
            from_confirm_page=True)

    def _act_token_plan_report(self, *, confirm=None,
                               from_confirm_page: bool = False) -> ActionResult:
        """一次性上报逐模型底价（R8-F6）：预检 → 确认 → **交给 worker 真发**。

        决策（owner 2026-11-24）：一次性上报**不依赖** ``client.upstream.bid_report.enabled``
        ——该 flag 只管 daemon 自动续报。默认值保持不变；这里也不静默改任何开关。
        Tk 主线程只做本地预检 + 弹确认；HTTP 由 app 的 ``RefreshWorker`` 调
        :meth:`run_bid_report` 执行（单测/无窗口时调用方直接调后者）。
        """
        if self.tokenplan_ui_v2_enabled() and not from_confirm_page:
            self.token_plan_confirm = True
            return ActionResult("已打开「确认开始共享」页：核对模型与价格后再确认。",
                                effect="refresh")
        from .. import quotes as quotes_mod
        from ..config import GATEWAY_PLACEHOLDER, Paths, load_config
        from ..errors import UsageError
        from ..secure import CredentialStore
        from ..upstream import UpstreamManager
        from ..util import utcnow

        home = getattr(self.source, "_home", None)
        if not home:
            return ActionResult("本机配置目录不可用：无法确认网关地址与节点身份（未发送任何内容）",
                                ok=False)
        paths = Paths(str(home))
        try:
            config = load_config(paths)
        except Exception as exc:
            return ActionResult("本机配置读不到（" + type(exc).__name__
                                + "）：未发送任何内容", ok=False)
        gateway = str(getattr(config, "gateway_url", "") or "").strip()
        if not gateway or gateway == GATEWAY_PLACEHOLDER:
            return ActionResult("还没配置云端服务器地址：先到「接入配置」填好网关地址再上报"
                                "（未发送任何内容）", ok=False)
        if self._bound_flag() is not True:
            return ActionResult("节点还没绑定：先到「账户与安全」用网页端绑定码完成绑定，再上报"
                                "（未发送任何内容）", ok=False)
        credentials = CredentialStore(paths)
        if not credentials.client_key():
            return ActionResult("本机没有节点密钥（可能已在网页端解绑）：到「账户与安全」"
                                "重新绑定后再上报（未发送任何内容）", ok=False)
        book = self._bids()
        try:
            ledger = book.load()
        except Exception as exc:
            return ActionResult("本机底价账本读不到（" + type(exc).__name__
                                + "）：未发送任何内容", ok=False)
        if not ledger:
            text = ("本地还没有任何底价：先在表格里选模型、填价、点「保存这一行」，"
                    "再上报（未发送任何内容）")
            self.set_bid_report("fail", text)
            return ActionResult(text, ok=False)
        prices = {str(model): str(item["min_price"]) for model, item in ledger.items()}
        try:
            vectors = book.vector_prices() if self.price_vector_enabled() else {}
        except Exception:
            vectors = {}
        store = getattr(book, "store", None)
        if store is None:
            return ActionResult("本机数据库不可用：无法读取上游模型清单（未发送任何内容）",
                                ok=False)
        try:
            period = quotes_mod.resolve_period(config)
            plan = quotes_mod.plan_quotes(UpstreamManager(store, credentials),
                                          now=utcnow(), period_s=period, prices=prices,
                                          vectors=vectors)
        except UsageError as exc:
            text = ("发布周期 / TTL 配置不合法，本轮未发送：" + str(exc.message)
                    + "。先到「本机设置」修正 quotes.period_s / quotes.ttl_s 再试。")
            self.set_bid_report("fail", text)
            return ActionResult(text, ok=False)
        except Exception as exc:
            text = ("读取上游模型清单失败（" + type(exc).__name__
                    + "）：未发送任何内容；先点「刷新」确认本机数据可读。")
            self.set_bid_report("fail", text)
            return ActionResult(text, ok=False)
        rows = [row for row in plan.rows if row.model in prices]
        unmatched = sorted(set(prices) - {row.model for row in plan.rows})
        if not rows:
            text = self._bid_report_empty_text(plan, unmatched)
            self.set_bid_report("fail", text)
            return ActionResult(text, ok=False)
        message = self._bid_report_confirm_text(plan, rows, unmatched=unmatched,
                                                node_id=credentials.node_id(),
                                                period_s=period)
        try:
            approved = bool(confirm(message))
        except Exception:                              # 确认框坏了：宁可不发
            approved = False
        if not approved:
            return ActionResult("已取消上报（未发送任何内容）", ok=False, effect="cancelled")
        self.set_bid_report("running", "正在上报 " + str(len(rows)) + " 个模型到云端（TTL "
                            + str(plan.ttl_s) + "s）…", count=len(rows),
                            ttl_s=plan.ttl_s)
        return ActionResult("正在上报 " + str(len(rows)) + " 个模型到云端…"
                            "（可以继续操作，结果会留在本页）",
                            effect="bid_report", payload={"plan": plan})

    def run_bid_report(self, plan: Any) -> ActionResult:
        """**worker 侧**：把确认过的一轮报价逐条 POST（Tk 主线程绝不发 HTTP）。

        ``plan`` 是动作在确认时生成的 :class:`~djb_node.quotes.QuotePlan`：
        客户确认的就是这些行（不二次改价、不改条数）。这里只补一次凭据检查——
        从确认到发送之间可能刚好被解绑；失败也要给可执行的下一步。
        """
        from .. import quotes as quotes_mod
        from ..api import NodeApi
        from ..config import Paths, load_config
        from ..httpclient import HttpClient
        from ..secure import CredentialStore

        rows = list(getattr(plan, "rows", []) or [])
        ttl_s = int(getattr(plan, "ttl_s", 0) or 0)
        if not rows:
            text = "本轮没有可上报的模型（未发送任何内容）"
            self.set_bid_report("fail", text)
            return ActionResult(text, ok=False)
        home = getattr(self.source, "_home", None)
        if not home:
            text = "本机配置目录不可用：未发送任何内容"
            self.set_bid_report("fail", text)
            return ActionResult(text, ok=False)
        try:
            config = load_config(Paths(str(home)))
            credentials = CredentialStore(Paths(str(home)))
            client_key = credentials.require_client_key()
            node_id = credentials.node_id()
        except Exception as exc:
            text = ("上报失败：本机凭据/配置不可用（" + type(exc).__name__
                    + "）：到「账户与安全」重新绑定后再试（未发送任何内容）")
            self.set_bid_report("fail", text)
            return ActionResult(text, ok=False)
        try:
            api = NodeApi(config.gateway_url, client_key=client_key,
                          http=HttpClient(timeout=20.0))
            result = quotes_mod.publish(api, rows, node_id=node_id or None)
            try:
                quotes_mod.remember_fee_snapshot(
                    getattr(self._bids(), "store", None), result)
            except Exception:
                pass
        except Exception as exc:                       # 防御：publish 内部已按行隔离
            text = ("上报失败（" + type(exc).__name__ + "）：检查网络与「接入配置」里的"
                    "服务器地址后重试；已成功的条目不回滚，刷新可看云端状态。")
            self.set_bid_report("fail", text)
            return ActionResult(text, ok=False)
        text = self._bid_report_result_text(result, ttl_s=ttl_s)
        self.set_bid_report("ok" if result.ok else "fail", text,
                            count=result.total, created=result.created,
                            reused=result.reused, failed=result.failed)
        if result.ok:
            # #5（0.7.8 / 设计 05）：确认后上报成功 → 写 token_plan.contrib → 切第 6 屏
            # （「不再回推荐步」：直接落贡献显示页；数据只在内存，不改账本/契约）。
            self._mark_contrib_started(plan=plan, result=result)
            self._resume_token_plan_auto()
            self._go_step(6)
        return ActionResult(text, ok=result.ok)

    def _mark_contrib_started(self, *, plan: Any = None, result: Any = None) -> None:
        """#5（0.7.8）：记下「这一轮开始共享」——第 6 屏贡献显示页的状态源头。"""
        now = time.time()
        try:
            ttl_s = int(getattr(plan, "ttl_s", 0) or 0)
        except (TypeError, ValueError):
            ttl_s = 0
        models = [str(getattr(row, "model", "") or "")
                  for row in (getattr(plan, "rows", None) or [])]
        models = [name for name in models if name]
        expires_ts = 0.0
        raw = str(getattr(result, "expires_at", "") or "")
        if raw:
            from ..util import parse_iso
            moment = parse_iso(raw)
            if moment is not None:
                expires_ts = moment.timestamp()
        if expires_ts <= now:
            expires_ts = now + ttl_s
        auto = bool(self.auto_report_state().get("enabled"))
        self.token_plan_contrib = {
            "started_at": now, "published_at": now,
            "expires_at": expires_ts, "ttl_s": ttl_s,
            "models": models, "auto": auto,
            "paused": False, "stopped": False,
        }

    def set_bid_report(self, state: str, text: str, **extra: Any) -> None:
        """写一次性上报的界面状态（唯一来源；视图只读，状态条被刷新覆盖也不丢）。"""
        payload: dict[str, Any] = {"state": str(state), "text": str(text), "at": _now_iso()}
        for key, value in extra.items():
            if value is not None:
                payload[str(key)] = value
        self.bid_report = payload

    def _bid_report_empty_text(self, plan: Any, unmatched: Sequence[str]) -> str:
        """空计划的人话：列门控原因与未命中模型，**绝不说已上报**。"""
        skipped = getattr(plan, "skipped", {}) or {}
        text = "本轮没有可上报的模型（未发送任何内容）"
        if skipped:
            text += ("：门控跳过 " + str(sum(int(value) for value in skipped.values()))
                     + " 个模型——" + _skip_reason_text(skipped))
        if unmatched:
            preview = "、".join(str(name) for name in unmatched[:5])
            if len(unmatched) > 5:
                preview += " 等"
            text += ("；账本里有 " + str(len(unmatched)) + " 条底价没命中可公告模型："
                     + preview)
        text += "。先确认模型已启用、探针通过，并给对应模型设底价。"
        return text

    @staticmethod
    def _bid_report_confirm_text(plan: Any, rows: Sequence[Any], *,
                                 unmatched: Sequence[str] = (),
                                 node_id: str | None = None, period_s: int = 0) -> str:
        """确认弹窗：模型 + 底价 + TTL + 条数 + 被跳过 + 「只报这一次」。"""
        from datetime import datetime, timedelta
        from .views import mask_node_id

        ttl_s = int(getattr(plan, "ttl_s", 0) or 0)
        lines = ["即将把 " + str(len(rows)) + " 个模型的底价上报到云端"
                 + ("（节点 " + mask_node_id(node_id) + "）" if node_id else "") + "："]
        for row in rows[:4]:
            lines.append("  " + str(row.model) + " = " + _minor_price_text(row.price_min)
                         + " USD / 百万 token")
        if len(rows) > 4:
            lines.append("  … 等 " + str(len(rows)) + " 个模型（完整清单见「预览将上报的内容」）")
        lines.append("")
        bullets = ["共 " + str(len(rows)) + " 条报价 · 每 " + str(int(period_s or 0))
                   + "s 一轮，TTL " + str(ttl_s) + "s"
                   + ("（约到期 " + (datetime.now().astimezone()
                                     + timedelta(seconds=ttl_s)).strftime("%H:%M") + "）"
                      if ttl_s else "")]
        bullets.append("价格会进入撮合，到期自动撤下，不会自动续期")
        bullets.append("单条失败不影响其它模型（失败的会单独列出并给下一步）")
        if unmatched:
            preview = "、".join(str(name) for name in unmatched[:3])
            if len(unmatched) > 3:
                preview += " 等"
            bullets.append(str(len(unmatched)) + " 条底价本次不会上报"
                           "（未映射 / 停用 / 探针未通过 / 价格无效）：" + preview)
        skipped = getattr(plan, "skipped", {}) or {}
        if skipped:
            bullets.append("本轮门控跳过 " + str(sum(int(value) for value in skipped.values()))
                           + " 个模型：" + _skip_reason_text(skipped))
        bullets.append("本次只上报一次，不会打开自动上报（自动续报是另一个开关，默认关）")
        marks = "①②③④⑤⑥⑦"
        for index, bullet in enumerate(bullets):
            lines.append((marks[index] if index < len(marks) else "·") + " " + bullet)
        return "\n".join(lines)

    @staticmethod
    def _bid_report_result_text(result: Any, *, ttl_s: int) -> str:
        """结果人话：条数 / 新建·复用·失败 / 到期时刻 / 失败分类的下一步。"""
        from datetime import datetime, timedelta

        created = int(getattr(result, "created", 0) or 0)
        reused = int(getattr(result, "reused", 0) or 0)
        failed = int(getattr(result, "failed", 0) or 0)
        reported = created + reused
        head = (("已上报 " + str(reported) + " 个模型") if reported
                else "上报失败：没有模型上报成功")
        text = (head + "（新建 " + str(created) + " · 复用 " + str(reused)
                + " · 失败 " + str(failed) + "）")
        expiry = _clock_text(getattr(result, "expires_at", ""))
        if not expiry and ttl_s:
            expiry = (datetime.now().astimezone()
                      + timedelta(seconds=ttl_s)).strftime("%H:%M")
            text += "，有效期约至 " + expiry + "（TTL " + str(ttl_s) + "s）"
        else:
            text += "，有效期至 " + (expiry or "云端返回") + "（TTL " + str(ttl_s) + "s）"
        if reused:
            text += "；复用的报价云端不会续期，到期时间不变"
        if failed:
            classes: list[str] = []
            for item in getattr(result, "errors", []) or []:
                name = str(item.get("error") or "other")
                if name not in classes:
                    classes.append(name)
            steps = [_BID_REPORT_NEXT_STEP.get(name, _BID_REPORT_NEXT_STEP["other"])
                     for name in classes]
            text += "。失败 " + str(failed) + " 条" + ("：" + "；".join(steps) if steps else "")
        return text

    def auto_report_state(self) -> dict[str, Any]:
        """持续共享（daemon 自动续报）的本机开关状态；读不到就说读不到，不编。"""
        from .. import bids as bids_mod
        from .. import facts as facts_mod
        from ..config import Paths, load_config

        flag = facts_mod.UPSTREAM_BID_FLAG
        home = getattr(self.source, "_home", None)
        if not home:
            return {"state": "unknown", "enabled": False, "flag": flag,
                    "text": "本机配置目录不可用：无法确认持续共享开关"}
        try:
            config = load_config(Paths(str(home)))
            enabled = bool(bids_mod.report_enabled(config))
        except Exception as exc:                        # 配置坏了：不冒充已开启
            return {"state": "unknown", "enabled": False, "flag": flag,
                    "text": "持续共享状态读不到（" + type(exc).__name__ + "）"}
        return {"state": "on" if enabled else "off", "enabled": enabled, "flag": flag,
                "text": ("持续共享已开启：daemon 按本机三价自动续报；关掉开关或暂停接单即停"
                         if enabled else
                         "持续共享未开启：现在只能点「上报到云端」一次性上报，到期不续")}

    def _set_auto_report(self, enabled: bool) -> ActionResult:
        """写本机 flag（默认关，owner/expire/rollback 在 facts 里齐全）。"""
        from .. import facts as facts_mod
        from ..config import Paths, load_config, save_config

        home = getattr(self.source, "_home", None)
        if not home:
            return ActionResult("本机配置目录不可用：持续共享开关未改动", ok=False)
        try:
            config = load_config(Paths(str(home)))
            extra = dict(config.extra or {})
            flags = dict(extra.get("feature_flags") or {})
            flags[facts_mod.UPSTREAM_BID_FLAG] = bool(enabled)
            extra["feature_flags"] = flags
            config.extra = extra
            save_config(Paths(str(home)), config)
        except Exception as exc:                        # noqa: BLE001 - 配置坏了别打崩 UI
            return ActionResult("持续共享开关未改动（" + type(exc).__name__ + "）", ok=False)
        # 写盘 ≠ 运行中的 daemon 已换配置：有 CLI 通道就发一次热重载，没有就如实说重启生效。
        reload_note = "；daemon 重启后生效"
        if self.cli is not None:
            try:
                self.cli(["daemon", "reload"])
                reload_note = "；daemon 已热重载"
            except Exception:                           # noqa: BLE001 - 开关已落盘，重载失败不反悔
                reload_note = "；daemon 未重载（重启后生效）"
        if enabled:
            return ActionResult("已开启持续共享：daemon 会按本机三价自动续报；"
                                "暂停接单或关掉开关即停止" + reload_note + "。",
                                effect="refresh")
        return ActionResult("已关闭持续共享：不再自动续报；已发出的报价到期自动撤下"
                            + reload_note + "。", effect="refresh")

    def _act_token_plan_enable_auto_report(self, *, confirm=None) -> ActionResult:
        return self._set_auto_report(True)

    def _act_token_plan_disable_auto_report(self, *, confirm=None) -> ActionResult:
        return self._set_auto_report(False)

    def _act_token_plan_step(self, *, confirm=None) -> ActionResult:
        return ActionResult("向导步骤由 token_plan.step_N 设置。", ok=False)

    def _go_step(self, step: int) -> ActionResult:
        value = int(step)
        if value not in (0, 1, 2, 3, 4, 5, 6):
            return ActionResult("步骤只能是 0–6。", ok=False)
        if value == 0:
            # 「显示全部」不是手动锁步：只是展开完整页面，自动步骤仍可继续推荐/推进。
            self.token_plan_step = 0
            self.token_plan_step_explicit = False
            self.token_plan_show_all = True
        else:
            self.token_plan_step = value
            self.token_plan_step_explicit = True
            self.token_plan_show_all = False
        if value != 5:
            self.token_plan_confirm = False
        if value == 0:
            return ActionResult("已显示完整页面（不会锁住自动步骤）。", effect="refresh")
        if value == 6:
            return ActionResult("已回到贡献显示页（第 6 步）。", effect="refresh")
        return ActionResult("已切到第 " + str(value) + " 步（只显示这一步要填的内容）。",
                            effect="refresh")

    def _resume_token_plan_auto(self) -> None:
        """业务成功后解除手动步骤锁，让视图按状态重新推荐下一步（0.7.4）。"""
        self.token_plan_step_explicit = False
        self.token_plan_show_all = False
        self.token_plan_step = 0

    def _act_token_plan_step_1(self, *, confirm=None) -> ActionResult:
        return self._go_step(1)

    def _act_token_plan_step_2(self, *, confirm=None) -> ActionResult:
        return self._go_step(2)

    def _act_token_plan_step_3(self, *, confirm=None) -> ActionResult:
        return self._go_step(3)

    def _act_token_plan_step_4(self, *, confirm=None) -> ActionResult:
        return self._go_step(4)

    def _act_token_plan_step_5(self, *, confirm=None) -> ActionResult:
        return self._go_step(5)

    def _act_token_plan_step_all(self, *, confirm=None) -> ActionResult:
        return self._go_step(0)

    # ── #5（0.7.8 / 设计 05）：贡献显示页（第 6 屏）的 5 个动作 + 2 个兜底
    def _act_token_plan_contrib_show(self, *, confirm=None) -> ActionResult:
        """顶部第 6 颗 tab「⑥ 贡献显示」：回到贡献页（只在已经开始共享后存在）。"""
        if not self.token_plan_contrib:
            return ActionResult("还没开始共享：先在第 5 步点「确认开始共享」上报底价。",
                                ok=False)
        return self._go_step(6)

    def _act_token_plan_contrib_pause(self, *, confirm=None) -> ActionResult:
        """暂停共享：只停接新任务，不停服务（复用 yield 的 ``_control`` 路径，口径不分叉）。"""
        outcome = self._control("pause",
                                confirm if confirm is not None else (lambda _m: True))
        if outcome.ok and self.token_plan_contrib:
            self.token_plan_contrib["paused"] = True
            self.token_plan_contrib["stopped"] = False
        return outcome

    def _act_token_plan_contrib_resume(self, *, confirm=None) -> ActionResult:
        """继续共享：恢复用户暂停（与托盘/让路页同一个 ``_control("resume")``）。"""
        outcome = self._control("resume",
                                confirm if confirm is not None else (lambda _m: True))
        if outcome.ok and self.token_plan_contrib:
            self.token_plan_contrib["paused"] = False
        return outcome

    def _act_token_plan_contrib_extend(self, *, confirm=None) -> ActionResult:
        """立即续期：马上再报一轮（走一次性上报的预检 + 确认；成功会刷新到期时刻）。"""
        return self._act_token_plan_report(
            confirm=confirm if confirm is not None else (lambda _m: True),
            from_confirm_page=True)

    def _act_token_plan_contrib_stop(self, *, confirm=None) -> ActionResult:
        """停止共享：关持续共享（不续期）+ 暂停接单；已上报报价到期自动撤下。

        **诚实边界**：契约里没有「撤回报价」接口（不改契约），所以已发出的报价只能在
        TTL 到期后由云端撤下——文案如实说，不许假装立刻撤回。
        """
        text = ("停止共享？\n\n"
                "· 关闭持续共享（不再自动续期；本来没开就不动）\n"
                "· 暂停接新任务（在途任务按现有护栏处理，不停止服务）\n"
                "已上报的报价到期后由云端自动撤下（没有立即撤回的接口）；"
                "之后随时可以「重新开始共享」。")
        if confirm is not None and not confirm(text):
            return ActionResult("已取消：仍在共享（没有改动任何内容）", ok=False,
                                effect="cancelled")
        steps: list[str] = []
        if self.auto_report_state().get("enabled"):
            off = self._set_auto_report(False)
            steps.append("已关闭持续共享" if off.ok else ("持续共享没关成：" + off.message))
        paused = self._control("pause", lambda _m: True)
        steps.append("已暂停接新任务" if paused.ok
                     else ("暂停接单未确认（" + paused.message + "）"))
        if self.token_plan_contrib:
            self.token_plan_contrib["stopped"] = True
            self.token_plan_contrib["paused"] = False
            self.token_plan_contrib["auto"] = False
        return ActionResult("已停止共享：" + "；".join(steps)
                            + "。已上报的报价到期后自动撤下。", effect="refresh")

    def _act_token_plan_contrib_auto(self, *, confirm=None) -> ActionResult:
        """「持续共享（自动续期）」开关：与第 5 步的 enable/disable_auto_report 同一个写盘口。"""
        enabled = bool(self.auto_report_state().get("enabled"))
        result = self._set_auto_report(not enabled)
        if result.ok and self.token_plan_contrib:
            self.token_plan_contrib["auto"] = not enabled
        return result

    def _act_token_plan_contrib_retry(self, *, confirm=None) -> ActionResult:
        """离线 / 状态读不到时的「重试」：立刻重读状态（不动报价、不动账本）。"""
        self.request_refresh(None)
        return ActionResult("已重新读取状态：还是离线就按提示启动 daemon（本机设置 → 启动）。",
                            effect="refresh")

    def _act_token_plan_contrib_restart(self, *, confirm=None) -> ActionResult:
        """从「已停止 / 已到期」重新开始：清停止标记 → 回到第 5 步确认页（**不自动重发**）。"""
        if self.token_plan_contrib:
            self.token_plan_contrib["stopped"] = False
            self.token_plan_contrib["paused"] = False
        self.token_plan_step = 5
        self.token_plan_step_explicit = True
        self.token_plan_show_all = False
        self.token_plan_confirm = True
        return ActionResult("已回到第 5 步「确认开始共享」：核对后点「确认开始共享」才会重新上报"
                            "（不会自动重发）。", effect="refresh")

    def _act_token_plan_add_upstream(self, *, confirm=None) -> ActionResult:
        """E（RC14 IA 拆分）：「添加上游」不再跳到「本机设置」（那里根本不能加）。

        第 1 步就在本页下方「添加接入」（协议 / 请求地址 / 密钥 → 读取模型清单）。
        """
        return ActionResult("在下方「添加接入」填：协议 → 请求地址 → 密钥，再点「① 测试联通」→「② 保存链接」。",
                            effect="goto", payload="token_plan")

    def _act_token_plan_enable_relay(self, *, confirm=None) -> ActionResult:
        """一键开启 `client.relay.enabled`（默认关）。

        真机 2026-11-20：客户填好地址和 Key 点「读取模型清单」，CLI 明明回了
        「relay 接入开关关闭（默认关闭）…（本次未创建上游）」，GUI 却没有任何反馈，
        客户只会看到「点了没反应」。这里把开关做成页面上的一次点击，并把「开了什么、
        能不能回滚」一次讲清楚（flag 自带 owner/expire/rollback_rule）。
        """
        from .. import facts as facts_mod
        from ..config import Paths, load_config, save_config

        home = getattr(self.source, "_home", None)
        if not home:
            return ActionResult("本机配置目录不可用：无法开启中继接入", ok=False)
        try:
            config = load_config(Paths(str(home)))
            extra = dict(config.extra or {})
            flags = dict(extra.get("feature_flags") or {})
            if flags.get(facts_mod.RELAY_FLAG):
                return ActionResult("中继接入已经开着：直接点「② 保存链接」即可。",
                                    effect="refresh")
            flags[facts_mod.RELAY_FLAG] = True
            extra["feature_flags"] = flags
            config.extra = extra
            save_config(Paths(str(home)), config)
        except Exception as exc:                        # noqa: BLE001 - 配置坏了别打崩 UI
            return ActionResult("开启失败（" + type(exc).__name__ + "）；配置未改动", ok=False)
        return ActionResult("已开启中继接入（" + facts_mod.RELAY_FLAG
                            + "）：现在点「① 测试联通」→「② 保存链接」就能落地。",
                            effect="refresh")

    CONNECTIVITY_IDLE_TEXT = "还没测过：填好请求地址与密钥后点「① 测试联通」"

    @staticmethod
    def _connectivity_fingerprint(protocol: str, base_url: str, secret: str) -> str:
        """#4（0.7.8）：联通结果的「这一条」指纹（协议 + 请求地址 + 密钥）。

        设计 03：「改协议 / 地址 / 密钥任一字段 → 自动回到『还没测试过』」。
        只存 hash，不存密钥本身；指纹只活在本进程内存里。
        """
        raw = "\n".join((str(protocol or "").strip(), str(base_url or "").strip().rstrip("/"),
                         str(secret or "").strip()))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def connectivity_state(self) -> dict[str, Any]:
        """视图读的联通状态（永远有话说：没测过也有「下一步」）。"""
        state = dict(self.connectivity or {})
        if not state:
            return {"state": "idle", "text": self.CONNECTIVITY_IDLE_TEXT,
                    "next": "点上面「① 测试联通」即可（只探活，不保存）",
                    "at": "", "target": ""}
        # #4（0.7.8 / 设计 03）：字段改过 → 旧结果作废，回到「还没测试过」。
        # 没有草稿上下文（worker 直调 run_connectivity、或三个字段都空）时不判失效：
        # 否则「没填过草稿的直调」会被误判成「字段改过了」。
        if state.get("state") in ("ok", "fail") and state.get("fingerprint"):
            draft_protocol = str(self.drafts.get("protocol") or "").strip()
            draft_url = str(self.drafts.get("base_url") or "").strip()
            draft_secret = str(self.drafts.get("upstream_secret") or "").strip()
            if draft_protocol or draft_url or draft_secret:
                current = self._connectivity_fingerprint(draft_protocol, draft_url,
                                                         draft_secret)
                if current != str(state.get("fingerprint")):
                    return {"state": "idle", "text": "还没测试过（字段改过了）",
                            "next": "点密钥右边的「测试联通性」重新测一次（只探活，不保存）",
                            "at": "", "target": ""}
        return state

    def _act_token_plan_test_connectivity_inline(self, *, confirm=None) -> ActionResult:
        """#4（0.7.8）：密钥行内「测试联通性 / 重新测试 / 重试」——同一段实现、另一个按钮位。"""
        return self._act_token_plan_test_connectivity(confirm=confirm)

    def _act_token_plan_test_connectivity(self, *, confirm=None) -> ActionResult:
        """「测试联通性」：**先回状态、再干活**（R2.1 ③：点击 200ms 内必须有文字变化）。

        旧实现把网络调用放在 Tk 主线程里：点下去窗口就冻住，客户不知道点没点上（真机
        「点了没反应」）。现在两段式 —— 主线程只写状态 + 派发，网络在 worker 线程跑，
        结束时把结论写回同一份状态并让页面重画。
        """
        base_url = str(self.drafts.get("base_url") or "").strip()
        protocol = str(self.drafts.get("protocol") or "").strip()
        secret = str(self.drafts.get("upstream_secret") or "").strip()
        if not base_url:
            text = "先填「请求地址」（例如 https://api.openai.com/v1）"
            self.connectivity = {"state": "fail", "text": text, "target": "",
                                 "next": "填完再点「① 测试联通」；本机不会保存任何东西",
                                 "at": _now_iso()}
            return ActionResult(text, ok=False)
        fn = getattr(self.source, "discover_upstream_models", None)
        if not callable(fn):
            return ActionResult("暂不可用（当前数据源不支持联通测试）", ok=False)
        if str((self.connectivity or {}).get("state") or "") == "running":
            return ActionResult("正在测试这一条，稍等（结果出来会自动更新）", ok=True)
        fingerprint = self._connectivity_fingerprint(protocol, base_url, secret)
        payload = {"base_url": base_url, "protocol": protocol, "secret": secret,
                   "fingerprint": fingerprint}
        target = _host_of(base_url)
        self.connectivity = {"state": "running", "target": target,
                             "text": "进行中：正在连接 " + target + " …",
                             "next": "通常 10 秒内出结果；失败会给下一步（地址/密钥/协议）",
                             "at": _now_iso(), "fingerprint": fingerprint}
        via = self.connectivity_via
        started = False
        if via is not None:
            try:
                started = bool(via(payload))
            except Exception:                            # 通道坏了 → 回落同步
                started = False
        if not started:
            return self.run_connectivity(payload)        # 无 worker：同步跑一次（单测/无 Tk）
        return ActionResult("进行中：正在连接 " + target + " …", effect="connectivity",
                            payload=payload, fields={"base_url": ""})

    def run_connectivity(self, payload: Mapping[str, Any]) -> ActionResult:
        """worker 侧：真去探活 + 拉清单（**不写配置**），把结论翻成「结果 + 下一步」。"""
        base_url = str(payload.get("base_url") or "").strip()
        protocol = str(payload.get("protocol") or "").strip()
        secret = str(payload.get("secret") or "").strip()
        self._connectivity_fp = str(payload.get("fingerprint")
                                    or self._connectivity_fingerprint(protocol, base_url, secret))
        target = _host_of(base_url)
        fn = getattr(self.source, "discover_upstream_models", None)
        if not callable(fn):
            return self._finish_connectivity("fail", target, "暂不可用（当前数据源不支持联通测试）",
                                             "换一台已接通的机器，或看 logs/djb.log")
        try:
            result = fn(base_url, protocol, secret) or {}
        except UsageError as exc:
            note = str(exc.message or "").strip() or "请求地址或协议不合法"
            return self._finish_connectivity(
                "fail", target, "联通失败：" + note,
                "按提示修正「请求地址 / 协议」后重试；未保存任何配置")
        except Exception as exc:                        # noqa: BLE001 - 失败要给人话
            return self._finish_connectivity(
                "fail", target, "联通失败（" + type(exc).__name__ + "）",
                "确认地址能从本机访问（代理/防火墙），再点一次；未保存任何配置")
        error = str(result.get("error_class") or "")
        if error:
            # 2026-11-20：真机上只显示「连不上」，看不出是 401、404 还是 TLS 失败。
            # 把错误类别与 HTTP 状态一起给人看，并落一条事件（不含密钥/地址正文）。
            status = result.get("http_status")
            extra = ("（" + error + ("" if status in (None, "") else " / HTTP " + str(status)) + "）")
            try:
                from ..logging_setup import event as _event
                _event("desktop.discover.failed", error_class=error,
                       http_status=status if status is not None else "")
            except Exception:
                pass
            return self._finish_connectivity(
                "fail", target, "联通失败：" + str(result.get("note") or error) + extra,
                _connectivity_next_step(error, status))
        total = int(result.get("total") or 0)
        mapped = int(result.get("mapped") or 0)
        latency = result.get("latency_ms")
        took = (" / " + str(int(latency)) + " ms") if isinstance(latency, (int, float)) else ""
        message = ("联通正常：读到 " + str(total) + " 个模型（能对上目录 "
                   + str(mapped) + " 个）" + took + "；还没保存，确认无误再点"
                   + "「② 保存链接」。")
        return self._finish_connectivity(
            "ok", target, message,
            "下一步：点「② 保存链接」把这些模型落成本地上游（这一步才写配置）",
            total=total)

    def _finish_connectivity(self, state: str, target: str, text: str, next_step: str,
                            **extra: Any) -> ActionResult:
        self.connectivity = {"state": state, "target": target, "text": text,
                             "next": next_step, "at": _now_iso(),
                             "fingerprint": str(getattr(self, "_connectivity_fp", "") or
                                                (self.connectivity or {}).get("fingerprint")
                                                or ""),
                             **extra}
        # 2026-12-18 Windows 真机（CHG-20261217-07 F4）：worker 结束时只写 connectivity
        # 不改 message → 成功后没有 sticky error 兜底，_update_status() 拿旧 message
        # （「进行中：正在连接 …」）把 toast 盖掉，状态栏永远停在「进行中」。
        # 同步路径由 action() 写 self.message = result.message，这里对齐同一口径。
        self.message = text
        if state == "ok":
            self._resume_token_plan_auto()
        return ActionResult(text, ok=(state == "ok"), effect="connectivity",
                            payload={"state": state})

    def _act_token_plan_bind_node(self, *, confirm=None) -> ActionResult:
        """绑定只有**一个**入口（「账户与安全」）；这里只负责把客户送过去。"""
        return ActionResult("已切到「账户与安全」：绑定 / 解绑 / 收款地址都在那一页。",
                            effect="goto", payload="account")

    def _act_access_goto_account(self, *, confirm=None) -> ActionResult:
        return ActionResult("绑定、解绑与 USDT 收款地址都在「账户与安全」页。",
                            effect="goto", payload="account")

    def _act_account_submit_payout(self, *, confirm=None) -> ActionResult:
        """账户页的「提交收款地址」（唯一位）；实现与旧的 ``access.submit_payout`` 同一段。"""
        return self._act_access_submit_payout(confirm=confirm)

    def _act_token_plan_refresh(self, *, confirm=None) -> ActionResult:
        """G2-3（RC14 P0）：三个域一起刷，走 worker；``apply_refresh`` 按 section 合并，
        **不整表替换**（否则正在看的那一列会被半截数据顶掉）。"""
        if self.request_refresh(("status", "token_plan", "receipts")):
            return ActionResult("正在刷新 Token Plan…（可以继续拖动/切页）",
                                effect="refresh")
        return ActionResult(self.message, effect="refresh")

    def _act_yield_tier(self, *, confirm=None) -> ActionResult:
        """#10（0.7.8）：点档位卡即切——读**被点的那一档**（表格选中行），确认 → 写 → 回读。

        和 ``yield.apply_mode`` 的差别只在入口：旧入口要「先选行、再点全局按钮」两步，
        卡片上点哪一档就是哪一档（单片确认框「切到 全速？」）；写入/回读/回滚同一段实现。
        """
        label = str(self.selected.get("yield") or "").strip()
        if not label:
            return ActionResult("先点一下要切的档位（全速 / 均衡 / 省心），再确认。", ok=False)
        return self._switch_yield_preset(label, confirm)

    def _act_yield_refresh(self, *, confirm=None) -> ActionResult:
        """「刷新状态」：重拉 status + yield（重连 daemon；失败保留上一次结果）。"""
        if self.request_refresh(("status", "yield")):
            return ActionResult("正在刷新接单状态…", effect="refresh")
        return ActionResult("已刷新接单状态。", effect="refresh")

    def _act_yield_control_console(self, *, confirm=None) -> ActionResult:
        """开关关/过期的「去网页端打开控制开关 ↗」：只打开网页端，不改本机任何状态。"""
        return ActionResult("网页端：" + facts.WEB_CONSOLE_URL, effect="open_url",
                            payload=facts.WEB_CONSOLE_URL)

    def _act_yield_apply_mode(self, *, confirm=None) -> ActionResult:
        """RC15-039 #17：切档 = 二次确认 → 写本机配置 → **回读 daemon** → 不一致就写回原档。

        口径（owner 2026-11-16 D-1）：档位只有全速/均衡/省心；``paused`` 是状态不是档位；
        回读不一致 = 失败（要出声），并回到原档。0.7.8 起界面走 ``yield.tier``（#10），
        这条旧入口保留给旧脚本/旧测试。
        """
        label = str(self.selected.get("yield") or "").strip()
        if not label:
            return ActionResult("先在表格里选中一档（全速 / 均衡 / 省心），再点「切到选中的档位」。",
                                ok=False)
        return self._switch_yield_preset(label, confirm)

    def _switch_yield_preset(self, label: str, confirm: Callable[[str], bool] | None) -> ActionResult:
        """切档的共用实现（``yield.tier`` / ``yield.apply_mode`` 同一段）：确认 → 写 → 回读。"""
        preset = YIELD_PRESET_BY_LABEL.get(label)
        if preset is None:
            return ActionResult("选中的行不是档位（" + label + "）；档位未改动。", ok=False)
        # 复核 M6：**确认框之前**先读真原档（本机配置），不能拿快照当"原来的档"——
        # 回读失败要写回的就是这个值，快照落后一格就会把客户档位静默改成第三个值。
        before = self.profile_preset()
        if before and before == preset:
            return ActionResult("已经是「" + label + "」档，不用切换。", ok=False)
        if self.cli is None:
            return ActionResult("暂不可用（本机命令通道未接通）；档位未改动。", ok=False)
        # 「全速」在本机命令里叫「全力以赴」：只有两者不同名时才补这一句，否则读着像口吃
        target = ("「" + label + "」" if label == preset
                  else "「" + label + "」（" + preset + "）")
        rollback = ("切完会回读 daemon 确认，回读不一致就退回原来的档位。"
                    if before else
                    "切完会回读 daemon 确认；现在读不到原来的档位，回读不一致时**不会**替你"
                    "回写（需要你手动再选一次）。")
        if not confirm("把档位切到" + target + "？\n\n"
                       "写的是本机配置里的档位；在跑的任务不会被打断、daemon 不会重启。"
                       + rollback):
            return ActionResult("已取消切换（档位未改动）。", ok=False, effect="cancelled")
        try:
            self.cli(["limits", "--preset", preset])
        except ProviderError as exc:
            return ActionResult("档位未切换：" + exc.reason + "（本机配置未改动）", ok=False)
        except Exception as exc:
            return ActionResult("档位未切换（" + type(exc).__name__ + "）；本机配置未改动。",
                                ok=False)
        readback = self.current_preset(fresh=True)
        if readback == preset:
            self.preset_readback = preset
            self.refresh(sections=("status", "yield"))
            return ActionResult("已切到「" + label + "」：写的是 " + preset
                                + "，daemon 回读也是 " + preset + "。", effect="refresh")
        # 回读不到（daemon 没跑 / 没给 profile）**不是**成功；不一致则回到原档
        self.preset_readback = ""                 # 没回读成功 → 别处不许出现「已回读」
        restored, note = self._restore_preset(before)
        if readback:
            head = ("切档未生效：写入的是 " + preset + "，daemon 回读却是 " + readback
                    + "。界面按回读显示，")
        else:
            head = "已写入 " + preset + "，但回读不到 daemon 的档位（daemon 可能没在运行），"
        self.refresh(sections=("status", "yield"))
        return ActionResult(head + note, ok=False, effect="refresh")

    def profile_preset(self) -> str:
        """本机配置里**当前**的档位：`djb limits --json`（离线可读本机 profile，不依赖 daemon）。

        为什么不能拿快照当"原来的档"：快照是上一次取数的结果，可能落后几十秒甚至更久；
        回写原档时用它，会把客户从「省心」静默改成快照里的「均衡」（复核 M6 实测）。
        读不到就给空字符串——调用方据此**不回写**并明说，绝不猜一个值写下去。
        """
        if self.cli is None:
            return ""
        try:
            payload = self.cli(["limits", "--json"])
        except Exception:                            # noqa: BLE001 - 读不到就返回空，不冒充
            return ""
        profile = payload.get("profile") if isinstance(payload, Mapping) else None
        preset = profile.get("preset") if isinstance(profile, Mapping) else ""
        return str(preset or "")

    def current_preset(self, *, fresh: bool = False) -> str:
        """当前档位：默认读快照；``fresh=True`` 时**重新问一次 daemon**（回读用）。

        读不到就给空字符串——绝不拿上一次的值冒充回读结果。
        """
        if fresh:
            if self.cli is None:
                return ""
            try:
                payload = self.cli(["status"])
            except Exception:
                return ""
            profile = payload.get("profile") if isinstance(payload, Mapping) else None
            return str((profile or {}).get("preset") or "")
        section = self.snapshot.get("yield")
        return str(section.get("preset") or "") if isinstance(section, Mapping) else ""

    def _restore_preset(self, before: str) -> tuple[bool, str]:
        """回读不一致时写回原档（原档未知就不猜着写）。返回（是否写回，给人看的一句话）。"""
        if before not in set(YIELD_PRESET_BY_KEY.values()):
            return False, "原档位未知，没有替你回写；请手动选一次正确的档位。"
        try:
            self.cli(["limits", "--preset", before])
        except Exception as exc:                    # noqa: BLE001 - 回写失败也要说清楚
            return False, ("写回原档「" + before + "」也失败了（" + type(exc).__name__
                           + "）；请手动选一次。")
        return True, "已写回原来的「" + before + "」档。"

    def _act_yield_pause(self, *, confirm=None) -> ActionResult:
        return self._control("pause", confirm)

    def _act_yield_resume(self, *, confirm=None) -> ActionResult:
        return self._control("resume", confirm)

    def _control(self, action: str, confirm: Callable[[str], bool]) -> ActionResult:
        channel = self.control
        if channel is None:
            return ActionResult("暂不可用（控制通道未接通：需要 daemon 运行）", ok=False)
        outcome = channel.control(action, confirm)
        self.refresh(sections=("status", "yield"))
        return ActionResult(outcome.message, ok=outcome.verified, effect="control",
                            payload=outcome.state)

    def _act_account_logout(self, *, confirm=None) -> ActionResult:
        """登出 = 解绑节点（服务端吊销 + 本机清凭据）。必须二次确认，失败不动凭据。"""
        account = self.snapshot.get("account")
        security = account.get("security") if isinstance(account, Mapping) else None
        node_id = str((security or {}).get("node_id") or "") if isinstance(security, Mapping) else ""
        if not node_id:
            return ActionResult("尚未登录节点，无需登出。", ok=False)
        if not confirm("登出会解绑节点并清除本机密钥，daemon 需要重新配对才能接单。确认登出？"):
            return ActionResult("已取消登出（本机凭据未改动）。", ok=False, effect="cancelled")
        if self.cli is None:
            return ActionResult("暂不可用（本机命令通道未接通）；本机凭据未改动。", ok=False)
        try:
            payload = self.cli(["auth", "--unbind", "--yes"])
        except ProviderError as exc:
            return ActionResult("登出未成功：" + exc.reason + "；本机凭据未改动。", ok=False)
        except Exception as exc:
            return ActionResult("登出未成功（" + type(exc).__name__ + "）；本机凭据未改动。",
                                ok=False)
        if isinstance(payload, Mapping) and payload.get("ok") is False:
            return ActionResult("登出未成功：" + str(payload.get("error") or "服务端拒绝")
                                + "；本机凭据未改动。", ok=False)
        self.request_refresh(None)
        return ActionResult("已登出：节点已解绑、本机密钥已清除；重新配对后才能接单。",
                            effect="refresh")

    # ── R8（F1）：节点密钥被云端撤销后的自动恢复（界面状态机，一次点击只试一次）
    def _binding_key_invalid(self) -> bool:
        """快照是否已经说明「本机节点密钥失效」：daemon 暂停原因或凭据状态。

        只是**读取本机快照**（不发请求）：daemon 心跳遇 401 会把 reason 落成
        ``credential_invalid``；云端明确回 ``client_key_revoked`` 时也可能标记
        ``security.key_state=revoked``。两者任一命中都先恢复密钥，再谈绑定。
        """
        status = self.snapshot.get("status")
        # 真实 daemon/cli status 载荷用 ``reason``；``reason_code`` 仅旧/测试形状。
        reason_code = ((status.get("reason_code") or status.get("reason"))
                       if isinstance(status, Mapping) else None)
        if str(reason_code or "") == "credential_invalid":
            return True
        account = self.snapshot.get("account")
        security = account.get("security") if isinstance(account, Mapping) else None
        return str((security or {}).get("key_state") or "") == "revoked"

    def recover_binding(self) -> ActionResult:
        """自动恢复节点密钥：调本机命令 ``auth --recover``（只调一次，不循环）。

        恢复期间 ``binding_recovery="recovering"``：视图据此显示「节点密钥已失效，
        正在自动恢复…」并把绑定按钮置灰。成功 → 清状态、回到绑定输入；失败 →
        ``"failed"`` + 「点此重试 / 到网页端解绑后重新绑定」。
        """
        if self.binding_recovery == "recovering":
            return ActionResult(BIND_RECOVERING_TEXT, ok=False)
        if self.cli is None:
            return self._binding_recovery_failed("本机命令通道未接通")
        self.binding_recovery = "recovering"
        self.binding_recovery_reason = ""
        self.message = BIND_RECOVERING_TEXT
        try:
            payload = self.cli(["auth", "--recover"])
        except Exception as exc:                          # noqa: BLE001 - 文案要收敛
            return self._binding_recovery_failed(_recovery_reason(exc))
        if isinstance(payload, Mapping) and payload.get("ok") is False:
            return self._binding_recovery_failed(str(payload.get("error") or "云端暂不可用"))
        self.binding_recovery = ""
        self.binding_recovery_reason = ""
        # RM-090 D1：recover 成功后必须**连 status 域一起刷**。只刷 account 时，快照里
        # status.reason 仍是 credential_invalid → `_binding_key_invalid()` 永真 →
        # 下一次点「手输绑定码/在浏览器确认绑定」又被打回 auth --recover（真机 5 连）。
        self.request_refresh(("account", "status"))
        return ActionResult(BIND_RECOVER_SUCCESS_TEXT, effect="refresh")

    def _binding_recovery_failed(self, reason: Any) -> ActionResult:
        text = _recovery_cause(reason)
        self.binding_recovery = "failed"
        self.binding_recovery_reason = text
        # effect=refresh：失败态也要**立刻**重画（字段 + 两条下一步按钮）；
        # 否则 app 只在成功时重画，客户要点一次刷新才看得到恢复按钮。
        return ActionResult(BIND_RECOVER_FAILED_TEMPLATE.format(reason=text),
                            ok=False, effect="refresh")

    def _act_account_bind_recover(self, *, confirm=None) -> ActionResult:
        """「点此重试」：只再试一次自动恢复（不做无限重试）。"""
        return self.recover_binding()

    def _act_account_recover_open_web(self, *, confirm=None) -> ActionResult:
        """「到网页端解绑后重新绑定」：把客户送到网页端（不在客户端里清任何凭据）。"""
        return ActionResult(
            "网页端：" + facts.WEB_CONSOLE_URL + " → 共享算力 → 节点与绑定："
            "先解绑这台电脑，再生成新的绑定码回来粘贴。",
            effect="open_url", payload=facts.WEB_CONSOLE_URL)

    def _act_account_bind(self, code: str | None = None, *, confirm=None) -> ActionResult:
        """绑定网页端：取一次性码 → ``djb auth --bind <码>`` → 刷新快照。

        ``code`` 可显式传入（测试 / 调用方已有码）；为 ``None`` 时走 ``ask_code`` 输入框。
        绑定码只进子进程参数，不进日志、不回显到状态栏。
        R8（F1）：密钥已知失效时**先恢复密钥**（恢复成功后回到绑定输入，不拿旧码硬试）。
        """
        if self._binding_key_invalid():
            return self.recover_binding()
        if code is None:
            if self.ask_code is None:
                return ActionResult("暂不可用（没有绑定码输入通道）", ok=False)
            code = self.ask_code()
        code = str(code or "").strip()
        if not code:
            return ActionResult("已取消绑定（没有输入绑定码）。", ok=False, effect="cancelled")
        if self.cli is None:
            return ActionResult("暂不可用（本机命令通道未接通）；绑定未执行。", ok=False)
        # 2026-11-18 owner 要求：**已经绑在这个账户上**要有一句「本来就绑着」的提醒，
        # 而不是和首绑成功一模一样。绑之前先记一眼当前绑定态（纯本地读快照，不发请求）。
        was_bound, bound_at = self._bound_before_bind()
        try:
            payload = self.cli(["auth", "--bind", code])
        except ProviderError as exc:
            reason = str(exc.reason or "")
            recovered = self._recover_after_bind_failure(reason)
            if recovered is not None:
                return recovered
            return ActionResult("绑定未成功："
                                + public_reason(reason, default="云端拒绝了这次绑定")
                                + _bind_failure_hint(reason)
                                + "；本机凭据未改动。", ok=False)
        except Exception as exc:
            return ActionResult("绑定未成功（" + type(exc).__name__ + "）；本机凭据未改动。",
                                ok=False)
        if isinstance(payload, Mapping) and payload.get("ok") is False:
            reason = str(payload.get("error") or "服务端拒绝")
            recovered = self._recover_after_bind_failure(reason)
            if recovered is not None:
                return recovered
            return ActionResult("绑定未成功："
                                + public_reason(reason, default="云端拒绝了这次绑定")
                                + _bind_failure_hint(reason)
                                + "；本机凭据未改动。", ok=False)
        self.request_refresh(None)
        self._resume_token_plan_auto()
        if was_bound:
            return ActionResult(_bind_already_bound_message(bound_at), effect="refresh")
        # D6（2026-11-18）：绑定**不含**收款地址。客户把地址填在同一页，绑定成功后以为
        # 地址也一起提交了，结果云端仍是「尚未提交」。绑定成功的这句话必须把两件事分开。
        return ActionResult("已绑定网页端；daemon 会用新凭据重新上线。"
                            "（USDT 收款地址是**另一件事**：在本页「③ 提交 USDT 收款地址」"
                            "里单独点一次「提交收款地址到云端」才生效）", effect="refresh")

    def _recover_after_bind_failure(self, reason: str) -> ActionResult | None:
        """绑定失败若是「密钥已失效」→ 转入自动恢复；其余失败仍走原来的下一步文案。

        CLI 自己也会在 401 client_key_revoked 上恢复一次；这里兜的是另一种情况：
        恢复失败 / 老版本 CLI / 云端在心跳后才标记失效。**只再试一次**，不做循环。
        """
        text = str(reason or "")
        if "自动恢复失败" in text:
            tail = text.split("自动恢复失败：", 1)[-1]
            return self._binding_recovery_failed(tail.split("；", 1)[0])
        lowered = text.lower()
        if "client_key_revoked" in lowered or "40102" in lowered or "节点密钥已失效" in text:
            return self.recover_binding()
        return None

    def _bound_before_bind(self) -> tuple[bool, str]:
        """读「绑之前」的绑定态：``(是否已绑, bound_at 原文)``；读不到就当没绑。"""
        try:
            access = self.snapshot.get("access") or {}
            binding = access.get("binding") or {}
            bound = bool(binding.get("bound")) or str(binding.get("state") or "") == "bound"
            return bound, str(binding.get("bound_at") or "")
        except Exception:
            return False, ""

    def _act_account_open_web(self, *, confirm=None) -> ActionResult:
        """在系统浏览器打开网页端（只给地址与动作，不在 controller 里碰 GUI）。"""
        return ActionResult("网页端：" + facts.WEB_CONSOLE_URL, effect="open_url",
                            payload=facts.WEB_CONSOLE_URL)

    def select_row(self, view_key: str, key: str) -> None:
        """记住当前视图选中的行（第一列文本）；动作据此作用于「这一条」。"""
        if key:
            self.selected[str(view_key)] = str(key)
        else:
            self.selected.pop(str(view_key), None)

    # ── 收据校验：拉云端单条 + 与本机密封缓存逐字段比对
    def _act_receipts_verify(self, *, confirm=None) -> ActionResult:
        receipts = self.snapshot.get("receipts")
        rows = receipts.get("rows") if isinstance(receipts, Mapping) else None
        rows = [row for row in (rows or []) if isinstance(row, Mapping)]
        if not rows:
            return ActionResult("暂不可用（列表里没有收据可校验）", ok=False)
        ident = str(self.selected.get("receipts") or "")
        if not ident:
            return ActionResult("先在列表里选中一条收据，再点「校验收据」。", ok=False)
        local_row = next((row for row in rows
                          if str(row.get("receipt_id") or row.get("id") or "") == ident), None)
        if local_row is None:
            return ActionResult("选中的收据不在当前页（刷新后再试）。", ok=False)
        fetch_local = getattr(self.source, "local_receipt", None)
        fetch_cloud = getattr(self.source, "cloud_receipt", None)
        if fetch_local is None or fetch_cloud is None:
            return ActionResult("暂不可用（数据源未提供校验收据能力）", ok=False)
        try:
            local = fetch_local(ident)
        except ProviderError as exc:
            return ActionResult("暂不可用（" + exc.reason + "）", ok=False)
        try:
            cloud = fetch_cloud(ident)
        except ProviderError as exc:
            return ActionResult("暂不可用（" + exc.reason + "）", ok=False)
        if local is None:
            return ActionResult("本机没有这条收据的缓存（可能已过期清理）；云端状态："
                                + str(cloud.get("state") or "—") + "。", ok=False)
        differences = _receipt_differences(local, local_row, cloud)
        provider_key, key_source = self._receipt_provider_key_info()
        sig_differences, sig_notes, sig_blocked = _receipt_provider_signature_check(
            local, cloud, provider_key, key_source)
        differences.extend(sig_differences)
        if not differences:
            if sig_blocked:
                return ActionResult("无法验证：" + "；".join(sig_notes) + "。",
                                    ok=False, effect="verify")
            note = ("（" + "；".join(sig_notes) + "）") if sig_notes else ""
            return ActionResult("已验证：云端与本机一致（收据 " + ident + "，状态 "
                                + str(cloud.get("state") or "—") + "）" + note + "。",
                                effect="verify")
        detail = "；".join(field + " 本机=" + mine + " 云端=" + theirs
                           for field, mine, theirs in differences[:4])
        more = "" if len(differences) <= 4 else ("；另有 " + str(len(differences) - 4) + " 处不同")
        return ActionResult("不一致：" + detail + more + "。", ok=False, effect="verify")

    def _receipt_provider_key_info(self) -> tuple[bytes | None, str]:
        """取本机供方验签密钥（只读，绝不在校验路径生成新密钥）。"""
        for attr in ("provider_signing_key_info", "receipt_signing_key_info"):
            fetch = getattr(self.source, attr, None)
            if callable(fetch):
                try:
                    value = fetch()
                except Exception:
                    continue
                if isinstance(value, tuple) and len(value) == 2:
                    key, source = value
                    if isinstance(key, str):
                        key = key.encode("utf-8")
                    if key is None or isinstance(key, (bytes, bytearray)):
                        return (bytes(key) if key is not None else None,
                                str(source or "none"))
                if isinstance(value, (bytes, bytearray)):
                    return bytes(value), "node"
                if isinstance(value, str):
                    return value.encode("utf-8"), "node"
        fetch = getattr(self.source, "provider_signing_key", None)
        if callable(fetch):
            try:
                value = fetch()
            except Exception:
                value = None
            if isinstance(value, (bytes, bytearray)):
                return bytes(value), "node"
            if isinstance(value, str):
                return value.encode("utf-8"), "node"
        home = getattr(self.source, "_home", None)
        if home:
            try:
                from ..config import Paths
                from ..secure import CredentialStore
                return CredentialStore(Paths(str(home))).provider_signing_key_info()
            except Exception:
                return None, "none"
        return None, "none"

    # ── 收益明细导出（本地 CSV，不联网）
    def _act_earnings_export(self, *, confirm=None) -> ActionResult:
        earnings = self.snapshot.get("earnings")
        rows = [row for row in ((earnings or {}).get("payouts") or [])
                if isinstance(row, Mapping)] if isinstance(earnings, Mapping) else []
        if not rows:
            return ActionResult("暂不可用（没有可导出的记录）", ok=False)
        if self.save_path is None:
            return ActionResult("暂不可用（没有可用的保存对话框）", ok=False)
        default = "djb-earnings-" + time.strftime("%Y%m%d-%H%M", time.localtime(time.time())) + ".csv"
        target = self.save_path(default)
        if not target:
            return ActionResult("已取消导出（未生成文件）。", ok=False, effect="cancelled")
        header = ("时间", "任务", "请求", "收据", "Token", "金额")
        lines = [",".join(header)]
        for row in rows:
            lines.append(",".join(_csv_cell(value) for value in (
                row.get("created_at") or row.get("recorded_at") or "—",
                row.get("task_id") or "—", row.get("id") or "—",
                row.get("receipt_id") or "—", row.get("tokens") or "—",
                row.get("amount") or "—")))
        text = "\ufeff" + "\r\n".join(lines) + "\r\n"      # BOM 让 Excel 认 UTF-8
        try:
            path = Path(str(target))
            path.parent.mkdir(parents=True, exist_ok=True)
            # Windows 的文本模式会把 \n 再翻成 \r\n；text 里已经是 \r\n，
            # 不关掉就会变成 \r\r\n，回读 splitlines() 多数出空行（真机 2 行→5 行）。
            with path.open("w", encoding="utf-8", newline="") as handle:
                handle.write(text)
            written = path.read_bytes().decode("utf-8").splitlines()
        except OSError as exc:
            return ActionResult("导出失败（" + type(exc).__name__ + "）；未生成完整文件。", ok=False)
        counted = max(0, len(written) - 1)
        if counted != len(rows):
            return ActionResult("导出校验失败：写入 " + str(counted) + " 行，应为 "
                                + str(len(rows)) + " 行。", ok=False)
        return ActionResult("已导出 " + str(counted) + " 行到 " + str(target)
                            + "（回读 " + str(counted) + " 行一致）。", effect="export",
                            payload=str(target))

    # ── 更新（G4 / RC14 P0）
    def _update_manager(self) -> Any:
        """造一个 UpdateManager：注入了工厂用工厂，否则按 home 现装（与 CLI 同参数）。"""
        factory = self.update_factory
        if factory is not None:
            return factory()
        # 没有工厂时按数据源的 home 现装；数据源没 home（假源/演示源）就**报错而不是**
        # 退回 ``resolve_home(None)``——那会去读客户真机的 ~/.djb（S3 的老坑）。
        home = getattr(self.source, "home", None)
        if home is None:
            raise RuntimeError("找不到本机配置目录（数据源没有 home）")
        from ..update import open_manager
        return open_manager(home)

    def _act_update_check(self, *, confirm=None) -> ActionResult:
        """「检查更新」：**必须走 worker**（网络 15 s + 签名校验）。

        接了异步通道（``update_via``）就派出去、立刻返回「正在检查…」；没有事件循环
        （截图脚本 / 单测）时原地同步跑一次——动作不许因为「没 worker」变成空操作。
        """
        cached = self._snapshot
        if cached is not None and getattr(cached, "source", "") == "demo":
            # 演示数据不联网（截图基线要确定性）；也绝不落到客户真机的 ~/.djb 上
            return ActionResult("演示数据：不联网检查更新（真实客户端会核对清单并校验签名）。",
                                ok=False, effect="update", payload={"state": "no_source"})
        hook = self.update_via
        if hook is not None:
            try:
                started = hook("check")
            except Exception:                      # 异步通道坏了 → 回落同步
                started = False
            if started:
                return ActionResult("正在检查更新…（联网核对清单 + 校验签名，通常几秒）",
                                    effect="update", payload={"state": "checking"})
        return self.run_update_check()

    def run_update_check(self) -> ActionResult:
        """同步执行检查（**只能在 worker 线程或测试里调**），结果落 ``last_update``。"""
        try:
            manager = self._update_manager()
            result = dict(manager.check() or {})
        except Exception as exc:                   # 未初始化 / 库坏 / 配置坏
            result = {"state": "offline", "current_version": None,
                      "message": "本机更新检查不可用（" + type(exc).__name__ + "："
                                 + str(exc)[:80] + "）"}
        self.last_update = result
        action = self.update_result_to_action(result)
        # 2026-12-18 真机（CHG-20261218-01 F-04）：worker 结束只写 last_update、不改
        # message → 粘住的失败提示 120 s 退场后，_status_line() 又拿「正在检查更新…（…）」
        # 当常驻状态（和 _finish_connectivity 同一类坑）。结束时把 message 对齐到结果。
        self.message = action.message
        return action

    @staticmethod
    def update_result_to_action(result: Mapping[str, Any]) -> ActionResult:
        """``check()`` 结果 → 一句可执行的话（九状态全覆盖，见 ``update.STATE_GUIDANCE``）。"""
        from ..update import guidance
        info = guidance(dict(result or {}))
        text = info["title"]
        if info["detail"]:
            text += "（" + info["detail"] + "）"
        text += " — 下一步：" + info["next"]
        return ActionResult(text, ok=bool(info["ok"]), effect="update",
                            payload=dict(result or {}))

    def _act_update_apply(self, *, confirm=None) -> ActionResult:
        """「下载更新包」：二次确认后走 worker（下载 + 校验 + 落到版本目录；**不换装**）。

        与 CLI ``djb update --apply`` 同一条代码路径；桌面端**永不自动装**。
        """
        if confirm is not None and not confirm(
                "现在下载并校验更新包？\n"
                "当前版本不会被自动替换（安装器尚未上线），下载后按提示手动安装。\n"
                "（校验失败会自动拒绝，版本不变）"):
            return ActionResult("已取消安装（版本未变）。", ok=False, effect="cancelled")
        hook = self.update_via
        if hook is not None:
            try:
                started = hook("apply")
            except Exception:
                started = False
            if started:
                return ActionResult("正在下载并校验更新包…（签名与哈希校验，完成后给出安装路径）",
                                    effect="update", payload={"state": "applying"})
        return self.run_update_apply()

    def run_update_apply(self) -> ActionResult:
        """同步执行安装（worker 线程/测试用）；结果同 ``check()`` 的形状 + ``installed``。"""
        try:
            manager = self._update_manager()
            result = dict(manager.apply() or {})
        except Exception as exc:
            result = {"state": "failed_verify", "installed": False,
                      "message": "安装失败（" + type(exc).__name__ + "：" + str(exc)[:80] + "）"}
        self.last_update = result
        if result.get("installed"):
            version = str(result.get("version") or "")
            where = ""
            try:
                paths = self._update_manager().paths
                where = "安装包：" + os.path.join(str(paths.versions_dir), version, "artifact.bin") + "；"
            except Exception:                          # 取不到路径不影响主结论
                where = ""
            action = ActionResult("已下载待安装 " + version
                                  + "（校验通过；安装器上线前不自动换装，重启不改变运行版本）。"
                                  + where + "当前运行的仍是原版本。",
                                  ok=True, effect="update", payload=result)
        else:
            state = str(result.get("state") or "")
            reason = str(result.get("message") or "更新器没有给出原因（state=" + state + "）")
            action = ActionResult("未安装：" + reason, ok=False, effect="update", payload=result)
        self.message = action.message
        return action

    def _act_update_download(self, *, confirm=None) -> ActionResult:
        """「去下载页手动下载」：只在 ``no_artifact`` 时出现（本平台没发包 ≠ 没有更新）。"""
        url = str(facts.WEB_CONSOLE_URL or "").rstrip("/") + facts.UPDATE_DOWNLOAD_PATH
        return ActionResult("在浏览器打开下载页：" + url, effect="open_url", payload=url)

    # 未接线动作：如实说，不假装成功
    def _act_account_enable_2fa(self, *, confirm=None) -> ActionResult:
        """兜底：界面上这颗按钮已经是**禁用态**（并写明为什么），正常路径点不到。

        G1-2 口径：本机不代理 2FA 绑定（TOTP 的 enroll/confirm 只在网页控制台），
        所以正确做法是「禁用 + 灰字原因 + 旁边给一个真能打开控制台的按钮」，
        而不是让客户点了才看到「暂不可用」。
        """
        return ActionResult("暂不可用（2FA 只能在网页控制台开启）；本机未做任何改动。", ok=False)

    def _act_account_open_2fa_page(self, *, confirm=None) -> ActionResult:
        """G1-2：2FA 的**真入口**——用系统浏览器打开控制台的安全页（TOTP enroll/confirm）。

        地址来自 ``facts.WEB_CONSOLE_URL``（``DJB_WEB_CONSOLE`` 可覆盖）；渲染层
        ``_open_url`` 会再校验协议头，配错域名时**报错而不是静默**。
        """
        url = str(facts.WEB_CONSOLE_URL or "").rstrip("/") + facts.WEB_CONSOLE_SECURITY_PATH
        return ActionResult("在浏览器打开控制台安全页：" + url, effect="open_url",
                            payload=url)

    # ── 筛选
    def set_log_level(self, level: str) -> View:
        self.log_level = str(level or "all")
        return self.current()

    def _act_access_toggle_auto_refresh(self, *, confirm=None) -> ActionResult:
        """自动刷新开关：真关（不是画个开关）。``effect="access"`` 让本页重画回读新状态。"""
        raw = str(self.drafts.pop("auto_refresh", "") or "").strip().lower()
        if raw not in ("on", "off", "true", "false", "1", "0"):
            return ActionResult("开关没生效：没拿到目标状态（" + (raw or "空") + "）", ok=False)
        self.auto_refresh = raw in ("on", "true", "1")
        if not self.auto_refresh:
            return ActionResult("自动刷新已关闭：数据只在你点「刷新」时更新"
                                "（并记在 desktop-prefs.json，下次启动仍然关闭）",
                                effect="access")
        return ActionResult("自动刷新已打开：页面可见时每 10 秒、最小化或空闲 60 秒"
                            "自动取一次本机数据", effect="access")

    #: #9（0.7.8）：收据筛选的白名单（未知值明确拒绝，不静默退回「全部」）
    RECEIPT_TIME_OPTIONS = ("today", "7d", "30d", "all")
    RECEIPT_STATE_OPTIONS = ("all", "settled", "rejected", "expired")
    RECEIPT_CHECK_OPTIONS = ("all", "match", "mismatch", "unverified")

    def _act_receipts_filter(self, *, confirm=None) -> ActionResult:
        """收据页筛选（``Filter`` 选中/搜索回车即生效）：**全部本机过滤**，不发请求。

        筛选值只存本机视图状态（``receipt_filters``），不是配置草稿——用完即 pop。
        """
        current = dict(self.receipt_filters or {"time": "7d", "state": "all",
                                                "check": "all", "model": "all", "q": ""})
        for name in ("time", "state", "check", "model", "q"):
            draft_key = "receipts_" + name
            if draft_key in self.drafts:
                current[name] = str(self.drafts.pop(draft_key) or "").strip()
        if current.get("time") not in self.RECEIPT_TIME_OPTIONS:
            return ActionResult("筛选没生效：不认识的时间范围「" + str(current.get("time")) + "」",
                                ok=False)
        if current.get("state") not in self.RECEIPT_STATE_OPTIONS:
            return ActionResult("筛选没生效：不认识的状态「" + str(current.get("state")) + "」",
                                ok=False)
        if current.get("check") not in self.RECEIPT_CHECK_OPTIONS:
            return ActionResult("筛选没生效：不认识的校验结论「" + str(current.get("check")) + "」",
                                ok=False)
        self.receipt_filters = {"time": current["time"], "state": current["state"],
                                "check": current["check"],
                                "model": str(current.get("model") or "all"),
                                "q": str(current.get("q") or "")}
        view = self.current()
        rows = len(view.table.rows) if view.table is not None else 0
        return ActionResult("筛选已生效：本页 " + str(rows) + " 条收据（本机过滤，未重新请求）",
                            effect="filter")

    def _act_receipts_refresh(self, *, confirm=None) -> ActionResult:
        """「刷新（强制重拉）」：清掉收据 60 s 本机缓存 → 真重新请求云端 + 重读本机解密。"""
        invalidate = getattr(self.source, "invalidate_receipts_cache", None)
        if callable(invalidate):
            try:
                invalidate()
            except Exception:                      # pragma: no cover - 数据源不实现也无妨
                pass
        if self.request_refresh(("receipts",)):
            return ActionResult("正在刷新收据（强制重拉：清掉 60 秒缓存）…", effect="refresh")
        return ActionResult("已刷新收据（强制重拉）。", effect="refresh")

    def _act_logs_filter(self, *, confirm=None) -> ActionResult:
        """日志级别筛选（``Filter`` 选中即生效）：只改本页显示，**不碰日志文件**。

        级别不在白名单 → 明确拒绝（不静默退回「全部」：那会让客户以为筛选生效了）。
        """
        level = str(self.drafts.get("log_level") or "").strip()
        if level not in ("all",) + tuple(LOG_LEVELS):
            return ActionResult("筛选没生效：不认识的日志级别「" + (level or "（空）") + "」",
                                ok=False)
        self.drafts.pop("log_level", None)          # 视图状态，不是要写进配置的草稿
        view = self.set_log_level(level)
        rows = len(view.table.rows) if view.table is not None else 0
        if level == "all":
            return ActionResult("已显示全部级别：本页 " + str(rows)
                                + " 行（日志文件未改动）", effect="filter")
        return ActionResult("筛选只看 " + level + "：本页 " + str(rows)
                            + " 行（日志文件未改动）", effect="filter")

    def status_line(self) -> str:
        """状态栏文案：daemon 状态 + 让路 + 最近一次消息。"""
        status = self.snapshot.get("status")
        if isinstance(status, Unavailable):
            state_text = status.text
        elif isinstance(status, Mapping):
            from ..gui.state import STATE_LABELS
            state_text = STATE_LABELS.get(str(status.get("state")), "状态未知")
        else:
            state_text = "暂不可用"
        prefix = "【演示数据】" if getattr(self.snapshot, "source", "") == "demo" else ""
        return prefix + "daemon：" + state_text + "    ·    " + self.message


def secret_hint(value: str) -> str:
    """给 UI 的占位提示（永不回显原值）。"""
    return mask_secret(value) if value else "未设置"

# ─────────────────────────────────────────────────────────────── 小工具（导出 / 校验）
def _csv_cell(value: Any) -> str:
    """CSV 单元格：含逗号/引号/换行就加引号转义（不改变内容）。"""
    text = str(value if value is not None else "—")
    if any(char in text for char in (',', '"', '\n', '\r')):
        return '"' + text.replace('"', '""') + '"'
    return text


def _local_hash(receipt: Mapping[str, Any]) -> str:
    """本机 sig_provider 的摘要前 8 位（与云端 ``hash`` 同一脱敏口径）。"""
    signature = str(receipt.get("sig_provider") or "")
    digest = signature.rsplit(":", 1)[-1].strip()
    return digest[:8] if len(digest) >= 8 else ""


def _amount_text(value: Any) -> str:
    """十进制字符串 → micro-USD 显示文本（≥2 位、≤6 位、去尾零）；算不出给空串。"""
    try:
        micro = round(float(str(value)) * 1_000_000)
    except (TypeError, ValueError):
        return ""
    whole, frac = divmod(abs(micro), 1_000_000)
    text = f"{frac:06d}".rstrip("0")
    return ("-" if micro < 0 else "") + f"{whole}." + text.ljust(2, "0")


def _receipt_differences(local: Mapping[str, Any], cloud_row: Mapping[str, Any],
                         cloud_status: Mapping[str, Any]) -> list[tuple[str, str, str]]:
    """本机密封收据 vs 云端（列表行 + 单条状态）逐字段比对；只比对两边都有的字段。"""
    differences: list[tuple[str, str, str]] = []

    def compare(name: str, mine: Any, theirs: Any) -> None:
        mine_text = str(mine if mine not in (None, "") else "")
        theirs_text = str(theirs if theirs not in (None, "") else "")
        if mine_text and theirs_text and mine_text != theirs_text:
            differences.append((name, mine_text, theirs_text))

    compare("receipt_id", local.get("receipt_id"), cloud_row.get("receipt_id")
            or cloud_status.get("receipt_id"))
    compare("task_id", local.get("task_id"), cloud_row.get("task_id"))
    # W4 cloud ReceiptStatus 加性字段：规范字段原样返回时逐字段比对（逐字，不规整）
    local_fields = _local_canonical_fields(local)
    cloud_fields = _cloud_canonical_fields(cloud_status)
    if local_fields and cloud_fields:
        seen = {field for field, _mine, _theirs in differences}
        for name in facts.RECEIPT_CANONICAL_FIELDS:
            if name in seen:
                continue
            compare(name, local_fields.get(name), cloud_fields.get(name))

    mine_hash = _local_hash(local)
    # 云端 ``hash`` 只给前 8 位 + …（脱敏，完整签名不出库），所以只能拿它去比本机的前缀
    cloud_hash = str(cloud_row.get("hash") or "").rstrip("…").strip().lower()
    if mine_hash and cloud_hash and not mine_hash.lower().startswith(cloud_hash):
        differences.append(("hash", mine_hash[:len(cloud_hash)] + "…", cloud_hash + "…"))

    price = local.get("price") if isinstance(local.get("price"), Mapping) else {}
    mine_amount = _amount_text(price.get("amount"))
    # 正式字段 revenue_micro；缺了回落 revenue_minor（同值同列，允许的回落）
    cloud_revenue = cloud_row.get("revenue_micro")
    if not isinstance(cloud_revenue, int):
        cloud_revenue = cloud_row.get("revenue_minor")
    if not isinstance(cloud_revenue, int):
        cloud_revenue = cloud_status.get("price_micro")
    theirs_amount = (_amount_text(int(cloud_revenue) / 1_000_000)
                     if isinstance(cloud_revenue, int) else "")
    if mine_amount and theirs_amount and mine_amount != theirs_amount:
        differences.append(("金额", mine_amount, theirs_amount))
    return differences


def _local_canonical_fields(receipt: Mapping[str, Any]) -> dict[str, str] | None:
    """本机收据的 6 个规范字段（原样字符串）；字段不全/旧缓存缺 usage 时返回 None。"""
    from ..outbox import canonical_fields_of

    try:
        fields = canonical_fields_of(dict(receipt))
    except Exception:
        return None
    out: dict[str, str] = {}
    for name in facts.RECEIPT_CANONICAL_FIELDS:
        value = fields.get(name)
        if not isinstance(value, str) or not value:
            return None
        if "\n" in value or "\r" in value:
            return None
        out[name] = value
    return out


def _cloud_canonical_fields(cloud_status: Mapping[str, Any]) -> dict[str, str] | None:
    """从云端单条状态提取 6 个规范字段（兼容顶层字段 / canonical_fields 容器）。

    云端当前（0.7.4 前）不返回这些字段 → 返回 None，调用方按「无法云端复算」处理，
    不把缺字段误报成不一致。W4 交付的 ``ReceiptStatus`` 是顶层原样字符串字段
    （receipt_id/task_id/access/usage_amount/usage_unit/price_amount）。
    """
    container = cloud_status.get("canonical_fields")
    if isinstance(container, Mapping):
        source: Mapping[str, Any] = container
    elif isinstance(container, (list, tuple)) and len(container) == len(facts.RECEIPT_CANONICAL_FIELDS):
        source = dict(zip(facts.RECEIPT_CANONICAL_FIELDS, container))
    else:
        source = cloud_status
    out: dict[str, str] = {}
    for name in facts.RECEIPT_CANONICAL_FIELDS:
        value = source.get(name)
        if value in (None, "") and name == "receipt_id":
            value = cloud_status.get("receipt_id")
        if not isinstance(value, str) or not value:
            return None
        if "\n" in value or "\r" in value:
            return None
        out[name] = value
    return out


def _signature_brief(value: Any) -> str:
    """签名脱敏摘要（只示前 8 位 hex，不把完整签名写进消息/日志）。"""
    text = str(value or "")
    if not text:
        return "缺失"
    if ":" in text:
        prefix, body = text.split(":", 1)
        return prefix + ":" + body[:8] + ("…" if len(body) > 8 else "")
    return text[:8] + ("…" if len(text) > 8 else "")


def _cloud_signature_alg(cloud_status: Mapping[str, Any]) -> str:
    raw = ""
    for key in ("signature_alg", "sig_alg", "signature_algorithm"):
        value = cloud_status.get(key)
        if isinstance(value, str) and value.strip():
            raw = value.strip()
            break
    if not raw:
        signature = cloud_status.get("sig_provider")
        if isinstance(signature, str) and ":" in signature:
            raw = signature.split(":", 1)[0]
    normalized = raw.lower().replace("_", "-") if raw else facts.RECEIPT_SIGNATURE_ALG
    if normalized in ("hmac-sha256", "hmacsha256", "sha256-hmac"):
        return facts.RECEIPT_SIGNATURE_ALG
    return normalized


def _receipt_provider_signature_check(
        local: Mapping[str, Any], cloud_status: Mapping[str, Any],
        provider_key: bytes | None, key_source: str,
) -> tuple[list[tuple[str, str, str]], list[str], bool]:
    """本机复算供方 HMAC-SHA256（6 规范字段）并与本机/云端签名比对。

    只验证供方（本机）签名；平台/需方签名（``sig_consumer``）不在本机独立验证
    ——本机没有需方密钥，不能宣称已验证需方签名。云端若返回规范字段 + ``sig_provider``
    （W4 ReceiptStatus 加性字段），用本机节点密钥复算云端签名；旧云端无这些字段时
    如实注明「无法做云端复算」，不静默当成验证过。
    """
    from ..outbox import signature as receipt_signature
    from ..util import constant_time_equals

    differences: list[tuple[str, str, str]] = []
    notes: list[str] = []
    blocked = False
    local_fields = _local_canonical_fields(local)
    cloud_fields = _cloud_canonical_fields(cloud_status)
    local_sig = str(local.get("sig_provider") or "")
    raw_cloud_sig = cloud_status.get("sig_provider")
    cloud_sig = raw_cloud_sig if isinstance(raw_cloud_sig, str) else ""
    alg = _cloud_signature_alg(cloud_status)
    if alg != facts.RECEIPT_SIGNATURE_ALG:
        differences.append(("签名算法", alg, facts.RECEIPT_SIGNATURE_ALG))
    if key_source == "local":
        notes.append("本机仍是旧版本地随机签名密钥（未保存注册下发的 signing_secret）")

    local_ok: bool | None = None
    if local_fields and local_sig:
        if provider_key is None:
            notes.append("本机没有签名密钥，未做供方 HMAC 复算")
        else:
            try:
                expected = receipt_signature(provider_key, local_fields)
                local_ok = constant_time_equals(expected, local_sig)
                if not local_ok:
                    differences.append(("供方签名（sig_provider）",
                                        _signature_brief(local_sig),
                                        "本机复算=" + _signature_brief(expected)))
            except Exception:
                notes.append("本机收据规范字段不完整，未做供方 HMAC 复算")

    cloud_ok: bool | None = None
    if cloud_fields and cloud_sig:
        if provider_key is None:
            blocked = True
            notes.append("本机没有签名密钥，无法复算云端供方签名（sig_provider）")
        else:
            try:
                expected_cloud = receipt_signature(provider_key, cloud_fields)
                cloud_ok = constant_time_equals(expected_cloud, cloud_sig)
                if not cloud_ok:
                    differences.append(("云端供方签名（sig_provider）",
                                        _signature_brief(cloud_sig),
                                        "本机复算=" + _signature_brief(expected_cloud)))
            except Exception:
                notes.append("云端规范字段不可用，未能复算云端供方签名")
    elif cloud_fields and not cloud_sig:
        notes.append("云端返回了规范字段但缺 sig_provider，无法复算云端供方签名")
    elif cloud_sig and not cloud_fields:
        notes.append("云端只返回 sig_provider 未返回规范字段，无法复算云端供方签名")
        if local_sig and cloud_sig != local_sig:
            differences.append(("sig_provider（云端/本机）",
                                _signature_brief(local_sig),
                                _signature_brief(cloud_sig)))
        elif provider_key is None:
            blocked = True

    if local_ok is True:
        notes.append("已本机复算供方 HMAC（HMAC-SHA256 / 6 规范字段）")
    if cloud_ok is True:
        notes.append("已用本机节点密钥复算云端 sig_provider 一致")
    if not cloud_fields and not cloud_sig:
        if local_fields and local_sig:
            notes.append("云端未返回规范字段/sig_provider（旧接口），无法做云端复算")
        else:
            notes.append("双方未提供完整规范字段/签名，未做 HMAC 复算；"
                         "云端未返回规范字段/sig_provider")
    notes.append("平台/需方签名（sig_consumer）无法在本机独立验证")
    return differences, notes, blocked


def _fee_bps_value(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if 0 <= value <= 10000 else None
    if isinstance(value, str):
        text = value.strip()
        if text.lstrip("+-").isdigit():
            number = int(text)
            return number if 0 <= number <= 10000 else None
    return None


def _parse_fee_snapshot(value: Any) -> tuple[int, str, str] | None:
    """解析服务端费率快照（多种形状容错）：(fee_bps, fee_mode, source)。"""
    if isinstance(value, Mapping):
        bps = None
        mode_raw: Any = None
        source_raw: Any = None
        for key in ("fee_bps", "service_fee_bps", "platform_fee_bps",
                    "billing_service_fee_bps"):
            if key in value:
                bps = _fee_bps_value(value.get(key))
                if bps is not None:
                    break
        for nested_key in ("fee", "service_fee", "billing", "pricing"):
            nested = value.get(nested_key)
            if not isinstance(nested, Mapping):
                continue
            if bps is None:
                for key in ("fee_bps", "bps", "service_fee_bps",
                            "platform_fee_bps"):
                    if key in nested:
                        bps = _fee_bps_value(nested.get(key))
                        if bps is not None:
                            break
            if mode_raw is None:
                mode_raw = nested.get("fee_mode") or nested.get("mode")
            if source_raw is None:
                source_raw = nested.get("source")
        if bps is None:
            return None
        if mode_raw is None:
            mode_raw = value.get("fee_mode") or value.get("mode")
        if source_raw is None:
            source_raw = value.get("source") or value.get("fee_source")
        mode = (str(mode_raw).strip().lower()
                if isinstance(mode_raw, str) and mode_raw.strip() else "add")
        source = (str(source_raw) if isinstance(source_raw, str) and source_raw
                  else "server_metadata")
        return int(bps), mode, source
    if isinstance(value, (tuple, list)) and value:
        bps = _fee_bps_value(value[0])
        if bps is None:
            return None
        mode = (str(value[1]).strip().lower()
                if len(value) > 1 and isinstance(value[1], str) and value[1].strip()
                else "add")
        source = (str(value[2]) if len(value) > 2 and value[2]
                  else "server_metadata")
        return bps, mode, source
    bps = _fee_bps_value(value)
    if bps is not None:
        return bps, "add", "server_metadata"
    return None


def _find_fee_snapshot(value: Any, *, depth: int = 0) -> tuple[int, str, str] | None:
    """在快照/状态元数据里找服务端费率快照（找不到返回 None，不猜）。"""
    if depth > 4:
        return None
    parsed = _parse_fee_snapshot(value)
    if parsed is not None:
        return parsed
    if not isinstance(value, Mapping):
        return None
    for key in ("fee_snapshot", "service_fee_snapshot", "billing", "pricing",
                "fee", "cloud", "metadata", "bids", "quote", "quotes",
                "quote_snapshot", "policy", "config", "source"):
        if key in value:
            found = _find_fee_snapshot(value.get(key), depth=depth + 1)
            if found is not None:
                return found
    return None
