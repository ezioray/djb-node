# SPDX-License-Identifier: Apache-2.0
"""13 个视图的**纯投影**：:class:`Snapshot` → :class:`View`（无 Tk、无 IO、可快照断言）。

为什么单独一层
==============

* 视图口径（三冗余状态、`暂不可用`、金额不换算、秘密掩码）全部在这里定，
  Tk 层只按 :class:`View` 的字段画，不重新解释数据 —— 因此无图形环境也能断言 13 个视图。
* :meth:`View.plain_text` 给「文本快照」：既是 `ops/uta/evidence/wp6/views.txt` 的来源，
  也是无显示环境下的验收替代物。
* 状态语义（基准 §3）：`完成/已验证` = 薄荷 + 勾 + 文案；`等待` = 琥珀 + 半环 + 文案；
  `失败` = 珊瑚 + 叉 + 文案；`未知/未接线` = 灰 + 问号 + **暂不可用**。
  这里用 :data:`MARK_*` 前缀字符 + :class:`Card.tone` 双通道表达，颜色由主题层决定。
"""
from __future__ import annotations

import hashlib
import re

from decimal import Decimal, InvalidOperation

from dataclasses import dataclass, field, fields as dataclass_fields, is_dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Sequence

from . import payout as payout_mod
from .access import mask_address
from .datasource import Snapshot, UNAVAILABLE, Unavailable
from .nodecloud import STATE_TEXT
from .. import facts

__all__ = [
    "Action", "Card", "Chart", "Field", "GaugeData", "Hero", "Mark", "Metric", "NAV_SECTIONS",
    "NavSection", "PAGE_MICROS", "RailCard", "Row", "SECTION_FOR_VIEW", "Table", "Toggle",
    "VIEWS",
    "VIEW_KEYS", "VIEW_TITLES", "View", "build_view", "build_views", "page_kicker",
    "YIELD_PRESET_BY_KEY", "YIELD_PRESET_BY_LABEL", "YIELD_TIERS",
    "A2_MANIFEST_PATH", "A2_MODEL_FALLBACK", "A2_PROMPT", "A2_PROMPT_TEMPLATE",
    "A2_RECEIPT_NOTE", "A2_ROLE", "A2_STEPS", "A2_BOUNDARY", "a2_prompt", "agent_prompt_for",
    "Filter", "with_field_errors",
]

#: 三冗余状态前缀（文字通道；颜色通道由 tone 决定）
MARK_DONE = "✓"
MARK_WAIT = "◐"
MARK_FAIL = "✕"
MARK_UNKNOWN = "?"
MARK_IDLE = "·"

#: 上次更新检查的结果（``Store.update_state().verify_state``）→ 客户能看懂的一句话。
#:
#: 九状态全覆盖（``update.STATE_GUIDANCE`` 是权威表，这里只是**短标签**用于表格单元格；
#: 详细「下一步」由 toast 用的 ``update.guidance()`` 给）。缺失的状态退回显示状态码，
#: 绝不显示成「已是最新」。
#: 本机凭据后端 → 客户能看懂的一句话（2026-11-24 实测：界面直接把 ``file-0600`` 给客户看）
STORAGE_TEXT = {
    "file-0600": "仅本机可读（0600）",
    "os-keychain": "系统密钥链",
    "keychain": "系统密钥链",
    "dpapi": "系统密钥链（DPAPI）",
}


def _storage_text(raw: object) -> str:
    text = str(raw or "").strip()
    if not text:
        return "—"
    return STORAGE_TEXT.get(text, text)


UPDATE_STATE_TEXT = {
    "offline": "网络不通，没拿到清单",
    "invalid": "更新源异常，不要安装",
    "no_source": "本渠道暂无更新源",
    "failed_verify": "校验失败，已拒装",
    "channel_mismatch": "清单渠道与本机不一致",
    "up_to_date": "已是最新",
    "not_eligible": "灰度未命中，本轮不更新",
    "no_artifact": "本平台暂无安装包",
    "eligible": "有可用更新",
    "unchecked": "尚未检查",
}


class Mark:
    """状态前缀常量（类只是命名空间，避免到处写散字符串）。"""

    DONE = MARK_DONE
    WAIT = MARK_WAIT
    FAIL = MARK_FAIL
    UNKNOWN = MARK_UNKNOWN
    IDLE = MARK_IDLE


#: 每个视图的侧栏标题（**语义**，与顺序无关；13 项一个不少、一个不并）
#:
#: 「共享 Token Plan」（键名 ``token_plan``，1.8.1 契约线新增）回应「客户找不到入口」：
#: 它**聚合**已有数据域（access/account 的绑定态 + 上游清单 + 限额预算 + 今日用量），
#: 不新造后端接口；放在「接入配置」之前，客户第一眼就能看到「共享了什么、还能共享多少」，
#: 主操作一步跳到「接入配置」去加第一条上游。
VIEW_TITLES: dict[str, str] = {
    "overview": "总览",
    "bench": "性能基准",
    "gpu": "GPU 共享",
    "models": "模型与探针",
    "tasks": "任务队列",
    "receipts": "收据",
    "earnings": "收益",
    "token_plan": "共享 Token Plan",
    "agent": "Agent 接入",
    "access": "本机设置",
    "yield": "暂停接单",
    "account": "账户与安全",
    "logs": "日志",
}


@dataclass(frozen=True)
class NavSection:
    """侧栏分组（IA 的中间层）：一个使用场景 = 一段连续视图。

    **这是 0.3.4 的 4 组基线**：0.3.5 起侧栏由 :mod:`djb_node.desktop.ia` 驱动
    （``DJB_UI_IA=legacy`` 才回到本表），此处仅作回滚/对照保留，不要再往这里加视图。
    """

    #: 组 key（英文小写，给测试/样式用）
    key: str
    #: 中文组名（侧栏分组头的主文案）
    title: str
    #: 拉丁微标（分组头的 mono 小字；只放 ASCII，别让中文进 mono）
    micro: str
    #: 组成员（顺序即侧栏顺序；必须恰好覆盖一次全部视图）
    keys: tuple[str, ...]


#: 侧栏 4 组——按**用户旅程**排，不按后端模块排：
#:
#: 运行 RUN     先看「这台机器现在怎么样」（总览 → 基准 → 算力/模型 → 任务）
#: 收益 EARN    再看「跑出来的东西值多少钱」（收据 → 收益 → 共享 Token Plan 预算）
#: 接入 CONNECT 想扩大供给才需要（Agent 接入 → 接入配置）
#: 系统 SYSTEM  平时不动、出事才找（让路节能 → 账户与安全 → 日志）
#:
#: 约束：13 项不删不并；``token_plan`` 必须仍在 ``access`` 之前（既有产品语义），
#: 因此它落在「收益」组末尾——先看到「共享了什么、还能共享多少」，再进「接入」动手。
NAV_SECTIONS: tuple[NavSection, ...] = (
    NavSection("run", "运行", "运行",
               ("overview", "bench", "gpu", "models", "tasks")),
    NavSection("earn", "收益", "收益",
               ("receipts", "earnings", "token_plan")),
    NavSection("connect", "接入", "接入",
               ("agent", "access")),
    NavSection("system", "系统", "系统",
               ("yield", "account", "logs")),
)

#: 视图 → 所属分组（渲染层查面包屑/分组头用；未知 key 直接 KeyError，不猜）
SECTION_FOR_VIEW: dict[str, NavSection] = {
    key: section for section in NAV_SECTIONS for key in section.keys
}

#: 13 视图（key, 侧栏标题）——顺序即 IA 顺序（由 :data:`NAV_SECTIONS` 展平而来）
VIEWS: tuple[tuple[str, str], ...] = tuple(
    (key, VIEW_TITLES[key]) for section in NAV_SECTIONS for key in section.keys
)
VIEW_KEYS: tuple[str, ...] = tuple(key for key, _ in VIEWS)

#: 页头眉标的**页名**部分（中文；2026-11-23 R2.1 ⑤ 起不再用拉丁，英文残留 0 处）
PAGE_MICROS: dict[str, str] = {
    "overview": "总览",
    "bench": "性能基准",
    "gpu": "显卡监控",
    "models": "模型与探针",
    "tasks": "任务队列",
    "receipts": "收据",
    "earnings": "收益",
    "token_plan": "提供套餐",
    "agent": "接入向导",
    "access": "本机设置",
    "yield": "让路与节能",
    "account": "账户与安全",
    "logs": "运行日志",
}


def page_kicker(key: str) -> str:
    """页头面包屑眉标：``组名 / 页名`` 两级（如 ``运行 / 总览``）。

    为什么是两级：页头标题（中文 18px）只说「是哪一页」，眉标补上「在哪一组」，
    侧栏收起（窄窗下拉）时也不会失去位置感。2026-11-23 R2.1 ⑤ 起整串中文
    （英文眉标残留 0 处），所以走 sans 字族，不再交给 mono。
    """
    return SECTION_FOR_VIEW[key].micro + " / " + PAGE_MICROS[key]


@dataclass(frozen=True)
class Card:
    """一张指标卡：``tone`` 决定颜色（default/mint/amber/red/muted）。"""

    title: str
    value: str
    meta: str = ""
    tone: str = "default"
    #: 进度轨（0.7.8 加性）：``(标签, 比例 0..1 或 None, 值文案)``；默认 None = 0.7.7 行为。
    progress: tuple[str, "float | None", str] | None = None


@dataclass(frozen=True)
class Row:
    """表格行：``key`` 用于详情抽屉，``disabled`` 用于不可选/不兼容并给 ``note``。"""

    cells: tuple[str, ...]
    key: str = ""
    disabled: bool = False
    note: str = ""
    #: 行级语义色（default/mint/amber/red/muted）：给日志级别这类整行状态用
    tone: str = "default"
    #: 窄窗下的紧凑单元格（同长度、更短文案）；详情抽屉仍用完整 ``cells``
    narrow: tuple[str, ...] = ()
    #: #10/#4（0.7.8 加性）：**这一行自己的动作**（如档位卡「切到全速」、模型行「设置三价」）。
    #: 渲染层在选中该行时把它们画在详情下面（Tk Treeview 单元格里放不了按钮）。
    actions: tuple["Action", ...] = ()


@dataclass(frozen=True)
class Table:
    columns: tuple[str, ...]
    rows: tuple[Row, ...] = ()
    #: 表格自称的名字（读屏进表格时念的第一句）。空 = 用「表格」兜底。
    #: 压平后行是 ` | ` 拼接，这个名字 + 列序 + 总行数是唯一能补回列语义的地方。
    title: str = ""
    note: str = ""
    empty: str = "暂无数据"
    #: 窄窗（E10 口径 390）下先让位的列；数据不丢，详情抽屉里仍是全字段
    narrow_hide: tuple[str, ...] = ()
    #: 窄窗下的表头短名（只改表头，不改数据）
    narrow_headers: tuple[tuple[str, str], ...] = ()
    #: RC15-039 #17：回车/双击**激活**这一行时派发的动作（``""`` = 老行为：只看详情）。
    #: 只给「行本身就是一个可执行选择」的表用（让路页的三档就是）；收据/日志这类
    #: 行不是动作，保持默认空，回车仍然只是打开详情。
    activate: str = ""
    #: #10（0.7.8 加性）：单击一行**立刻**派发 ``activate``（档位卡「点即切」）；默认 False =
    #: 0.7.7 行为（单击只选中、Enter/双击才 activate）。
    click_activate: bool = False


@dataclass(frozen=True)
class Field:
    """一行「标签 / 值」；``secret`` 表示只显示掩码，``editable`` 表示可编辑输入。

    两个只影响**渲染**的开关（默认值 = 老行为，老调用方无需改）：

    * ``advanced``：折叠进「高级（排障用）」区。用于「必须保留但客户平时不该动」的字段
      （节点凭证 = 节点密钥，排障要用，可它绝不该占首屏）。
    * ``prefill``：可编辑框是否预填 ``value``。``False`` 时输入框留空、``value`` 进 hint——
      掩码值（如收款地址 ``TQn9Xa…7f3d``）若预填进输入框，客户直接点「保存并回读」就会把
      掩码当地址写回配置（真机上会被 ``validate_address`` 拒，等于保存永远失败）。
    * ``revealable``：密码框右侧给不给「显示 / 隐藏」按钮。``None``（默认）= 跟着
      ``secret`` 走（**秘密字段默认可显示**）；显式 ``False`` 才关掉。理由：客户粘贴
      长密钥时打错一个字符，保存后只看到「401 / 密钥被拒」，而输入框里是一串黑点，
      除了整段重粘没有任何补救手段（RC14 客户反馈「看不见就改不了」）。
      显示**只改输入框的 ``show`` 选项**：不复制到剪贴板、不写日志、不进快照。
    """

    label: str
    value: str
    key: str = ""
    editable: bool = False
    secret: bool = False
    hint: str = ""
    tone: str = "default"
    advanced: bool = False
    prefill: bool = True
    revealable: bool | None = None
    #: 非空 ⇒ 渲染成**只读下拉**（``ttk.Combobox`` + ``state="readonly"``）。
    #: 只影响渲染；校验仍在动作侧（下拉选不出非法值，但手改配置/老快照可能带别的值）。
    choices: tuple[str, ...] = ()
    #: #4（0.7.8 加性）：字段行内按钮（设计 03：密钥行右边「测试联通性」）。
    #: 渲染层把它画在输入框右侧，点了走同一套 ``_on_action``；默认 None = 0.7.7 行为。
    inline_action: "Action | None" = None
    #: 字段级错误（一句话）。非空 ⇒ 红字渲染在**该字段下方**并参与「聚焦首个错误」
    #: （RC15-039 #1）。默认空 = 0.3.7 行为；错误不由投影层产生，由动作层回投
    #: （见 :func:`with_field_errors`），所以 13 个视图的既有快照一字不变。
    error: str = ""
    #: 字段分区标题（2026-11-19 客户报障「账户页太拥挤，绑定节点与 USDT 地址要完全隔离」）。
    #: 空串 = 老行为（整页一个字段块）。非空时渲染层按分区插标题、**每组各成一块**
    #: （各自的字段 + 各自的动作按钮），于是「填地址」和「点绑定」不再在同一屏同一条按钮栏里。
    group: str = ""
    #: 灰色占位提示（2026-12-14 RM-076）：仅当输入框为空时显示，聚焦即清空、失焦恢复；
    #: 渲染层负责不把占位文本写进草稿/配置。空串 = 老行为（不显示占位）。
    placeholder: str = ""

    def can_reveal(self) -> bool:
        """是否画「显示 / 隐藏」：只有**可编辑**的秘密字段才有意义（只读值本就是掩码）。"""
        if not (self.editable and self.secret):
            return False
        return True if self.revealable is None else bool(self.revealable)


@dataclass(frozen=True)
class Filter:
    """表格上方的一条下拉筛选（RC15-039 #5：日志级别筛选的**真**入口）。

    为什么单独一个类型而不是复用 ``Field``：``Field`` 会被 ``app._on_action`` 收成草稿
    交给「保存配置」，而日志筛选是**本机只读视图状态**——混进草稿会写出「草稿字段不被支持」
    的告警，甚至把 `log_level` 写进接入配置。筛选有自己的动作 key（``action``）。
    """

    key: str
    label: str
    #: (值, 显示文案)：值是内部契约（``all`` / ``debug`` …），文案是客户看到的
    options: tuple[tuple[str, str], ...] = ()
    value: str = ""
    #: 选中后派发的动作 key；动作侧从草稿 ``key`` 读新值
    action: str = ""
    #: 一句话说明「筛选影响什么、不影响什么」
    hint: str = ""
    #: 控件形态（0.7.8 加性）：``select`` = 下拉（默认，0.7.7 行为）；``text`` = 输入框（搜索）。
    kind: str = "select"

    def current_text(self) -> str:
        for value, text in self.options:
            if value == self.value:
                return text
        return self.value or "—"


@dataclass(frozen=True)
class Toggle:
    """一条开关（RC15-039 #4：自动刷新在「本机设置」里可以关掉）。

    值来自 controller 的**本机界面状态**（不是服务端配置），投影层只负责说明它是什么。
    """

    key: str
    label: str
    value: bool = True
    hint: str = ""
    #: 选中后派发的动作 key（把值写成草稿再派发，与 ``Filter`` 同一条路）
    action: str = ""

    def text(self) -> str:
        return "开" if self.value else "关"


@dataclass(frozen=True)
class Action:
    """可点动作；``enabled=False`` 时按钮置灰并显示 ``reason``（不隐藏）。

    ``nav`` 非空表示这是**页面内跳转**（不发任何后端请求），渲染层直接 ``show_view(nav)``；
    这样「调整时段」这类入口也能留在投影层里被断言，而不是散在 Tk 代码里。
    """

    key: str
    label: str
    enabled: bool = True
    reason: str = ""
    primary: bool = False
    nav: str = ""
    #: 危险动作（R2.1 ⑥）：解绑 / 清退重注册这类**不可逆**操作，渲染成红按钮，
    #: 且动作层必须二次确认（``confirm(...)`` 返回 False 就什么都不做）。
    danger: bool = False
    #: 动作分组标题（D6，2026-11-18 客户要求「绑定节点」与「提交 USDT 地址」隔离成两块）。
    #: 空串 = 不分组（0.3.11 行为：整页一条按钮栏）。渲染层按「分组变化」插一条小标题 +
    #: 另起一行按钮，于是同一页也能有两个互不干扰的动作区。
    group: str = ""


#: D6（2026-11-18 客户要求）：账户页两个**互不干扰**的动作区标题。
#: 「绑定节点」= 设备码/手输码；「提交 USDT 收款地址」= 单独一次 Payout 提交。
#:
#: 2026-11-19 客户再次报障「绑定页面设置 UI 太拥挤，把绑定节点和 USDT 地址完全隔离开」：
#: 只给动作按钮加小标题不够——字段还挤在同一块里。现在**字段也带 group**，渲染层按分区
#: 各成一块（标题 → 该组字段 → 该组按钮），绑定区与收款区之间不再共享任何一块版面。
GROUP_IDENTITY = "① 本机与身份"
GROUP_BIND = "② 绑定节点"
GROUP_PAYOUT = "③ 提交 USDT 收款地址（与绑定是两件事）"

# ── R8（F1/F4）绑定防呆文案（spec §2 原文；UI 与 controller 共用这一份，不许各写一遍）
#: 节点密钥被云端撤销后的自动恢复提示（恢复期间按钮置灰、不允许重复点击）
BIND_RECOVERING_TEXT = "节点密钥已失效，正在自动恢复…"
#: 恢复失败的下一步（reason 是**客户语言**，内部词已由 public_reason() 过滤）
BIND_RECOVER_FAILED_TEMPLATE = "自动恢复失败：{reason}；点此重试 / 到网页端解绑后重新绑定"
BIND_RECOVER_RETRY_LABEL = "点此重试"
BIND_RECOVER_WEB_LABEL = "到网页端解绑后重新绑定"
#: 恢复成功：回到绑定输入（重新生成一次性码后粘贴；旧码可能已过期）
BIND_RECOVER_SUCCESS_TEXT = "节点密钥已恢复：请重新生成绑定码后粘贴到这一页。"
#: 首次启动的防火墙脚注（spec §2 原文，逐字）
FIREWALL_NOTE = "若 Windows 弹出防火墙授权，请允许“专用网络”，否则本机镜像端口不可用"

#: 内部词黑名单：失败文案里出现这些词就把原因退化成通用句（客户语言里没有这些概念）
_INTERNAL_TERMS = ("client_key", "register", "poll", "device_code", "hardware_fingerprint")


def public_reason(text: object, *, default: str = "云端暂不可用") -> str:
    """把错误原因收敛成**客户语言**：去掉内部词与 ``[reason=…]`` 后缀。

    失败文案的硬要求（R8 §1）：每个失败态给「下一步」，不出现 client_key / register /
    poll 等内部词。内部原因仍保留在日志/详细字段里，这里只负责上屏那一句。
    """
    value = str(text or "").strip()
    value = value.split(" [reason=", 1)[0].strip()
    lowered = value.lower()
    if not value or any(term in lowered for term in _INTERNAL_TERMS):
        return default
    return value[:120]


def action_groups(actions: Sequence[Action]) -> list[tuple[str, list[Action]]]:
    """按 ``Action.group`` 把动作切成有序块（同组相邻的合在一块；空组名不插标题）。

    D6：客户要求「绑定节点」和「提交 USDT 地址」是两个**互不干扰**的动作。此前整页
    只有一条按钮栏，用户填完地址顺手点了「绑定网页端」，就会误以为地址一起提交了。
    """
    groups: list[tuple[str, list[Action]]] = []
    for action in actions:
        title = str(getattr(action, "group", "") or "")
        if groups and groups[-1][0] == title:
            groups[-1][1].append(action)
        else:
            groups.append((title, [action]))
    return groups


@dataclass(frozen=True)
class Metric:
    """一个指标格：微标 + 值 + 单位 + 说明（状态卡四指标 / TODAY 四宫格共用）。"""

    label: str
    value: str
    unit: str = ""
    note: str = ""


@dataclass(frozen=True)
class GaugeData:
    """仪表环投影。``ratio=None`` = **没有数字**：只画轨道，中心显示 ``value``（通常是「—」）。

    这里绝不把「没有数据」折算成 0——0% 和「没有数据」在仪表盘上是两件事。
    """

    ratio: float | None = None
    value: str = "—"
    label: str = ""


@dataclass(frozen=True)
class Hero:
    """状态主卡（只有 overview 填）：标题 + 徽标 + 说明 + 运行时长 + 仪表环 + 四指标 + 动作。"""

    kicker: str
    title: str
    chip: str = ""
    chip_tone: str = "muted"
    body: str = ""
    runtime_label: str = "连续运行"
    runtime: str = "—"
    gauge: GaugeData | None = None
    metrics: tuple[Metric, ...] = ()
    actions: tuple[Action, ...] = ()
    hint: str = ""
    note: str = ""


@dataclass(frozen=True)
class Chart:
    """时序柱图投影（只有 overview 填）。

    ``values`` 是 0..1 的**归一化高度**；``empty`` 非空 = 没有可用时序，
    渲染层据此画空态并只显示 ``empty`` 这句话（不画假柱子）。
    """

    kicker: str = ""
    title: str = ""
    caption: str = ""
    values: tuple[float, ...] = ()
    labels: tuple[str, ...] = ()
    peak: str = ""
    foot: str = ""
    empty: str = ""


@dataclass(frozen=True)
class RailCard:
    """右栏卡（只有 overview 填）。

    ``kind``：``setup``（只读字段 + 跳转）/ ``stats``（四宫格）/ ``throttle``（标签-值行 + 开关）。
    """

    kicker: str
    title: str
    kind: str = "stats"
    badge: str = ""
    badge_tone: str = "muted"
    note: str = ""
    stats: tuple[Metric, ...] = ()
    fields: tuple[Field, ...] = ()
    rows: tuple[tuple[str, str, str], ...] = ()
    toggle: tuple[str, bool] | None = None
    progress: tuple[str, "float | None", str] | None = None   # (标签, 比例, 值文案)
    actions: tuple[Action, ...] = ()
    foot: str = ""


@dataclass(frozen=True)
class StepTab:
    """#4（0.7.8）步骤导航 tab（设计 03）：tab 行放页面最上（当前步高亮）。

    ``active`` = 当前步（高亮 + 下划线）；点了只切显示步骤，不改任何数据。
    """

    label: str
    action: str = ""
    active: bool = False


@dataclass(frozen=True)
class View:
    key: str
    title: str
    subtitle: str = ""
    #: #4（0.7.8 加性）：顶部步骤 tab（token_plan 五步向导用）；空 = 0.7.7 行为（没有 tab 条）。
    steps: tuple[StepTab, ...] = ()
    #: #4（0.7.8 加性）：字段区的标题（token_plan 每屏「第 N 步 · 标题」）；空 = 走默认标题。
    heading: str = ""
    cards: tuple[Card, ...] = ()
    table: Table | None = None
    #: 附加表（RC14 D：模型与探针页要同时显示「探针事实」和「云端目录」两张表）。
    #: 只加不改：``table`` 仍是主表，渲染顺序 = 主表 → 附加表；空元组时行为与 0.3.6 完全一致。
    tables: tuple[Table, ...] = ()
    fields: tuple[Field, ...] = ()
    actions: tuple[Action, ...] = ()
    notes: tuple[str, ...] = ()
    unavailable: tuple[str, ...] = ()
    #: 设计样新增的三块（只有 overview 填；其余 12 页走通用卡片+表格渲染）
    hero: Hero | None = None
    chart: Chart | None = None
    rail: tuple[RailCard, ...] = ()
    #: 表格上方的下拉筛选（RC15-039 #5）。默认空 = 0.3.7 行为（没有筛选控件）。
    filters: tuple[Filter, ...] = ()
    #: 开关（RC15-039 #4）。默认空 = 0.3.7 行为（页面上没有开关）。
    switches: tuple[Toggle, ...] = ()
    #: 渲染后要**获得键盘焦点**的字段 key（RC15-039 #1：校验失败聚焦首个错误字段）。
    #: 空 = 不动焦点（0.3.7 行为）。由 :func:`with_field_errors` 填，投影层自己不产生。
    focus_field: str = ""

    def plain_text(self) -> str:
        """文本快照（证据 / 无显示环境验收）：稳定顺序，无时间戳抖动。

        ``hero`` / ``chart`` / ``rail`` 也写进来：设计改造后视觉信息变多，
        但**说出来的每句话都必须可断言**，所以主卡、柱图、右栏同样落成文本。
        """
        lines = ["# " + self.title + (("  ·  " + self.subtitle) if self.subtitle else "")]
        for item in self.unavailable:
            lines.append("! " + item)
        if self.steps:
            lines.append("步骤：" + "  ".join(
                ("▶ " if step.active else "") + step.label for step in self.steps))
        if self.heading:
            lines.append("## " + self.heading)
        if self.cards:
            lines.append("")
            for card in self.cards:
                suffix = ("  " + card.meta) if card.meta else ""
                lines.append("[" + card.title + "] " + card.value + suffix)
        if self.hero is not None:
            lines.extend(_hero_text(self.hero))
        if self.chart is not None:
            lines.extend(_chart_text(self.chart))
        if self.rail:
            lines.extend(_rail_text(self.rail))
        for item in self.switches:
            lines.append("[" + item.label + "：" + item.text() + "]"
                         + (("   " + item.hint) if item.hint else ""))
        for item in self.filters:
            lines.append("")
            lines.append("筛选 " + item.label + "：" + item.current_text()
                         + (("   " + item.hint) if item.hint else ""))
        for table in ((self.table,) + self.tables if self.table is not None else self.tables):
            lines.append("")
            lines.append(" | ".join(table.columns))
            if not table.rows:
                lines.append("（" + table.empty + "）")
            for row in table.rows:
                prefix = "x " if row.disabled else "- "
                line = prefix + " | ".join(row.cells)
                if row.note:
                    line += "   " + row.note
                lines.append(line)
            if table.note:
                lines.append("… " + table.note)
        if self.fields:
            lines.append("")
            for item in self.fields:
                line = item.label + "：" + item.value
                if item.hint:
                    line += "   " + item.hint
                if item.error:
                    # 红字的文本形态：与屏幕上同一条文案（证据/读屏都靠它）
                    line += "   ！" + item.error
                lines.append(line)
        if self.actions:
            lines.append("")
            for action in self.actions:
                state = "" if action.enabled else ("（置灰：" + (action.reason or "当前不可用") + "）")
                lines.append("[" + action.label + "]" + state)
        for note in self.notes:
            lines.append("· " + note)
        return "\n".join(lines)


def with_field_errors(view: View, errors: Mapping[str, str] | None) -> View:
    """把动作层回投的**字段级错误**贴到视图上（RC15-039 #1）。

    为什么在这里而不是在 ``View`` 的构造里：错误是**一次动作的结果**，不是数据的投影。
    投影层保持纯函数（13 个视图的快照不因错误而变），渲染层只在渲染前调用这一个纯函数。
    ``errors`` 为空时原样返回同一个对象（``is`` 相等），老路径零开销、零行为变化。

    只贴到**同名的可编辑字段**上：键不在本页的字段（例如在别的页保存）不许凭空造出红字。
    """
    if not errors:
        return view
    applied: list[Field] = []
    focus = ""
    for item in view.fields:
        message = str(errors.get(item.key) or "") if item.key else ""
        if not message:
            applied.append(item)
            continue
        applied.append(replace(item, error=message))
        if not focus:
            focus = item.key
    if not focus:                      # 本页没有这些字段：什么都没贴，别造空焦点
        return view
    return replace(view, fields=tuple(applied), focus_field=focus)


def _hero_text(hero: Hero) -> list[str]:
    """主卡的文本形态（与渲染顺序一致：标题 → 说明 → 指标 → 动作 → 提示）。"""
    lines = ["", "{ 主卡 } " + hero.title + (("  " + hero.chip) if hero.chip else "")]
    if hero.kicker:
        lines.append("  " + hero.kicker)
    if hero.body:
        for part in str(hero.body).splitlines():
            lines.append("  " + part)
    if hero.runtime not in ("", "—"):
        lines.append("  " + hero.runtime_label + "：" + hero.runtime)
    if hero.gauge is not None:
        lines.append("  " + (hero.gauge.label or "仪表环") + "：" + hero.gauge.value)
    if hero.metrics:
        lines.append("  指标：" + " · ".join(
            item.label + " " + item.value
            + ((" " + item.unit) if item.unit and item.value not in ("—", "") else "")
            for item in hero.metrics))
    for action in hero.actions:
        state = "" if action.enabled else ("（置灰：" + (action.reason or "当前不可用") + "）")
        lines.append("  [" + action.label + "]" + state)
    if hero.hint:
        lines.append("  " + hero.hint)
    if hero.note:
        lines.append("  · " + hero.note)
    return lines


def _chart_text(chart: Chart) -> list[str]:
    lines = ["", "{ " + (chart.title or "图表") + " } " + chart.caption]
    if chart.empty:
        lines.append("  " + chart.empty)
        return lines
    if chart.peak:
        lines.append("  " + chart.peak)
    if chart.foot:
        lines.append("  " + chart.foot)
    return lines


def _rail_text(rail: tuple[RailCard, ...]) -> list[str]:
    lines: list[str] = []
    for card in rail:
        lines.append("")
        head = "{ " + card.title + " }"
        if card.note:
            head += "  " + card.note
        if card.badge:
            head += "  " + card.badge
        lines.append(head)
        for stat in card.stats:
            lines.append("  " + stat.label + "：" + stat.value
                         + ((" " + stat.unit) if stat.unit else ""))
        for field in card.fields:
            lines.append("  " + field.label + "：" + field.value)
        for label, value, _tone in card.rows:
            lines.append("  " + label + "：" + value)
        if card.toggle is not None:
            lines.append("  " + card.toggle[0] + "：" + ("开" if card.toggle[1] else "关"))
        if card.progress is not None:
            lines.append("  " + card.progress[0] + "：" + card.progress[2])
        for action in card.actions:
            state = "" if action.enabled else ("（置灰：" + (action.reason or "当前不可用") + "）")
            lines.append("  [" + action.label + "]" + state)
        if card.foot:
            lines.append("  " + card.foot)
    return lines


# ─────────────────────────────────────────────────────────────── 小工具
def _num(value: Any) -> str:
    """金额 / 数值原样展示（不换算、不四舍五入）；缺失给「—」而不是 0。"""
    if value is None or value == "" or isinstance(value, (bool, Mapping, list, tuple)):
        return "—"
    return str(value)


def _money(snapshot: Snapshot, name: str, value: Any, currency: str = "") -> str:
    """金额卡：整域不可用就统一说「暂不可用」；缺单个值给「—」，绝不补 0。"""
    if not snapshot.ok(name):
        return UNAVAILABLE
    text = _num(value)
    return text + " " + currency if currency and text != "—" else text


def _flag(value: Any, true: str, false: str, unknown: str = "暂不可用") -> str:
    if value is True:
        return MARK_DONE + " " + true
    if value is False:
        return MARK_FAIL + " " + false
    return MARK_UNKNOWN + " " + unknown


def _bytes(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if number <= 0:
        return "—"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if number < 1024 or unit == "TB":
            return (str(int(number)) if unit == "B" else f"{number:.1f}") + " " + unit
        number /= 1024
    return "—"


def _missing(snapshot: Snapshot, names: Sequence[str]) -> tuple[str, ...]:
    """不可用数据域的中文原因（渲染在视图顶部，不隐藏页面）。"""
    return tuple(snapshot.missing(name).text for name in names
                 if snapshot.missing(name) is not None)


def _count(snapshot: Snapshot, name: str, text: str) -> str:
    """数据域不可用时，计数只能说「暂不可用」——绝不把缺数据说成 0。"""
    return text if snapshot.ok(name) else UNAVAILABLE




def _recent_receipts_note(receipts: Mapping[str, Any]) -> str:
    """F39 同款：概览「最近收据」空表时 note 和空态说的是同一件事，只留一处。"""
    rows = receipts.get("rows") or ()
    note = str(receipts.get("note") or "").strip()
    if not rows and "还没有收据" in note:
        return ""
    return note


def _local_time(raw: Any) -> str:
    """云端时间戳 → 本地时间（F46：真机把 `2026-11-23T20:38:09.651933Z` 原样印出来）。

    客户看到「20:38」会以为是昨晚 8 点，其实是本地凌晨 4:38；6 位微秒更是纯噪音。
    解析不了就原样返回（宁可丑，不许编）。
    """
    text = str(raw or "").strip()
    if not text:
        return "—"
    try:
        from datetime import datetime, timezone
        stamp = text.replace("Z", "+00:00")
        moment = datetime.fromisoformat(stamp)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone().strftime("%Y-%m-%d %H:%M")
    except Exception:                                   # noqa: BLE001 - 格式未知就原样
        return text


def _empty_text(snapshot: Snapshot, name: str, text: str) -> str:
    return text if snapshot.ok(name) else UNAVAILABLE


#: RC15-039 #34：结算口径的**唯一出处**（owner 2026-11-16 D-2 原文，逐字照抄，不许改写）。
#: 全客户端只许引用这个名字，别处不许再手写同类句子（验收口径见票面 §0.1 D-2）。
#: 为什么合成一句：走查里那两句（一句说「完成就结算」，一句说「不能提」）同屏出现，
#: 客户读成两个互相打脸的承诺。现在只剩这一句，收益页四卡的去向都对得上它。
SETTLE_NOTE = "结算币种：USDT（按 1 USDT = 1 USD 展示）；收益不等于可提现余额。"


def _section(snapshot: Snapshot, name: str) -> Mapping[str, Any]:
    value = snapshot.get(name)
    return value if isinstance(value, Mapping) else {}


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


# ─────────────────────────────────────────────── 总览：主卡 / 节奏图 / 右栏（设计样 v2.1）
#: 让路模式的短说明（总览主卡/右栏用；改文案只改这里）。
#: RC15-039 复核 M7（owner a′）：原来这三档写的是"只要接单就满载 / 工作时段实时算力 /
#: 只在我不使用电脑时工作"——本版 daemon 不按档位改并发（`facts.PRESET_CONCURRENCY` 零消费），
#: 这三句就是假承诺；统一改成"只记录偏好"。``paused`` 是**真**行为（停止接新任务），保留。
YIELD_MODE_SUMMARY = {
    "full": "本版仅记录档位偏好",
    "balanced": "本版仅记录档位偏好",
    "saver": "本版仅记录档位偏好",
    "paused": "不接新任务；在途任务按护栏处理",
}

#: 「请求地址」统一口径（RC15-039 #37）：标签只叫「…请求地址」，填法提示**逐字一致**。
#: 以前一页叫「请求链接」、一页叫「上行 OpenAI」、还有一页叫「OpenAI 请求地址」，
#: 同一件事三种名字，客户以为是三个不同的字段。
BASE_URL_HINT = "到 /v1 为止，例 https://api.openai.com/v1"

#: CLI 命令的识别（RC15-039 #11）：`djb init` / `djb auth --bind <码>` / `djb start` …
_CLI_CALL = re.compile(r"djb\s+[a-z][a-z0-9_-]*(?:\s+--?[a-z][\w-]*(?:\s+<[^>]*>)?)?")


def terminalize(text: Any) -> str:
    """渲染边界统一处理「这一步要去终端跑」（RC15-039 #11）。

    客户端里 CLI 的 ``next_step`` 是从 daemon / envcheck 原样搬上屏的，客户手上没有终端，
    看到「执行 djb init 会收紧到 0700」只会一脸问号。规矩：**要么做成界面内动作，要么
    明说这条要去终端跑并给完整命令**。这里统一补一句，而不是逐页打补丁——逐页补的结果
    就是复核抓到的「只扫了 4 页，接入页/基准页漏了」。
    """
    value = str(text or "")
    if not value or "终端" in value:
        return value
    match = _CLI_CALL.search(value)
    if match is None:
        return value
    return value + "（这条要在终端里跑：" + match.group(0) + "；桌面端没有对应入口，界面里点不到）"


def _terminalize_tree(value: Any) -> Any:
    """把 :func:`terminalize` 应用到整个视图树上（只改含 CLI 命令的字符串）。"""
    if isinstance(value, str):
        return terminalize(value)
    if isinstance(value, tuple):
        return tuple(_terminalize_tree(item) for item in value)
    if isinstance(value, list):
        return [_terminalize_tree(item) for item in value]
    if isinstance(value, frozenset):
        return frozenset(_terminalize_tree(item) for item in value)
    if dataclass_is_instance(value):
        return replace(value, **{
            f.name: _terminalize_tree(getattr(value, f.name))
            for f in dataclass_fields(value)})
    return value


#: 贡献节奏图的时间窗（小时）
CHART_HOURS = 24


def _parse_ts(value: Any) -> Any:
    """解析 RFC3339（带 ``Z`` / ``+08:00`` / 无时区三种写法）；解析不了给 ``None``。"""
    text = str(value or "").strip()
    if not text:
        return None
    if text[-1] in "Zz":
        text = text[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=timezone.utc)


def _seconds(value: Any) -> int | None:
    """非负整数秒；``None``/非法/负数 → ``None``（缺失不许变成 0）。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number < 0 or number != number:
        return None
    return int(number)


def _runtime_text(value: Any) -> str:
    """运行时长 → ``HH:MM:SS``；没有这个字段就给「—」（本机数据源暂未提供 uptime）。"""
    seconds = _seconds(value)
    if seconds is None:
        return "—"
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def _first_device(gpu: Mapping[str, Any]) -> Mapping[str, Any]:
    """GPU 域的第一块卡（字段名与 ``parse_nvidia_smi`` 一致：utilization_pct / temperature_c…）。"""
    devices = gpu.get("devices")
    if isinstance(devices, (list, tuple)):
        for device in devices:
            mapping = _mapping(device)
            if mapping:
                return mapping
    return {}


def _gigabytes(megabytes: Any, *, digits: int = 1) -> str:
    """MB → GB 文本（只做单位换算，不改口径）；缺失给「—」。"""
    try:
        number = float(megabytes)
    except (TypeError, ValueError):
        return "—"
    if number < 0:
        return "—"
    return f"{number / 1024.0:.{digits}f}"


def _hourly_chart(snapshot: Snapshot, *, hours: int = CHART_HOURS) -> Chart:
    """贡献节奏：**用已有收据的时间戳按小时聚合 tokens**（不新增数据域、不联网）。

    时间窗的锚点是 :attr:`Snapshot.fetched_at`（这次取数的时刻）——所以「近 24 小时」
    就是「到现在为止的 24 小时」。某个小时没有收据 = 该柱为 0 高（诚实），
    整段都没有收据 = ``empty`` 文案（不画假柱子）。
    """
    receipts = _section(snapshot, "receipts")
    samples: list[tuple[Any, int]] = []
    for row in receipts.get("rows") or ():
        mapping = _mapping(row)
        moment = _parse_ts(mapping.get("created_at"))
        if moment is None:
            continue
        samples.append((moment, _seconds(mapping.get("tokens")) or 0))
    anchor = _parse_ts(snapshot.fetched_at)
    if anchor is None and samples:
        anchor = max(moment for moment, _ in samples)
    title, caption = "每小时用量", "近 " + str(hours) + " 小时 · 每小时用量"
    if anchor is None:
        return Chart(kicker="贡献节奏", title=title, caption=caption,
                     empty="暂不可用（当前没有收据时间戳）")
    end = anchor.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    start = end - timedelta(hours=hours)
    totals = [0] * hours
    inside = 0                       # 只数落在时间窗里的收据（窗外的不能算进「N 张收据」）
    for moment, tokens in samples:
        if not (start <= moment < end):
            continue
        index = int((moment - start).total_seconds() // 3600)
        if 0 <= index < hours:
            totals[index] += tokens
            inside += 1
    total = sum(totals)
    if total <= 0:
        return Chart(kicker="贡献节奏", title=title, caption=caption,
                     empty="暂不可用（当前没有收据时间戳）")
    peak_value = max(totals)
    peak_index = totals.index(peak_value)
    values = tuple(round(value / float(peak_value), 4) for value in totals)
    step = hours // 4
    # 4 个整点刻度 + 末尾「现在」：24 小时后与起点同一钟点，直接画第 5 个刻度会出现两个一样的时刻
    labels = tuple((start + timedelta(hours=step * position)).strftime("%H:00")
                   for position in range(4)) + ("现在",)
    peak_at = (start + timedelta(hours=peak_index)).strftime("%H:00")
    return Chart(kicker="贡献节奏", title=title, caption=caption,
                 values=values, labels=labels,
                 peak="峰值 " + f"{peak_value:,}" + " tokens · " + peak_at,
                 foot="近 " + str(hours) + " 小时合计 " + f"{total:,}" + " tokens · "
                      + str(inside) + " 张收据")


#: 总览「在途任务」认的 tasks 运行态（与任务队列页同一套词：running/queued/pending + inflight 布尔）
OVERVIEW_INFLIGHT_STATES = ("running", "queued", "pending", "starting", "in_progress")

#: Token Plan 上游接入方式 → 人话（总览 hero「当前生效方式」）
ACCESS_TYPE_TEXT = {"A1": "A1 直填 Key", "A2": "A2 本机 Agent"}


def _overview_today_tokens(snapshot: Snapshot) -> str:
    """今日 tokens ← ``token_plan.usage[name=='daily'].used``；缺数据给「—」，不补 0。"""
    if not snapshot.ok("token_plan"):
        return "—"
    daily = _token_plan_usage(_section(snapshot, "token_plan"), "daily")
    used = daily.get("used") if daily else None
    number = _seconds(used)
    return "—" if number is None else f"{number:,}"


def _overview_today_earnings(snapshot: Snapshot) -> tuple[str, str]:
    """今日收益 ← ``earnings.today`` / ``status.today_earnings``（不在前端另算金额）。"""
    earnings = _section(snapshot, "earnings") if snapshot.ok("earnings") else {}
    status = _section(snapshot, "status")
    text = _num(earnings.get("today"))
    if text == "—":
        text = _num(status.get("today_earnings"))
    unit = str(earnings.get("currency") or "USDT") if text != "—" else ""
    return text, unit


def _overview_inflight(snapshot: Snapshot) -> str:
    """在途 ← ``tasks`` 运行态行数；tasks 缺失时退回 ``status.inflight`` 条数；都没有给「—」."""
    tasks = _section(snapshot, "tasks")
    rows = tasks.get("rows")
    if isinstance(rows, list):
        count = 0
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            state = str(row.get("state") or row.get("status") or "")
            if row.get("inflight") is True or state in OVERVIEW_INFLIGHT_STATES:
                count += 1
        return str(count)
    status = _section(snapshot, "status")
    inflight = status.get("inflight")
    if isinstance(inflight, list):
        return str(len(inflight))
    return "—"


def _overview_upstreams(snapshot: Snapshot) -> tuple[str, str, list[Any] | None]:
    """上游 / 模型 ← ``token_plan.upstreams`` 条数与 ``model_count`` 之和。

    返回 ``(条数, 模型数, 原始列表)``；数据域缺失 → ``("—", "—", None)``；
    模型数只要有一条上游缺数值就给 ``—``（不拿残缺求和冒充总数）。
    """
    plan = _section(snapshot, "token_plan")
    upstreams = plan.get("upstreams")
    if not isinstance(upstreams, list):
        return "—", "—", None
    if any(not isinstance(item, Mapping) for item in upstreams):
        # 有畸形项时不拿残缺列表冒充「N 个上游」；合法项仍可用于展示生效方式。
        return "—", "—", [item for item in upstreams if isinstance(item, Mapping)]
    counts: list[int] = []
    complete = True
    for item in upstreams:
        count = item.get("model_count")
        if isinstance(count, int) and not isinstance(count, bool):
            counts.append(count)
        else:
            complete = False
    models = str(sum(counts)) if complete else "—"
    return str(len(upstreams)), models, upstreams


def _overview_modes(upstreams: list[Any] | None) -> str:
    """生效方式一行（从上游的 ``access_type`` 派生，不写死 A1/A2）。"""
    if not upstreams:
        return ""
    seen: list[str] = []
    for item in upstreams:
        if not isinstance(item, Mapping):
            continue
        kind = str(item.get("access_type") or "").strip()
        if kind and kind not in seen:
            seen.append(kind)
    if not seen:
        return ""
    return "当前生效方式：" + " · ".join(ACCESS_TYPE_TEXT.get(kind, kind) for kind in seen)


def _overview_bind_text(bound: bool | None) -> tuple[str, str]:
    if bound is True:
        return "✓ 已绑定", "mint"
    if bound is False:
        return "— 未绑定 Token Plan", "amber"
    return "— 未知", "muted"


def _overview_accept_text(snapshot: Snapshot, bound: bool | None) -> tuple[str, str]:
    """接单一句话：未绑定或绑定状态未知时云端不会派单，不许写「运行中」。

    沿用 F50/F50b 口径（不因 V5 换皮回退）：
    * 只有 ``bound is True``（明确已绑定）才允许展示 daemon 的接单态；绑定未知
      （例如 access 读取失败）不能拿 ``status.state=online`` 冒充「运行中」；
    * ``accepting`` 读不到 → 写「接单未确认」，不许写成「不接新任务」；
    * 云端 ``accepting=False`` 而本机 online → 两个事实都写出来，不挑一边；
    * 心跳时间戳是 UTC → 经 ``_local_time`` 转本地再取 HH:MM。
    """
    if bound is not True:
        return "— 未在接单", "muted"
    status = _section(snapshot, "status")
    yield_state = _section(snapshot, "yield")
    state = str(status.get("state") or "unknown")
    mapping = {
        "online": ("✓ 运行中", "mint"),
        "starting": ("◐ 启动中", "amber"),
        "paused": ("‖ 已暂停", "amber"),
        "updating": ("◐ 更新中", "amber"),
        "stopped": ("— 已停止", "muted"),
        "error": ("✕ 错误", "red"),
    }
    text, tone = mapping.get(state, ("— 状态未知", "muted"))
    if state not in ("online", "starting"):
        return text, tone
    accepting = yield_state.get("accepting")
    if accepting is None:
        return text + " · 接单未确认", ("amber" if tone == "mint" else tone)
    if accepting is False:
        return text + " · 云端标记不接新任务", "amber"
    if str(yield_state.get("accepting_source") or "") == "heartbeat":
        localized = _local_time(yield_state.get("heartbeat_at"))
        hhmm = localized[-5:] if len(localized) >= 16 else ""
        text += " · 允许接单" + (("（心跳 " + hhmm + "）") if hhmm else "")
    return text, tone


def _overview_verify(snapshot: Snapshot) -> tuple[str, str]:
    """今日验证 ← ``receipts.rows`` 的**本机校验通过**数 / 总数；读不到给「—」.

    只认收据页同一个 ``local_check == "match"`` 口径：云端 ``accepted`` 只是
    「云端已受理」，不能在本机校验列写「未校验」时却在总览冒称「通过」。
    """
    if not snapshot.ok("receipts"):
        return "—", "muted"
    receipts = _section(snapshot, "receipts")
    rows = [row for row in (receipts.get("rows") or ()) if isinstance(row, Mapping)]
    verified = sum(1 for row in rows
                   if str(row.get("local_check") or "") == "match")
    total = len(rows)
    if not total:
        return "—", "muted"
    text = f"{verified} / {total} 通过"
    return text, ("mint" if verified == total else "muted" if verified == 0 else "default")


def _overview_resource(snapshot: Snapshot) -> str:
    """资源摘要（P2 首屏保留）：GPU 利用率 / 显存 / 负载；缺项写「—」。"""
    gpu = _section(snapshot, "gpu")
    device = _first_device(gpu)
    bench = _section(snapshot, "bench")
    util = _seconds(device.get("utilization_pct"))
    memory = "—"
    if device.get("memory_used_mb") is not None and device.get("memory_total_mb") is not None:
        used_gb = _gigabytes(device.get("memory_used_mb"))
        total_gb = _gigabytes(device.get("memory_total_mb"), digits=0)
        if used_gb != "—" and total_gb != "—":
            memory = used_gb + "/" + total_gb + " GB"
    load = bench.get("cpu_load_1m")
    parts = [
        ("GPU " + str(util) + "%") if util is not None else "GPU —",
        ("显存 " + memory) if memory != "—" else "显存 —",
        ("负载 " + f"{float(load):.2f}") if _is_number(load) else "负载 —",
    ]
    return " · ".join(parts)


def _overview_address(snapshot: Snapshot) -> tuple[str, str]:
    access = _section(snapshot, "access")
    config = _mapping(access.get("config"))
    if not snapshot.ok("access"):
        return "—", "muted"
    if config.get("usdt_address"):
        return "已设置", "mint"
    return "未设置", "amber"


def _hero(snapshot: Snapshot) -> Hero:
    """V5 hero（CR-20261208 §6.1/§6.2）：SHARE / TOKEN PLAN 共享主卡。

    数据全部来自既有 Snapshot（CR-20261214-CLIENT-073 §4.3），缺什么写「—」，
    不补 0、不抄设计稿里的 41,892 / 6.12 / 5 个模型。
    """
    status = _section(snapshot, "status")
    access = _section(snapshot, "access")
    binding = _mapping(access.get("binding"))
    bound_ok, _bound_id = binding_state(snapshot)
    today_tokens = _overview_today_tokens(snapshot)
    earn_text, earn_unit = _overview_today_earnings(snapshot)
    inflight = _overview_inflight(snapshot)
    up_count, up_models, upstreams = _overview_upstreams(snapshot)
    up_value = "—" if up_count == "—" else (f"{up_count} / {up_models}" if up_models != "—"
                                            else f"{up_count} / —")
    metrics = (
        Metric("今日共享", today_tokens, unit=("tokens" if today_tokens != "—" else "")),
        Metric("今日收益", earn_text, unit=earn_unit),
        Metric("在途任务", inflight, unit=("个" if inflight != "—" else "")),
        Metric("上游 / 模型", up_value),
    )
    modes = _overview_modes(upstreams)
    if bound_ok is True:
        if up_count == "0":
            chip, chip_tone = "待申报", "amber"
        elif up_count != "—":
            chip, chip_tone = f"已绑定 {up_count} 个上游", "mint"
        else:
            chip, chip_tone = "已绑定", "mint"
        body = "你的 Token Plan 订阅额度正在共享给网络；凭据只在本机，平台不接触。"
        if modes:
            body += "\n" + modes
        hint = "凭据不上屏、不上传；共享只在你允许的时段接单。"
        actions = (Action("", "继续配置共享", nav="token_plan", primary=True),
                   Action("", "查看收据", nav="receipts"))
        title = "共享 Token Plan"
    elif bound_ok is False:
        title = "还没有共享任何 Token Plan"
        chip, chip_tone = "未绑定", "amber"
        body = ("绑定之后，你的 Token Plan 额度才会进入共享池，这台机器才开始接单、才有收益。"
                "凭据只存本机。")
        hint = ("只有订阅账号、没有可复制的 API Key？用 A2 让你的 Agent 起一个本机转发口"
                "（见「Agent 接入」）。")
        actions = (Action("", "绑定 Token Plan", nav="account", primary=True),)
    else:
        title = "共享状态暂不可用"
        chip, chip_tone = "状态未知", "muted"
        body = "绑定状态暂时读不到（登录后再看）；绑定之后，Token Plan 额度才会进入共享池。"
        hint = "绑定状态暂不可用（登录后再看）"
        actions = (Action("", "绑定 Token Plan", nav="account", primary=True),)
    runtime = _runtime_text(status.get("uptime_s"))
    # V5 没有 GPU 仪表环；资源（GPU / 显存 / 负载）保留在右栏「共享状态」卡里。
    return Hero(kicker="SHARE / TOKEN PLAN", title=title, chip=chip, chip_tone=chip_tone,
                body=body, runtime_label="连续运行", runtime=runtime, gauge=None,
                metrics=metrics, actions=actions, hint=hint)


def _is_number(value: Any) -> bool:
    try:
        float(value)
    except (TypeError, ValueError):
        return False
    return True


def _rail(snapshot: Snapshot) -> tuple[RailCard, ...]:
    """右栏三卡：共享状态（V5）/ SETUP 接入进度 / THROTTLE 自动暂停。

    今日 tokens / 今日收益已在 hero 四指标与「今日收益」卡里，右栏不再重复第四张卡，
    1440×900 首屏才能把三张卡全部放进折叠线以上。

    V5 共享状态 ← yield / binding / access.usdt_address / receipts 验证数（+ P2 要求的资源摘要）；
    编辑表单仍只在「本机设置」「账户与安全」，这里只读展示 + 一键跳转。
    """
    access = _section(snapshot, "access")
    config = _mapping(access.get("config"))
    earnings = _section(snapshot, "earnings")
    status = _section(snapshot, "status")
    plan = _section(snapshot, "token_plan")
    limits = _mapping(plan.get("limits"))
    receipts = _section(snapshot, "receipts")
    yield_state = _section(snapshot, "yield")
    # RC15-039 #9：第一步「绑定」用**账户页同一个判定源**（服务端 binding），
    # 不再拿「本机有没有节点凭据」冒充绑定——那正是「3 / 3 接入完成」与「未绑定」同屏的根因。
    bound_ok, _bound_node_id = binding_state(snapshot)
    accept_text, accept_tone = _overview_accept_text(snapshot, bound_ok)
    bind_text, bind_tone = _overview_bind_text(bound_ok)
    address_text, address_tone = _overview_address(snapshot)
    verify_text, verify_tone = _overview_verify(snapshot)
    shared = RailCard(
        kicker="共享状态", title="共享状态", kind="throttle",
        rows=(("接单", accept_text, accept_tone),
              ("绑定", bind_text, bind_tone),
              ("收款地址", address_text, address_tone),
              ("今日验证", verify_text, verify_tone),
              ("资源", _overview_resource(snapshot), "default")),
        foot="接单 / 绑定 / 收款 / 验证取服务端与本机快照；缺数据给「—」。")
    steps = (bound_ok is True, bool(config.get("price_mode")),
             bool(config.get("usdt_address")))
    done = sum(1 for step in steps if step)
    # E（RC14 IA 拆分）：总览右栏只做**只读摘要**，且把「去哪改」指到唯一入口——
    # 价格/凭证 → 本机设置；绑定/收款 → 账户与安全（这里不再出现可编辑的 usdt_address 键，
    # 否则又变成第二个「填了以为生效」的地方）。
    setup_fields = (
        Field("节点凭证", str(config.get("node_secret") or "未设置"), key="node_secret",
              secret=True),
        Field("价格", str(config.get("price_mode_label") or config.get("price_mode") or "未设置"),
              key="price_mode"),
        Field("USDT 收款地址", "已设置" if config.get("usdt_address") else "未设置",
              key="usdt_state"),
    )
    setup = RailCard(kicker="接入进度", title="接入分三步", kind="setup",
                     badge=("接入完成" if done == 3 else "待完成"), badge_tone=("mint" if done == 3
                                                                          else "amber"),
                     note=str(done) + " / 3", fields=setup_fields,
                     actions=(Action("", "账户与安全", nav="account", primary=done < 2),
                              Action("", "本机设置", nav="access")),
                     foot="绑定 / 收款在「账户与安全」；价格 / 凭证在「本机设置」。")
    daily = _token_plan_usage(plan, "daily") if snapshot.ok("token_plan") else {}
    today_tokens = _seconds(daily.get("used")) if daily else None
    daily_cap = _seconds(limits.get("daily_tokens"))
    throttle_rows = (
        ("并发上限", "—" if limits.get("concurrent") is None
                    else _num(limits.get("concurrent")) + " 路", "default"),
        ("每日 tokens 上限", "—" if daily_cap in (None, 0) else f"{daily_cap:,}", "default"),
        ("暂停方式", YIELD_MODE_SUMMARY.get(str(yield_state.get("mode") or ""),
                                            str(yield_state.get("mode") or "未设置")), "muted"),
    )
    used_today = today_tokens
    ratio = None
    if daily_cap and daily_cap > 0 and used_today is not None:
        ratio = min(1.0, float(used_today) / float(daily_cap))
    progress = None
    if ratio is not None:
        progress = ("今日 tokens 已用", ratio,
                    f"{used_today:,} / {daily_cap:,}（{ratio * 100:.0f}%）")
    throttle = RailCard(kicker="自动暂停", title="自动暂停",
                        badge="生效中" if yield_state.get("yield_enabled") else "已关闭",
                        badge_tone="mint" if yield_state.get("yield_enabled") else "muted",
                        kind="throttle", rows=throttle_rows,
                        toggle=("自动暂停接单", bool(yield_state.get("yield_enabled"))),
                        progress=progress,
                        foot="只在你不忙时接单：全屏游戏或开会自动暂停。")
    return (shared, setup, throttle)


# ─────────────────────────────────────────────────────────────── 13 个构建器
def _overview(snapshot: Snapshot) -> View:
    """V5 总览：SHARE / TOKEN PLAN hero + 四指标 + 双 CTA + 三卡 + 右栏（数据全部来自 Snapshot）。"""
    status, earnings = _section(snapshot, "status"), _section(snapshot, "earnings")
    receipts = _section(snapshot, "receipts")
    yield_state = _section(snapshot, "yield")
    bound_ok, _node_id = binding_state(snapshot)
    today_tokens = _overview_today_tokens(snapshot)
    earn_text, earn_unit = _overview_today_earnings(snapshot)
    accept_text, accept_tone = _overview_accept_text(snapshot, bound_ok)
    address_text, address_tone = _overview_address(snapshot)
    bind_value, bind_tone = (
        ("已绑定", "mint") if bound_ok is True else
        ("未绑定", "amber") if bound_ok is False else
        ("未知", "muted"))
    receipt_rows = _receipt_rows(receipts.get("rows"))
    count_text = ((str(len(receipt_rows)) + " 张") if snapshot.ok("receipts") else "—")
    # 「最近收据」按时间倒序取最新几条（列表语义；不改任何字段与口径）
    recent = _recent_receipt_rows(receipts.get("rows"), 5)
    recent3 = recent[:3]
    if snapshot.ok("receipts") and recent3:
        recent_meta = "\n".join(
            row.cells[0] + " · " + row.cells[2] + " · " + row.cells[3] for row in recent3)
    elif snapshot.ok("receipts"):
        recent_meta = "完成后自动生成"
    else:
        recent_meta = "—"
    cards = (
        Card("共享状态", bind_value,
             "接单 " + accept_text + " · 收款地址 " + address_text, bind_tone),
        Card("今日收益",
             (earn_text + " " + earn_unit) if earn_text != "—" and earn_unit else earn_text,
             "今日共享 " + today_tokens + (" tokens" if today_tokens != "—" else "")
             + " · 收据 " + count_text,
             "mint" if earn_text != "—" else "muted"),
        Card("最近回执", count_text, recent_meta, "default"),
    )
    return View(
        key="overview", title="总览",
        subtitle="今日用量 · 当前任务 · 资源 · 接单状态 · 收据",
        cards=cards,
        table=Table(("收据号", "时间", "Tokens", "状态", "本机校验"), tuple(recent),
                    narrow_hide=("时间", "Tokens"),
                    narrow_headers=(("本机校验", "校验"),),
                    note=_recent_receipts_note(receipts),
                    empty="还没有收据（完成后自动生成）", title="最近收据"),
        # V5：SHARE / TOKEN PLAN 主卡 + 三卡 + 节奏图 + 右栏三卡（数据仍全部来自既有数据域）
        hero=_hero(snapshot),
        chart=_hourly_chart(snapshot),
        rail=_rail(snapshot),
        unavailable=_missing(snapshot, ("status", "earnings")),
        notes=("数值全部原样展示服务端字段；无数据显示「—」，不显示 0。",),
    )


#: 计量收据拒收码 → 中文解释（源：cloud ``app/metering/errors.py`` 的错误码表）
REJECT_TEXT = {
    "40001": "请求不合法",
    "40013": "请求体超上限",
    "40101": "未认证",
    "40303": "无权代表该节点",
    "40401": "收据不存在",
    "46001": "收据签名不匹配",
    "50001": "服务端未就绪",
}


def _reject_text(code: Any, reason: Any, state: Any) -> str:
    """``rejected``/``expired`` 行必须说清为什么被拒；码没登记就如实说「未知拒绝码」。"""
    text = str(state or "")
    code_text = str(code).strip() if code not in (None, "") else ""
    if not code_text:
        return text
    meaning = REJECT_TEXT.get(code_text, "未知拒绝码")
    extra = ("；" + str(reason)) if reason else ""
    return text + "（" + code_text + " " + meaning + extra + "）"


def _short_id(value: Any, keep: int = 8) -> str:
    """窄窗里的主键：太长就留尾段（``…rj_0001``），完整值在详情抽屉里。"""
    text = str(value or "")
    return text if len(text) <= keep + 2 else "…" + text[-keep:]


#: 窄窗下的校验结论短名（4 个字以内，免得被列宽截断成「无副」）
_LOCAL_CHECK_SHORT = {"match": "一致", "mismatch": "不一致",
                      "no_local": "无副本", "unreadable": "不可读",
                      "local_only": "仅本机"}


def _local_check_text(row: Mapping[str, Any]) -> str:
    """本机校验结论：没有本机副本就如实说没有，绝不把云端受理当成「已验证」。"""
    check = str(row.get("local_check") or "")
    if check == "match":
        return MARK_DONE + " 一致"
    if check == "mismatch":
        return MARK_FAIL + " 不一致"
    if check == "no_local":
        return MARK_IDLE + " 本机无副本"
    if check == "unreadable":
        return MARK_WAIT + " 本机不可读"
    if check == "local_only":
        return MARK_IDLE + " 仅本机（未云端比对）"
    return MARK_IDLE + " 未校验"


def _receipt_rows(rows: Any, *, with_model: bool = False) -> list[Row]:
    """收据行 → 表格行。``with_model=True`` 时在「时间」后加「模型」列（0.7.8 / #9 收据页）；
    默认 False 保持概览「最近收据」的 5 列不变（只加不改）。"""
    result: list[Row] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, Mapping):
            continue
        identifier = str(row.get("receipt_id") or row.get("id") or "")
        state = str(row.get("state") or row.get("status") or "")
        chinese = str(row.get("state_text") or STATE_TEXT.get(state, ""))
        # recorded = 服务端已记录但尚未校验：算「进行中」，不算「未知」也算不上「已通过」
        mark = (MARK_DONE if state in ("accepted", "verified", "ok", "done")
                else MARK_WAIT if state in ("pending", "buffered", "recorded")
                else MARK_FAIL if state in ("rejected", "expired", "failed", "error")
                else MARK_UNKNOWN)
        if state in ("rejected", "expired"):
            label = _reject_text(row.get("rejected_code"), row.get("reject_reason"), chinese or state)
        elif chinese:
            label = chinese
        elif state:
            label = state + "（未知状态）"          # 没登记的词原样显示，不猜
        else:
            label = "待回执"
        check_text = _local_check_text(row)
        code = str(row.get("rejected_code") or "").strip()
        short = (mark + " " + (chinese or state) + ((" " + code) if code else "")).strip()
        stamp = str(row.get("created_at") or row.get("ts") or "—")
        tokens = _num(row.get("tokens") or row.get("tokens_total"))
        if with_model:
            model = str(row.get("model") or "—")
            result.append(Row((identifier or "—", stamp, model, tokens,
                               mark + " " + label, check_text),
                              key=identifier, tone=tone_for_state(state),
                              narrow=((_short_id(identifier) or "—"), stamp, model, tokens,
                                      short,
                                      _LOCAL_CHECK_SHORT.get(
                                          str(row.get("local_check") or ""), check_text))))
            continue
        result.append(Row((identifier or "—", stamp,
                           tokens,
                           mark + " " + label, check_text),
                          key=identifier,
                          # 窄窗只留码，中文解释在详情抽屉/备注里，不丢信息也不挤爆列
                          narrow=((_short_id(identifier) or "—"),
                                  stamp,
                                  tokens,
                                  short,
                                  _LOCAL_CHECK_SHORT.get(
                                      str(row.get("local_check") or ""), check_text))))
    return result


#: #9（0.7.8）：收据状态 → 筛选用的四组（设计 09：全部 / 已结算 / 已拒绝 / 已过期）。
#: 状态域在 0.7.7 有 10+ 种取值，**枚举别漏**：未知状态归不进来就只在「全部」里出现（不丢行）。
_RECEIPT_STATE_GROUP = {
    "accepted": "settled", "verified": "settled", "ok": "settled", "done": "settled",
    "settled": "settled", "completed": "settled",
    "rejected": "rejected", "failed": "rejected", "error": "rejected",
    "expired": "expired",
}


def tone_for_state(state: str) -> str:
    return ("mint" if state in ("accepted", "verified", "ok", "done", "settled")
            else "amber" if state in ("pending", "buffered", "recorded")
            else "red" if state in ("rejected", "expired", "failed", "error")
            else "default")


def _receipt_time_ok(row: Mapping[str, Any], time_filter: str, now: datetime) -> bool:
    """时间筛选（近 7 天 / 今天 / 近 30 天 / 全部）。时间读不出来的行**不丢**（只受其它筛选约束）。

    时间窗的锚点是**快照 ``fetched_at``**（这次取数的时刻；没有才用本机当前时间）——
    与总览「近 24 小时」同一个锚点（:func:`_overview`），demo 数据也自洽。
    """
    if time_filter == "all":
        return True
    moment = _parse_ts(row.get("created_at") or row.get("issued_at") or row.get("ts"))
    if moment is None:
        return True
    delta = (now - moment).total_seconds()
    if time_filter == "today":
        return 0 <= delta <= 86400 or moment.date() == now.date()
    if time_filter == "7d":
        return delta <= 7 * 86400
    if time_filter == "30d":
        return delta <= 30 * 86400
    return True


def _filter_receipts(rows: list[Mapping[str, Any]], filters: Mapping[str, Any], *,
                     now: datetime | None = None) -> list[Mapping[str, Any]]:
    """收据筛选：**全部本机做**（设计 09：不发请求、不碰后端、不写账本）。"""
    time_filter = str(filters.get("time") or "7d")
    state_filter = str(filters.get("state") or "all")
    check_filter = str(filters.get("check") or "all")
    model_filter = str(filters.get("model") or "all")
    query = str(filters.get("q") or "").strip().lower()
    moment = datetime.now(timezone.utc) if now is None else now
    kept: list[Mapping[str, Any]] = []
    for row in rows:
        if not _receipt_time_ok(row, time_filter, moment):
            continue
        state = str(row.get("state") or row.get("status") or "")
        if state_filter != "all" and _RECEIPT_STATE_GROUP.get(state) != state_filter:
            continue
        check = str(row.get("local_check") or "")
        if check_filter == "unverified" and check in ("match", "mismatch"):
            continue
        if check_filter in ("match", "mismatch") and check != check_filter:
            continue
        if model_filter != "all" and str(row.get("model") or "") != model_filter:
            continue
        if query:
            hay = (str(row.get("receipt_id") or row.get("id") or "") + " "
                   + str(row.get("model") or "")).lower()
            if query not in hay:
                continue
        kept.append(row)
    return kept


def _recent_receipt_rows(rows: Any, limit: int) -> list[Row]:
    """按时间倒序取最新 ``limit`` 条收据，再映射成表格行。

    云端接口按受理时间倒序返回，本机/demo 数据可能升序；不能无条件 ``reversed()``，
    否则生产上会把最旧的几条当成「最近收据」。时间解析失败（或时间戳不可用）的条目
    保持原相对顺序排在后面，不会插到有时间的前面，也不会被倒序打乱。
    """
    raw = ([row for row in rows if isinstance(row, Mapping)]
           if isinstance(rows, (list, tuple)) else [])
    timed: list[tuple[float, int, Mapping[str, Any]]] = []
    untimed: list[Mapping[str, Any]] = []
    for index, row in enumerate(raw):
        moment = _parse_ts(row.get("created_at") or row.get("issued_at") or row.get("ts"))
        if moment is None:
            untimed.append(row)
            continue
        try:
            stamp = moment.timestamp()
        except (OverflowError, OSError, ValueError):
            untimed.append(row)
            continue
        timed.append((stamp, index, row))
    timed.sort(key=lambda item: (item[0], item[1]), reverse=True)
    ordered = [row for _, _, row in timed] + untimed
    return _receipt_rows(ordered[:max(0, int(limit))])


def _bench(snapshot: Snapshot) -> View:
    bench = _section(snapshot, "bench")
    gpu = _section(snapshot, "gpu")
    checks = bench.get("checks") if isinstance(bench.get("checks"), list) else []
    rows = []
    for check in checks:
        if not isinstance(check, Mapping):
            continue
        level = str(check.get("level") or "")
        mark = MARK_DONE if level == "ok" else MARK_FAIL if level == "error" else MARK_WAIT
        rows.append(Row((mark + " " + str(check.get("id") or "—"),
                         str(check.get("summary") or "—"),
                         str(check.get("next_step") or "—"))))
    devices = gpu.get("devices") if isinstance(gpu.get("devices"), list) else []
    result = bench.get("benchmark") if isinstance(bench.get("benchmark"), Mapping) else {}
    cards = (
        Card("CPU", str(bench.get("cpu_count") or "—") + " 核",
             "1 分钟负载 " + _num(bench.get("cpu_load_1m")), "default"),
        Card("内存", _bytes(bench.get("mem_total_bytes")), "可用 " + _bytes(bench.get("mem_available_bytes")), "default"),
        Card("磁盘可用", _bytes(bench.get("disk_free_bytes")), "总量 " + _bytes(bench.get("disk_total_bytes")), "default"),
        Card("GPU", _count(snapshot, "gpu",
                           (str(len(devices)) + " 块") if devices else "无可用 GPU"),
             str(gpu.get("note") or "—"), "mint" if devices else "muted"),
        Card("sha256", (str(result.get("hash_mbps")) + " MB/s") if result else "未运行",
             "本地计算，不联网", "default"),
        Card("浮点 / 整数", ((str(result.get("float_mops")) + " / " + str(result.get("int_mops")) + " Mops/s")
                            if result else "未运行"), "≤10 秒预算", "default"),
    )
    return View(
        key="bench", title="性能基准",
        subtitle="环境检测 + CPU/内存/磁盘 + 可选 GPU",
        cards=cards,
        table=Table(("检查项", "结论", "下一步"), tuple(rows),
                    note="检查项来自本机只读探测", empty="环境检测暂不可用", title="环境检测"),
        actions=(Action("bench.run", "开始跑分（≤10 秒）", primary=True),
                 copy_action("bench.copy", "结果")),
        unavailable=_missing(snapshot, ("bench",)),
        notes=("跑分只做本地计算：sha256 吞吐 / 浮点 / 整数；不上传、不写 store。",),
    )


#: 探针失败分类 → 客户能看懂的原因（``upstream.ProbeOutcome.error_class`` 的取值）。
#:
#: 设计 40-UX §3.3「原因」一行：映射表 + 「其余原样 + （未登记的原因）」。
#: **不许**只显示英文错误码——客户看不懂 ``stream_failed`` 是什么意思。
PROBE_REASON_TEXT = {
    "timeout": "超时（上游没在时限内回话）",
    "unauthorized": "密钥被拒（401；检查 Key 是否过期/权限）",
    "http_5xx": "上游 5xx（对方服务异常，稍后重试）",
    "stream_failed": "流式不可用（stream_failed）；仍按非流式公告",
    "model_not_listed": "上游 /models 里没有这个模型（清单或模型名不对）",
    "not_listed": "上游 /models 里没有这个模型（清单或模型名不对）",
    "usage_missing": "上游没回 usage（用量对不上，报价会保守）",
    "budget": "本轮探测预算用完（下一轮继续）",
    "disabled": "模型已停用（不参与探测与公告）",
    "network": "网络不通（DNS/连接被拒）",
    "invalid_response": "上游返回的不是兼容格式（不是 OpenAI/Anthropic 形状）",
}

#: 图 08（0.7.8 / #8）：``probe.py`` 写的是 ``error_class = "http_" + status``（如 ``http_503``），
#: 旧映射表只有 ``http_5xx`` → 命中不到时界面上只剩裸英文码。503 单独一句话（owner 现场）。
PROBE_HTTP_503_TEXT = "上游 503（对方服务暂时不可用，稍后重试）"


def probe_reason_text(error_class: object) -> str:
    """探针 ``error_class`` → 客户能看懂的一句话（空串 = 没失败原因）。

    设计 40-UX §3.3 + 图 08：表内命中用表里的句子；``http_NNN`` 先归一（503 单独一句，
    其余 5xx / 4xx 给状态码 + 方向）；表里没有、也不是 http 状态码 → 原文 +
    「（未登记的原因）」（不吞掉）。人话在前、原值在 ``[...]`` 里留着（排障能搜英文码）。
    """
    text = str(error_class or "").strip()
    if not text:
        return ""
    mapped = PROBE_REASON_TEXT.get(text)
    if mapped:
        return mapped + " [" + text + "]"
    code = text[5:] if text.startswith("http_") else ""
    if code.isdigit():
        status = int(code)
        if status == 503:
            return PROBE_HTTP_503_TEXT + " [" + text + "]"
        if 500 <= status <= 599:
            return "上游 " + code + "（对方服务异常，稍后重试） [" + text + "]"
        return "上游 " + code + "（请求被拒；检查模型名 / 链接 / Key 权限） [" + text + "]"
    return text + "（未登记的原因）"

#: 探针「上次结论」的年龄 → 人话（设计 40-UX §3.3：相对时间 + 「从未」）
def _short_url(text: str) -> str:
    """``https://api.example.com/v1`` → ``api.example.com/v1``（列宽有限，去掉协议头）。"""
    value = str(text or "").strip()
    for prefix in ("https://", "http://"):
        if value.lower().startswith(prefix):
            value = value[len(prefix):]
            break
    return value.rstrip("/") or "—"


def _ago(seconds: Any) -> str:
    try:
        value = int(seconds)
    except (TypeError, ValueError):
        return "从未"
    if value < 0:
        return "刚刚（时钟回拨）"
    if value < 60:
        return str(value) + " 秒前"
    if value < 3600:
        return str(value // 60) + " 分钟前"
    return str(value // 3600) + " 小时前"


def _probe_state(row: Mapping[str, Any], *, fresh_window: int, quote_window: int) -> tuple[str, str]:
    """探针行 →（状态标签, tone）。三态不许混：``None``（没探过）≠ ``False``（探过但失败）。"""
    if not row.get("enabled", True):
        return "已停用", "muted"
    marked = [row.get("inference_ok"), row.get("stream_ok"), row.get("usage_ok")]
    if all(item is None for item in marked):
        return "未探测", "muted"
    if row.get("announceable") is True:
        return "可公告", "mint"
    if row.get("inference_ok") is True:
        if row.get("fresh") is False:
            age = row.get("probe_age_s")
            return ("结论过期（报价已停，公告还剩 " + str(max(0, int(fresh_window)
                                                          - int(age or 0)) // 60)
                    + " 分钟）" if isinstance(age, int) else "结论过期"), "amber"
        if row.get("stream_ok") is False:
            return "降级：流式不可用", "amber"
        return "降级", "amber"
    return "失败", "red"


def _models(snapshot: Snapshot) -> View:
    models = _section(snapshot, "models")
    probe = models.get("probe") if isinstance(models.get("probe"), Mapping) else {}
    probe_rows = probe.get("rows") if isinstance(probe.get("rows"), list) else []
    # 图 08（0.7.8 / #8）：探测进行中 → 按钮变「⟳ 探测中… N/M」+ 进度条 + 当前行「探测中…」。
    # 进度由 controller 写在快照的 ``models.probe_progress``（worker 线程写、主线程轮询重画）。
    progress = (models.get("probe_progress")
                if isinstance(models.get("probe_progress"), Mapping) else {})
    probing = str(progress.get("state") or "") == "probing"
    try:
        probe_done = int(progress.get("done") or 0)
        probe_total = int(progress.get("total") or 0)
    except (TypeError, ValueError):
        probe_done = probe_total = 0
    probe_current = str(progress.get("current") or "")
    # 兜底值必须来自 facts：写死 900/600 的话，旧快照（没有这两个键）会渲染出
    # 「公告还剩 3 分钟」这种与新窗口（25 h）不符的话（CHG-20261121-PROBE-DAILY）。
    fresh_window = int(probe.get("fresh_window_s") or facts.PROBE_FRESH_S)
    quote_window = int(probe.get("quote_window_s") or facts.PROBE_FRESH_AFTER_S)

    # ── 探针表（D 的主战场：纯投影 probe_details()，不重算门控）
    rows: list[Row] = []
    counts = {"announceable": 0, "failed": 0, "never": 0}
    for item in probe_rows:
        if not isinstance(item, Mapping):
            continue
        state_text, tone = _probe_state(item, fresh_window=fresh_window,
                                        quote_window=quote_window)
        # 三态渲染：True ✓ / False ✗ / None —（None **不是** False，设计 40-UX §3.3 硬要求）
        def tri(value: Any) -> str:
            return MARK_DONE if value is True else (MARK_FAIL if value is False else "—")
        error_class = str(item.get("probe_error_class") or "")
        reason = probe_reason_text(error_class)
        if state_text == "可公告":
            counts["announceable"] += 1
        elif state_text == "未探测":
            counts["never"] += 1
        elif state_text in ("失败", "已停用"):
            counts["failed"] += 1
        model_id = str(item.get("model") or "—")
        upstream = str(item.get("base_url") or item.get("upstream_id") or "—")
        probed_ago = _ago(item.get("probe_age_s"))
        if probing and probe_current and str(item.get("upstream_id") or "") == probe_current:
            probed_ago = "探测中…"                 # 图 08 ③：当前上游那一行的「最近探测」→ 探测中…
        rows.append(Row((model_id, _short_url(upstream), probed_ago,
                         tri(item.get("inference_ok")), tri(item.get("stream_ok")),
                         tri(item.get("usage_ok")), state_text, reason or "—"),
                        key=str(item.get("upstream_id") or "") + "/" + model_id,
                        tone=tone, note=("失败原因：" + reason) if reason else ""))
    probe_table = Table(("模型", "上游", "最近探测", "L2", "L3", "用量", "状态", "原因"),
                        tuple(rows),
                        note=str(probe.get("unavailable") or ""),
                        empty="还没有接入任何中转站：去「提供 Token Plan」接入后这里才有探针结论", title="模型探测")

    # ── 云端目录（原 4 列，保留为附加表：它是「云端认为该有哪些模型」，与探针事实互补）
    catalog = models.get("catalog") if isinstance(models.get("catalog"), list) else []
    catalog_rows: list[Row] = []
    for row in catalog:
        if not isinstance(row, Mapping):
            continue
        offerable = bool(row.get("offered", True))
        reason = str(row.get("reason") or "")
        mark = MARK_DONE + " 可提供" if offerable else MARK_FAIL + " 不兼容"
        catalog_rows.append(Row((str(row.get("id") or "—"), _num(row.get("context")), mark,
                                 reason or ("按当前资源可提供" if offerable else "原因未下发")),
                                key=str(row.get("id") or ""), disabled=not offerable))
    local = models.get("local") if isinstance(models.get("local"), list) else []
    if probing:
        # 图 08 ②③：点击后立刻有反馈——按钮禁用 + 进度（探测期间再点会说「已忽略」）
        probe_actions = [Action(
            "probe.run",
            "⟳ 探测中…" + ((" " + str(probe_done) + "/" + str(probe_total)) if probe_total else ""),
            primary=True, enabled=False, reason="上一次探测还没结束，已忽略")]
    else:
        probe_actions = [Action("probe.run", "立即探测（全部上游）", primary=True,
                                enabled=bool(probe_rows),
                                reason="还没有接入上游" if not probe_rows else "")]
    probe_cards = [
        Card("可公告", str(counts["announceable"]) + " 个",
             "探针通过即可供模型；复检只降分级、不停供", "mint" if counts["announceable"] else "muted"),
        Card("探针失败 / 停用", str(counts["failed"]) + " 个",
             "看右列原因逐条修", "red" if counts["failed"] else "muted"),
        Card("从未探测", str(counts["never"]) + " 个",
             "点「立即探测」补一次", "amber" if counts["never"] else "muted"),
        Card("本地已应用", _count(snapshot, "models", str(len(local)) + " 个"),
             "本地同步状态", "default"),
    ]
    if probing:
        # 进度条（图 08）：⟳ 探测中… 3 / 7 + 「正在探测第 4 个（gpt-5.2）… 每个上游一次 L1+L2」
        probe_cards.insert(0, Card(
            "探测进度",
            (str(probe_done) + " / " + str(probe_total)) if probe_total else "探测中…",
            "正在探测第 " + str(probe_done + 1) + " 个（" + (probe_current or "…") + "）… "
            "每个上游一次 L1+L2，约 1–3 秒",
            "default",
            progress=("探测中",
                      (probe_done / probe_total) if probe_total else None,
                      (str(probe_done) + "/" + str(probe_total)) if probe_total else "")))
    return View(
        key="models", title="模型与探针",
        subtitle="探针事实（L2/L3/用量/新鲜度/失败原因）· 云端目录",
        cards=tuple(probe_cards),
        table=probe_table,
        tables=(Table(("模型", "上下文", "状态", "原因 / 说明"), tuple(catalog_rows),
                      note=str(models.get("note") or ""), empty="云端目录暂不可用", title="模型目录"),),
        # G1-1（RC14 P0）：**摘掉**「保存并上报意向」这颗按钮（键名见 commit / NODE.md）。
        # 表里根本没有开关控件，副标题却写「逐模型开关」，按钮点了又永远无声
        # （云端意向上报接口未接线）——虚假承诺比缺按钮更伤。
        # 等「一 Key 多模型 + 逐模型底价」把上报端点接上再加回（见「提供 Token Plan」页）。
        actions=tuple(probe_actions),
        unavailable=_missing(snapshot, ("models",)),
        notes=("模型只要首次探针通过就持续可供（等级按 25 小时等级窗口随复检升降），"
               "报价按 " + str(quote_window // 60) + " 分钟窗口刷新（提前停报防半窗口）。",
               "从未通过探针的模型不可供；复检过了但窗口外只降分级，不停供——不是「设置没生效」。",
               "模型开关与底价在「提供 Token Plan」页设置；本页只读探针事实。"),
    )


def _gpu(snapshot: Snapshot) -> View:
    gpu = _section(snapshot, "gpu")
    devices = gpu.get("devices") if isinstance(gpu.get("devices"), list) else []
    rows = []
    for device in devices:
        if not isinstance(device, Mapping):
            continue
        rows.append(Row((str(device.get("name") or "—"), str(device.get("vendor") or "—"),
                         (str(device.get("memory_used_mb")) + " / "
                          + str(device.get("memory_total_mb")) + " MB"),
                         (str(device.get("temperature_c")) + " °C"),
                         (str(device.get("utilization_pct")) + " %"))))
    present = bool(gpu.get("present")) and bool(rows)
    return View(
        key="gpu", title="GPU 监控",
        subtitle="nvidia-smi 优先，rocm-smi 兜底",
        cards=(Card("GPU 数量",
                    _count(snapshot, "gpu", str(len(rows)) if present else "0（无可用 GPU）"),
                    str(gpu.get("note") or "—"), "mint" if present else "muted"),),
        table=Table(("型号", "厂商", "显存 已用/总", "温度", "利用率"), tuple(rows),
                    note=str(gpu.get("note") or ""),
                    empty="本机无可用 GPU（nvidia-smi / rocm-smi 都没有输出）", title="显卡"),
        actions=(Action("gpu.refresh", "刷新"),),
        unavailable=_missing(snapshot, ("gpu",)),
        notes=("没有 GPU 不隐藏本页；显存/温度/利用率只在真读到时展示。",),
    )


def _tasks(snapshot: Snapshot) -> View:
    tasks = _section(snapshot, "tasks")
    rows = []
    for row in tasks.get("rows") if isinstance(tasks.get("rows"), list) else []:
        if not isinstance(row, Mapping):
            continue
        status = str(row.get("state") or row.get("status") or "")
        chinese = str(row.get("state_text") or STATE_TEXT.get(status, ""))
        # 状态列：中文 + 原词（原词是契约里的词，别只给翻译）；没登记的词原样 + 「未知状态」
        label = (chinese + "（" + status + "）") if chinese else (
            status + "（未知状态）" if status else "—")
        # 「在途」是独立的布尔字段，不能拿来顶替 state
        if row.get("inflight"):
            label += " · 进行中"
        mark = (MARK_DONE if status in ("settled", "corrected", "done", "completed", "ok")
                else MARK_WAIT if (row.get("inflight") or status in
                                   ("running", "queued", "pending"))
                else MARK_FAIL if status in ("failed", "error", "rejected", "expired")
                else MARK_UNKNOWN)
        tone = ("mint" if mark == MARK_DONE else "amber" if mark == MARK_WAIT
                else "red" if mark == MARK_FAIL else "muted")
        elapsed = str(row.get("elapsed_s") or row.get("duration_s") or "")
        rows.append(Row((str(row.get("id") or row.get("task_id") or "—"), mark + " " + label,
                         elapsed or ("进行中" if row.get("inflight") else "—"),
                         _num(row.get("tokens") or row.get("tokens_total")),
                         str(row.get("receipt_id") or "—")),
                        key=str(row.get("id") or row.get("task_id") or ""), tone=tone))
    return View(
        key="tasks", title="任务队列",
        subtitle="本地在途 / 云端任务（谁先有数据用谁）",
        cards=(Card("队列", _count(snapshot, "tasks", str(len(rows)) + " 条"),
                    ("来源：" + _origin_text(tasks.get("origin"))), "default"),),
        table=Table(("任务", "状态", "耗时", "Tokens", "收据号"), tuple(rows),
                    narrow_hide=("耗时", "收据号"),
                    note=str(tasks.get("note") or ""),
                    empty=_empty_text(snapshot, "tasks", "当前没有任务"), title="任务"),
        actions=(Action("tasks.refresh", "刷新"),),
        unavailable=_missing(snapshot, ("tasks",)),
        # F26（2026-11-24 真机）：原来这行把内部字段名（inflight/recorded/settled）
        # 写给客户看。客户只需要知道「状态是什么意思、下一步做什么」。
        notes=("状态：进行中 = 正在算；已完成 = 结果已记账（可点开看收据号）。",
               "点一行看详情：耗时、tokens、收据号。"),
    )


def _receipts(snapshot: Snapshot) -> View:
    receipts = _section(snapshot, "receipts")
    raw_rows = [row for row in (receipts.get("rows") or []) if isinstance(row, Mapping)]
    # #9（0.7.8）：筛选状态来自 controller 注入的 receipts["filter"]（本机视图状态，不写配置）。
    # 筛选全部在**本机**做：对已取到的行过滤，不触发任何云端/CLI 请求。
    filters = receipts.get("filter") if isinstance(receipts.get("filter"), Mapping) else {}
    time_filter = str(filters.get("time") or "7d")
    state_filter = str(filters.get("state") or "all")
    check_filter = str(filters.get("check") or "all")
    model_filter = str(filters.get("model") or "all")
    query = str(filters.get("q") or "").strip()
    # 0.7.8（#9）：时间窗以快照 fetched_at 为锚点（demo 的收据是 2026-10-31/11-01 的，
    # 快照 fetched_at=2026-11-01T12:00+0800 → 「近 7 天 / 今天」都筛得到，不靠本机墙钟）。
    anchor = _parse_ts(snapshot.fetched_at) or datetime.now(timezone.utc)
    filtered_rows = _filter_receipts(raw_rows, filters, now=anchor)
    rows = _receipt_rows(filtered_rows, with_model=True)
    # 审计 P2-4（2026-12-13）：``enabled`` 必须等于"真能做"，做不了就置灰 + 说原因。
    # 「校验选中收据」没有选中行时点下去只能是空操作，所以把选中态也纳入启用条件
    # （选中态由 controller 注入本 section 的 ``selected``，与 Token Plan 的
    # ``selected_model`` 同一套口径）。
    selected = str(receipts.get("selected") or "")
    if not raw_rows:
        verify_reason = "没有可校验的收据"
    elif not selected:
        verify_reason = "先在下面的列表里选中一条收据，再点这里"
    else:
        verify_reason = ""
    verified = sum(1 for row in raw_rows if str(row.get("local_check") or "") == "match")
    mismatch = sum(1 for row in raw_rows if str(row.get("local_check") or "") == "mismatch")
    no_local = sum(1 for row in raw_rows if str(row.get("local_check") or "") == "no_local")
    local_only = sum(1 for row in raw_rows
                     if str(row.get("local_check") or "") == "local_only")
    # 汇总只统计**当前筛选结果**（设计 09：共 48 条 · 符合 12 条 · 本机校验：一致 10 · 不一致 0 · 未校验 2）
    shown_match = sum(1 for row in filtered_rows
                      if str(row.get("local_check") or "") == "match")
    shown_mismatch = sum(1 for row in filtered_rows
                         if str(row.get("local_check") or "") == "mismatch")
    shown_unchecked = len(filtered_rows) - shown_match - shown_mismatch
    summary = ("共 " + str(len(raw_rows)) + " 条 · 符合 " + str(len(filtered_rows)) + " 条"
               + " · 本机校验：一致 " + str(shown_match) + " · 不一致 " + str(shown_mismatch)
               + " · 未校验 " + str(shown_unchecked))
    if not raw_rows:
        verify_meta = "没有收据可校验"
    elif local_only == len(raw_rows):
        verify_meta = "仅本机副本：云端受理记录暂不可用，未做云端比对"
    elif no_local == len(raw_rows):
        verify_meta = "本机无副本：云端受理 ≠ 本机校验过"
    else:
        verify_meta = "本机无副本 " + str(no_local) + " 张" + (
            "；不一致 " + str(mismatch) + " 张" if mismatch else "") + (
            "；仅本机 " + str(local_only) + " 张" if local_only else "")
    # F39（2026-11-24 真机）：datasource 在「没有行」时把 note 也写成「还没有收据」，
    # 而空表本身已经印了一次 —— 同一句话在一页里出现两遍。空表时这条 note 与空态重复，丢掉。
    _empty = _empty_text(snapshot, "receipts", "还没有收据")
    if raw_rows and not filtered_rows:
        _empty = "没有符合筛选的收据 → 换个时间范围试试 / 清空筛选"      # 设计 09 空态
    _note = str(receipts.get("note") or "")
    if not rows and _note.strip() == _empty.strip():
        _note = ""
    # 模型筛选的可选项来自当前行（本机取 distinct，不额外请求）
    models = sorted({str(row.get("model") or "") for row in raw_rows
                     if str(row.get("model") or "")})
    model_options = (("all", "全部"),) + tuple((name, name) for name in models)
    cache = receipts.get("cache") if isinstance(receipts.get("cache"), Mapping) else {}
    stale_banner = ""
    if cache:
        if cache.get("stale"):
            # 设计 09：云端取不到时读上次缓存 → 黄条（unavailable 在 app 里是琥珀色那一行）
            cache_text = ("显示 " + str(cache.get("fetched_at") or "上次")
                          + " 的缓存 · 云端暂时取不到，点「刷新（强制重拉）」再试")
            stale_banner = ("显示 " + str(cache.get("fetched_at") or "上次") + " 的缓存"
                            + ("（" + str(cache.get("reason")) + "）"
                               if cache.get("reason") else "")
                            + "：云端收据暂时取不到，这是上次拿到的")
        elif bool(cache.get("cached")):
            cache_text = ("数据来自 " + str(cache.get("fetched_at") or "上次")
                          + " 缓存 · " + str(cache.get("ttl_s") or 60) + " 秒后过期")
        else:
            cache_text = "刚刚更新（" + str(cache.get("fetched_at") or "--:--")
            cache_text += "）· 缓存 " + str(cache.get("ttl_s") or 60) + " 秒"
    else:
        cache_text = ""
    return View(
        key="receipts", title="收据",
        subtitle="每张收据都有平台签名，本机可以独立核对；对不上就是有问题",
        cards=(Card("收据总数", _count(snapshot, "receipts", str(len(filtered_rows)) + " 张"),
                    "来源：" + _origin_text(receipts.get("origin")), "default"),
               Card("本机已验证", _count(snapshot, "receipts", str(verified) + " 张"),
                    verify_meta, "mint" if verified else "muted")),
        filters=(Filter("receipts_time", "时间", options=(
                     ("7d", "近 7 天"), ("today", "今天"), ("30d", "近 30 天"), ("all", "全部")),
                     value=time_filter, action="receipts.filter"),
                 Filter("receipts_state", "状态", options=(
                     ("all", "全部"), ("settled", "已结算"), ("rejected", "已拒绝"),
                     ("expired", "已过期")), value=state_filter, action="receipts.filter"),
                 Filter("receipts_check", "本机校验", options=(
                     ("all", "全部"), ("match", "一致"), ("mismatch", "不一致"),
                     ("unverified", "未校验")), value=check_filter, action="receipts.filter"),
                 Filter("receipts_model", "模型", options=model_options, value=model_filter,
                        action="receipts.filter"),
                 Filter("receipts_q", "搜索", kind="text", value=query,
                        action="receipts.filter", hint="收据号 / 模型，回车生效")),
        table=Table(("收据号", "时间", "模型", "Tokens", "状态", "本机校验"), tuple(rows),
                    note=_note, empty=_empty,
                    narrow_hide=("时间", "模型", "Tokens"),
                    narrow_headers=(("本机校验", "校验"),), title="收据明细"),
        actions=(Action("receipts.verify", "校验选中收据",
                        enabled=not verify_reason, reason=verify_reason),
                 Action("receipts.refresh", "刷新（强制重拉）")),
        unavailable=tuple(_missing(snapshot, ("receipts",)))
                    + ((stale_banner,) if stale_banner else ()),
        notes=tuple(filter(None, (
            summary,
            cache_text,
            "状态列是云端受理结果（accepted/rejected/expired）；「本机校验」列才是本机比对结论。",
            "哈希与 seq 可以原样复制给对方核对；颜色只用来弱化，不承载信息。",
        ))),
    )


def _earnings(snapshot: Snapshot) -> View:
    earnings = _section(snapshot, "earnings")
    available = snapshot.ok("earnings")
    payouts = earnings.get("payouts") if isinstance(earnings.get("payouts"), list) else []
    rows = []
    for row in payouts:
        if not isinstance(row, Mapping):
            continue
        ident = str(row.get("id") or row.get("txid") or "—")
        amount = _num(row.get("amount"))
        currency = str(row.get("currency") or "USDT")
        status = str(row.get("status") or "—")
        created = str(row.get("created_at") or "—")
        # 窄窗状态只留中文（「已记录（recorded）」在 163px 里会被切一半，原词在详情抽屉里）
        short_state = status.split("（", 1)[0] if "（" in status else status
        rows.append(Row((ident, amount, currency, status, created),
                        narrow=(_short_id(ident) or "—", amount, currency, short_state, created)))
    currency = str(earnings.get("currency") or "USDT")
    return View(
        key="earnings", title="收益",
        # 副标题只做「这是哪一页」；结算口径统一引用常量（不再各处手写一句）
        subtitle="收益明细 · " + SETTLE_NOTE,
        cards=(Card("今日", _money(snapshot, "earnings", earnings.get("today"), currency),
                    # 「完成即结算」会和「待结算」自相矛盾：今日只说「已经进了结算流程」
                    _today_note(earnings.get("today")) or "今天完成，已进入结算流程", "mint"),
               Card("待结算", _money(snapshot, "earnings", earnings.get("pending")),
                    "结算中不代表到账", "amber"),
               Card("已结算", _money(snapshot, "earnings", earnings.get("settled")),
                    "链上确认后计入", "default"),
               Card("余额（可用）",
                    ("暂不可用" if earnings.get("balance_note") and
                     earnings.get("balance") is None
                     else _money(snapshot, "earnings", earnings.get("balance"))),
                    # 余额卡**不许**暗示可提现（owner D-2）：meta 只留「这一列是余额」
                    "可用余额以云端账单为准（本页只显示云端下发的数）", "muted")),
        table=Table(("明细", "金额", "币种", "状态", "时间"), tuple(rows),
                    narrow_hide=("币种", "时间"),
                    note=str(earnings.get("note") or ""),
                    empty=(UNAVAILABLE if not available else "暂无计费明细"), title="计费明细"),
        # 审计 P2-4：``reason`` 只属于**置灰**态；可点却带一句"没有记录"= 自相矛盾
        actions=(Action("earnings.export", "导出明细", enabled=bool(rows),
                        reason="" if rows else
                        ("暂不可用" if not available else "没有可导出的记录")),),
        unavailable=_missing(snapshot, ("earnings",)),
        notes=tuple(filter(None, (
            "金额原样展示，不预测、不承诺收益；额度只能抵扣推理。",
            ("余额暂不可用：" + str(earnings.get("balance_note"))) if (
                earnings.get("balance_note") and earnings.get("balance") is None) else "",
        ))),
    )


# ── A2（本机 Agent）接入：功能说明 + 可粘贴提示词（0.7.8 回流）────────────────────
# 票：``changes/CR-20261208-CLIENT-AGENT-A2-PROMPT.md``（§2 功能说明 / §3 提示词 / §4 五字段）。
# 旧分支 ``feat/client-nav-a2-20261208``（537ce6a + f2ff29f）已开发，0.7.7 漏带 →
# CHG-20261219-02 §18.3 决定 0.7.8 按 0.7.7 V5 导航结构原样移植（不 merge 整包、不重设计）。
# 文案一份两处用（客户端 + ``/console/agent``，CR §5.5）；A2_READY 解析留 0.7.9。
#: A2 清单的**首选落盘路径**（只在文案里出现；客户端不读、不写这个文件）
A2_MANIFEST_PATH = "~/.djb/a2.json"

#: 这一页到底在做什么：A1 / A2 两种共享接法的分工（客户语言，不出现内部词）
A2_ROLE = (
    "共享额度有两种接法：A1 在「绑定 Token Plan」里直填上游 Key（只存本机安全存储，"
    "Key 不出本机、日志不落明文）；A2 就是这一页 —— 你的 Agent 已经登录了订阅、拿不到"
    "可复制的 Key，于是让它在你自己的机器上起一个只监听 127.0.0.1 的转发口（proxy），"
    "请求由它转给它本来就能用的上游。凭据始终留在 Agent 里：客户端不读、平台不收。"
)

#: 三步入门（票面 §2 原话的三步，落在说明之后、提示词之前）
A2_STEPS = (
    "三步入门：① 在上面填上游请求地址（OpenAI 填到 /v1，Anthropic 填服务根地址，"
    "两路填一路就够）；② 把下面这段 A2 提示词整段交给你自己的 Agent；"
    "③ 让它在你的机器上把转发口起好，并把清单写进 " + A2_MANIFEST_PATH + "。"
)

#: 三条边界（票面 §2 末尾）：客户最需要知道「什么不会发生」
A2_BOUNDARY = (
    "三条边界：凭据不出你的设备；出口是你自己的 IP；A2 的转发口只绑 127.0.0.1 —— "
    "不开局域网、不开公网，也不改动其他 provider 的配置。"
)

#: 提示词前的说明（提示词本身只用占位符与默认值，不含任何密钥）
A2_PROMPT_LEAD = (
    "下面这段 A2 提示词只用占位符与默认值、不含任何密钥；照原样整段给你的 Agent 即可："
)

#: A2 提示词（票面 §3 v1 的落地版）：让客户**自己的** Agent 在本机造一个转发 proxy。
#:
#: 硬约束（测试会扫）：不出现任何真实凭据形态（``sk-`` / ``djb_sc_`` / ``Bearer`` /
#: 长 hex），``credential_ref`` 只写路径或环境变量名；只绑 127.0.0.1；清单落
#: :data:`A2_MANIFEST_PATH`。
#: #13（0.7.8 / CR-20261208 §3）：提示词的三个**实际取值**的来源 ——
#:   * PORT = 8791（CR §3 默认端口；客户端没有端口设置项）；
#:   * CONCURRENCY = facts.PRESET_CONCURRENCY[facts.DEFAULT_PRESET]（省心档 = 2；与让路页同一份常量）；
#:   * MODEL = token_plan 模型清单首项（没有就留占位「<可替换为你的模型 ID>」）。
A2_PROXY_PORT = 8791
A2_CONCURRENCY = int(facts.PRESET_CONCURRENCY.get(facts.DEFAULT_PRESET, 2))
A2_MODEL_FALLBACK = "<可替换为你的模型 ID>"

#: A2 提示词模板（票面 §3 v1 的落地版）：让客户**自己的** Agent 在本机造一个转发 proxy。
#: 三个 ``{{...}}`` 由 :func:`a2_prompt` 按实际值填；其余保持 CR §3 原话。
#:
#: 硬约束（测试会扫）：不出现任何真实凭据形态（``sk-`` / ``djb_sc_`` / ``Bearer`` /
#: 长 hex），``credential_ref`` 只写路径或环境变量名；只绑 127.0.0.1；清单落
#: :data:`A2_MANIFEST_PATH`。
A2_PROMPT_TEMPLATE = """\
你是我的 DJB A2 接入助手。目标：在这台机器上做一个只监听本机的转发代理（proxy），把 OpenAI / Anthropic 兼容请求转发给我这个 Agent 已经在用的上游额度。凭据只留在本机：不上传、不打印、不写进仓库、不发到聊天窗口。请直接动手，不要只给步骤说明。

客户端给我的参数：
- 监听地址：127.0.0.1:{{PORT}}（只许绑本机，禁止 0.0.0.0，不许开局域网/公网）
- 对外模型标识：{{MODEL}}（不是这个就换成我这条订阅实际能调的模型 ID）
- 并发上限：{{CONCURRENCY}}
- 清单落盘：~/.djb/a2.json（chmod 600）

第一步 选后端形态（选真能跑通的那种）：
A. HTTP 直转：我已经有能调通的 OpenAI / Anthropic 兼容上游地址，或本机能用环境变量、本机凭据文件调通。
B. CLI 包装：我只有订阅账号、没有可编程 Key —— 由 proxy 调本机 CLI，把输出转成 OpenAI 兼容响应。

第二步 写 proxy（单文件，优先 Python 3 标准库，不装新依赖），落盘到 ~/.djb/a2_proxy.py，必须实现：
1. GET  /healthz              → {"ok":true,"mode":"A 或 B"}，不含任何凭据
2. GET  /v1/models            → 至少包含 {{MODEL}}
3. POST /v1/chat/completions  → 转发；stream=true 时按 SSE 原样透传
4. POST /v1/messages          → （可选）Anthropic 形状：同样透传（请求/响应按 Anthropic 形状转发）
5. 并发超过 {{CONCURRENCY}} 就返回 429；上游 4xx/5xx 原样返回状态码与错误类型，绝不伪造成功
6. 不落请求正文；日志只记 method / path / status / latency_ms / usage token 数
7. 凭据只从环境变量或本机凭据文件读：不进命令行参数、不进日志、不进 git

第三步 跑起来并自测：后台启动（pid 写 ~/.djb/a2.pid）→ 请求 /healthz 与 /v1/models → 发一条 max_tokens=8 的最小请求，确认 200 且带回 usage。

第四步 写清单 ~/.djb/a2.json（chmod 600），五个字段缺一不可：
endpoint / model / credential_ref / concurrency_limit / receipt_sample
- credential_ref 只写路径或环境变量名（例如 env:你的变量名、~/.djb/a2.json），绝不写明文
- receipt_sample 用刚才那次真实调用的结构：{"model":…,"prompt_tokens":…,"completion_tokens":…,"latency_ms":…,"status":…}

第五步 只输出下面这一段，方便我粘回 DJB 客户端：
A2_READY
endpoint=http://127.0.0.1:{{PORT}}/v1
model={{MODEL}}
credential_ref=<路径或环境变量名>
concurrency_limit={{CONCURRENCY}}
receipt_sample=<一行 JSON>
mode=A|B

失败就输出 A2_FAILED: <HTTP 状态码或错误类型>，不要编造成功；如果我这条订阅根本没有任何可编程入口，就输出 A2_UNSUPPORTED: <原因>，我改用 A1（在客户端直接填 Key）。

约束：只用我已经有权使用的额度与接口；不读、不上传我的订阅凭据；不改动其他 provider 的配置；要装包、改系统设置、开防火墙时先问我；不把请求内容写进日志或文件。"""


def a2_prompt(*, port: int = A2_PROXY_PORT, concurrency: int = A2_CONCURRENCY,
              model: str = A2_MODEL_FALLBACK) -> str:
    """按**实际值**填 A2 提示词（CR-20261208 §3：``{{PORT}} / {{MODEL}} / {{CONCURRENCY}}``）。

    默认值 = 客户端默认渲染（端口 8791 / 并发 2 / 模型占位）；页面与复制按钮都走这里，
    不许各写一份。三个值都不含凭据。
    """
    text = A2_PROMPT_TEMPLATE
    text = text.replace("{{PORT}}", str(int(port)))
    text = text.replace("{{CONCURRENCY}}", str(int(concurrency)))
    text = text.replace("{{MODEL}}", str(model or A2_MODEL_FALLBACK).strip()
                        or A2_MODEL_FALLBACK)
    return text


#: 默认参数下的提示词（占位模型）——兼容旧引用；页面按快照走 :func:`agent_prompt_for`。
A2_PROMPT = a2_prompt()


def agent_prompt_for(snapshot: Snapshot) -> str:
    """这一页/复制按钮用的 A2 提示词：MODEL 取 ``token_plan`` 模型清单首项。"""
    plan = _section(snapshot, "token_plan")
    model = ""
    for item in (plan.get("models") or []):
        if isinstance(item, Mapping) and str(item.get("model") or "").strip():
            model = str(item.get("model")).strip()
            break
    return a2_prompt(model=model or A2_MODEL_FALLBACK)

#: 五字段回执契约（票面 §4）：客户端**只校验结构**，永不读取凭据值
A2_RECEIPT_NOTE = (
    "回执五字段（缺一不可）：endpoint / model / credential_ref / concurrency_limit / "
    "receipt_sample。credential_ref 只写引用 —— 清单路径 " + A2_MANIFEST_PATH +
    " 或环境变量名，绝不写明文；客户端只校验结构，不读取凭据。"
)


def _agent(snapshot: Snapshot) -> View:
    agent = _section(snapshot, "agent")
    upstream = agent.get("upstream") if isinstance(agent.get("upstream"), Mapping) else {}
    downlink = agent.get("downlink") if isinstance(agent.get("downlink"), Mapping) else {}
    # F-05（2026-12-18 真机）：空地址原来把「未设置」当成**字段值**预填进输入框 →
    # 什么都不改直接点「保存上行地址」，「未设置」会被 validate_url 当用户输入拒掉
    # （「OpenAI 请求地址必须是 http(s):// 开头的地址」报红、保存被拦）。
    # 改成 placeholder：空框才显示灰字，聚焦即清、失焦恢复；_on_action 收集草稿时
    # 占位态按空串提交（app.py 的 _placeholder_active），空 = 保持原值。
    openai_url = str(upstream.get("openai") or "")
    anthropic_url = str(upstream.get("anthropic") or "")
    return View(
        key="agent", title="Agent 接入",
        subtitle=("这一页让本机把上游模型的调用权交给 Agent 侧使用：客户端只转发、计量、"
                  "签收据，凭据始终留在你自己的 Agent 里。"
                  "① 客户端 → Agent 上行   ② Agent → TokenBank 下行"),
        cards=(Card("上行", "OpenAI + Anthropic 两路", "可编辑请求地址", "default"),
               Card("下行", "已下发" if downlink.get("url") else "未设置",
                    "只读地址 + scoped token（掩码）", "muted")),
        fields=(
            Field("OpenAI 请求地址", openai_url,
                  key="openai_base_url", editable=True, hint=BASE_URL_HINT,
                  placeholder="未设置"),
            Field("Anthropic 请求地址", anthropic_url,
                  key="anthropic_base_url", editable=True, hint=BASE_URL_HINT,
                  placeholder="未设置"),
            Field("下行 本机入口", str(downlink.get("url") or "未设置"), key="agent_downlink_url",
                  hint="只读：由服务端下发"),
            Field("下行 scoped token", str(downlink.get("token") or "—"), key="scoped_token",
                  secret=True, hint="只显示掩码，无法在此复制"),
        ),
        actions=(
            Action("agent.save", "保存上行地址", primary=True),
            # 提示词 38 行，客户要「整段粘给自己的 Agent」；notes 里的 Label 不能选中，
            # 没有这颗按钮，三步入门的第 ② 步就只能靠命令行导出（CR-20261208）。
            Action("agent.copy_prompt", "复制 A2 提示词", group="A2 接入"),
        ),
        unavailable=_missing(snapshot, ("agent",)),
        # CR-20261208：说明段 → 三步 → 边界 → 提示词 → 五字段（顺序即阅读顺序）。
        # 数据层自带 note 时放最后：它是本机事实（如「下行令牌只读展示」），不是教学文案。
        notes=tuple(filter(None, (
            A2_ROLE, A2_STEPS, A2_BOUNDARY, A2_PROMPT_LEAD, agent_prompt_for(snapshot),
            A2_RECEIPT_NOTE,
            str(agent.get("note") or "凭据不上屏、不进日志。"),
        ))),
    )


def _binding_bound(binding: Mapping[str, Any]) -> bool | None:
    """绑定态兼容：布尔 ``bound`` 优先，其次 ``state`` 字符串（active/bound/paired…）。"""
    if not binding:
        return None
    value = binding.get("bound")
    if isinstance(value, bool):
        return value
    state = str(binding.get("state") or "").strip().lower()
    if not state:
        return None
    if state in ("bound", "active", "paired", "online", "ok"):
        return True
    if state in ("unbound", "none", "detached", "revoked", "inactive"):
        return False
    return None


#: 上游验证状态 → （前缀，中文，语义色）。没登记的状态原样显示 + 「未知状态」，不猜。
_TOKEN_STATE = {
    "verified": (MARK_DONE, "已验证", "mint"),
    "declared": (MARK_WAIT, "已申报（待验证）", "amber"),
    "probing": (MARK_WAIT, "验证中", "amber"),
    "rejected": (MARK_FAIL, "验证未通过", "red"),
    "pending_declare": (MARK_WAIT, "暂未申报（云端未收到）", "amber"),
}

#: 空态文案（客户投诉的正是「找不到入口」，所以这句必须给出下一步而不是只说「暂无数据」）
TOKEN_PLAN_EMPTY = "你还没有接入任何 Token Plan，点下面「去接入配置」开始"


def _token_plan_rate(value: Any) -> str:
    """QPS 原样展示（整数值不带 .0）；None/缺字段给「—」，绝不补 0。"""
    if value is None or value == "" or isinstance(value, (bool, Mapping, list, tuple)):
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    return str(int(number)) if number.is_integer() else str(number)


def _token_plan_rows(rows: Any) -> list[Row]:
    """上游行：``id | 接入 | 验证状态 | 模型 | 最大 QPS | 最近验证``。

    「模型」列给 ``总数（已验证 n）``——只有探针首次通过（L2+）且上游启用的模型才可供，
    所以「总数」和「已验证」必须分开，不能把申报过的模型说成已共享。
    """
    result: list[Row] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, Mapping):
            continue
        identifier = str(row.get("id") or "")
        state = str(row.get("state") or "")
        mark, label, tone = _TOKEN_STATE.get(
            state, (MARK_UNKNOWN, (state + "（未知状态）") if state else "状态未知", "muted"))
        if row.get("enabled") is False:
            label += " · 已停用"                     # 停用 = 不公告，别让客户以为还在共享
            tone = "muted"
        total, verified = row.get("model_count"), row.get("verified_models")
        models = _num(total) + " 个" if isinstance(total, int) else "—"
        if isinstance(verified, int) and isinstance(total, int):
            models += "（已验证 " + str(verified) + "）"
        last = str(row.get("last_probe_at") or "—")
        result.append(Row((_short_id(identifier, 12) or "—", str(row.get("access_type") or "—"),
                           mark + " " + label, models, _token_plan_rate(row.get("max_qps")),
                           last),
                          key=identifier, tone=tone,
                          narrow=(_short_id(identifier, 6) or "—",
                                  str(row.get("access_type") or "—"),
                                  mark + " " + label.split("（")[0], models.split("（")[0],
                                  _token_plan_rate(row.get("max_qps")), last)))
    return result


def _token_plan_usage(plan: Mapping[str, Any], window: str) -> Mapping[str, Any]:
    """限额窗口（daily/weekly/monthly）的 ``used / limit``；缺了就是 {}（不编 0）。"""
    for item in plan.get("usage") or []:
        if isinstance(item, Mapping) and str(item.get("name") or "") == window:
            return item
    return {}


#: 底价列/卡片用的「生效来源」文案（RC14 J：客户得知道哪一层在起作用）
BID_SOURCE_TEXT = {
    "cloud": "云端覆盖",
    "local": "本机底价",
    "none": "未设价",
}

#: 一次性上报「为什么没发」的人话（``quotes.SKIP_*`` → 客户语言）。
#: 只用于 UI 的跳过说明；不上行、不含价格明细。
REPORT_SKIP_TEXT = {
    "disabled": "模型已停用",
    "zero_price": "未定价或 0 价",
    "invalid_price": "价格格式非法",
    "not_probed": "探针未通过",
    "stale_probe": "探针超过 10 分钟未复探",
    "upstream_gated": "上游被门控（停用/审核未过）",
    "duplicate": "同模型只发最便宜的一条",
}


def _suggested_price_text(row: Mapping[str, Any] | None) -> str:
    """云端建议价（minor/1M）→ 人读区间；缺一行就「—」，不补 0。"""
    if not isinstance(row, Mapping):
        return "—"
    low, high = row.get("price_min_minor"), row.get("price_max_minor")
    if isinstance(low, bool) or isinstance(high, bool):
        return "—"
    if isinstance(low, int) and isinstance(high, int) and low > 0 and high >= low:
        return f"{low / 100:.2f}–{high / 100:.2f} 元/百万"
    return "—"


def _suggested_price_values(row: Mapping[str, Any] | None) -> dict[str, str]:
    """云端建议价行 → 三价输入框的**建议文本**（仅用于灰色占位，不提交）。

    云端建议价只有输入/输出两列（``*_minor_per_million``，单位：分/百万），
    缓存命中价没有独立建议值；按行业常见折扣给“未命中 × 10%”作为可改的起点。
    任何缺失/0/非法值都不补 0：缺哪项就不给哪项的占位，避免把“没建议”伪装成“建议 0”。
    """
    from decimal import Decimal

    if not isinstance(row, Mapping):
        return {}

    def _usd(key: str) -> Decimal | None:
        raw = row.get(key)
        if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
            return None
        return (Decimal(raw) / Decimal(100)).quantize(Decimal("0.000001"))

    def _text(value: Decimal | None) -> str:
        if value is None:
            return ""
        return format(value.normalize(), "f")

    miss = _usd("input_minor_per_million")
    out = _usd("output_minor_per_million")
    values: dict[str, str] = {}
    if miss is not None:
        values["price_in_cache_miss"] = _text(miss)
        values["price_in_cache_hit"] = _text(
            (miss * Decimal("0.10")).quantize(Decimal("0.000001")))
    if out is not None:
        values["price_out"] = _text(out)
    return values


def _bid_rows(plan: Mapping[str, Any], bids: Mapping[str, Any]) -> list[Row]:
    """逐模型底价表：``模型 | 上游 | 目录 | 探针 | 本机底价 | 云端建议价 | 生效来源``。

    「生效来源」按「云端覆盖 > 本机底价 > 未设价」显示（云端没开通就给「待云端开通」，
    这一列是客户判断「我填的价到底有没有生效」的唯一依据，不许留空也不许写「未知」）。
    """
    local = bids.get("rows") if isinstance(bids.get("rows"), Mapping) else {}
    vectors = bids.get("vectors") if isinstance(bids.get("vectors"), Mapping) else {}
    cloud = bids.get("cloud") if isinstance(bids.get("cloud"), Mapping) else {}
    cloud_state = str(cloud.get("state") or "")
    cloud_pending = cloud_state != "ok"
    suggested: dict[str, Mapping[str, Any]] = {}
    if cloud_state == "ok":
        # state 不是 ok（empty/pending/error）时 models 可能是上一轮残留，不能继续展示旧建议价。
        for row in cloud.get("models") or []:
            if isinstance(row, Mapping) and row.get("model"):
                suggested[str(row["model"])] = row
    rows: list[Row] = []
    for item in plan.get("models") or []:
        if not isinstance(item, Mapping):
            continue
        model = str(item.get("model") or "")
        if not model:
            continue
        entry = local.get(model)
        price = str(entry.get("min_price") or "") if isinstance(entry, Mapping) else ""
        vector = vectors.get(model) if isinstance(vectors.get(model), Mapping) else {}
        # v1 账本没有三价：三列都退回 min_price，不把「未设置」伪装成 0。
        miss = str(vector.get("price_in_cache_miss") or price or "")
        hit = str(vector.get("price_in_cache_hit") or price or "")
        out = str(vector.get("price_out") or price or "")
        if cloud_pending & bool(price):
            source = ("本机底价（云端暂无建议价）" if cloud_state == "empty"
                      else "本机底价（云端未开通）")
        elif price:
            source = BID_SOURCE_TEXT["local"]
        else:
            source = BID_SOURCE_TEXT["none"]
        probe = ("✓ 可公告" if item.get("announceable") else
                 "✗ " + str(item.get("probe_error_class") or "未通过"))
        def _fmt(value: str) -> str:
            return (value + " 元/百万") if value else "未设价"

        rows.append(Row((model,
                         _short_id(str(item.get("upstream_id") or ""), 10) or "—",
                         "✓" if item.get("canonical") else "未映射",
                         probe,
                         _fmt(miss), _fmt(hit), _fmt(out),
                         (price + " 元/百万") if price else "未设价",
                         _suggested_price_text(suggested.get(model)),
                         source),
                        key=model,
                        tone="default" if price else "muted",
                        # 三价 + 旧字段 + 云端建议，列多；紧凑视图宁可整表横滚也不压错位。
                        narrow=()))
    return rows


def _plan_fee_bps(plan: Mapping[str, Any]) -> int:
    """优先读服务端费率快照（controller 注入/plan 元数据）；缺省回退默认策略。"""
    raw = plan.get("fee_bps")
    if isinstance(raw, int) and not isinstance(raw, bool) and 0 <= raw <= 10000:
        return raw
    snapshot = plan.get("fee_snapshot")
    if isinstance(snapshot, Mapping):
        raw = snapshot.get("fee_bps")
        if isinstance(raw, int) and not isinstance(raw, bool) and 0 <= raw <= 10000:
            return raw
    return facts.SERVICE_FEE_BPS


#: #4（0.7.8）：顶部步骤 tab（设计 03 的「步骤导航到顶部」）。原底部「步骤导航」按钮组
#: 整体搬到这里：tab 就是导航，点一下只切显示步骤（不改数据）。
_TOKEN_PLAN_STEP_TABS = (
    Action("token_plan.step_1", "① 绑定电脑"),
    Action("token_plan.step_2", "② 连接模型服务"),
    Action("token_plan.step_3", "③ 展示全部模型"),
    Action("token_plan.step_4", "④ 逐模型设置价格"),
    Action("token_plan.step_5", "⑤ 开始共享"),
)

# 0.7.6（REL-20261218-RM-088）：五步向导的步骤名（owner 2026-12-18 01:19 定稿）。
_TOKEN_PLAN_STEP_TITLES = {
    1: "绑定电脑",
    2: "连接模型服务",
    3: "展示全部模型",
    4: "逐模型设置价格",
    5: "开始共享",
}


def _recommend_token_plan_step(*, retired: bool, bound: bool | None,
                               has_upstream: bool, connectivity_ok: bool,
                               row_count: int, priced: int) -> int:
    """五步向导的**推荐下一步**（纯状态判定，不依赖用户上次点到哪一步）。

    0.7.4：业务动作成功后由状态重新推荐，不再被 ``step_explicit`` 永久锁住；
    「显示全部」只是换个视图，不改变推荐步。
    """
    if retired or bound is not True:
        return 1
    if not has_upstream and not connectivity_ok:
        return 2
    if row_count <= 0:
        # 0.7.6：测通但还没「② 保存链接」→ 留在第 2 步（旧版会跳去第 3 步，
        # 客户找不到刚点的「测试联通」结果在哪）。
        return 2
    if priced <= 0:
        # 已保存模型、还没设价：先到第 3 步「展示全部模型」，再逐模型设价。
        return 3
    if priced < row_count:
        return 4
    return 5


def token_plan_recommended_step(snapshot: Snapshot) -> int:
    """对外的推荐步计算（controller 写入快照也用同一口径）。"""
    plan = _section(snapshot, "token_plan")
    access = _section(snapshot, "access")
    daemon = _mapping(access.get("daemon"))
    retired = str(daemon.get("reason_code") or "") == "retired"
    bound, _ = binding_state(snapshot)
    has_upstream = (
        bool(str(plan.get("base_url") or "").strip())
        and bool(str(plan.get("secret_seen") or "").strip())
        and str(plan.get("secret_seen") or "").strip() != "未保存")
    conn = _mapping(plan.get("connectivity"))
    connectivity_ok = str(conn.get("state") or "") == "ok"
    bids = _mapping(plan.get("bids"))
    rows = _bid_rows(plan, bids)
    priced = sum(1 for row in rows if row.cells[4] != "未设价")
    return _recommend_token_plan_step(
        retired=retired, bound=bound, has_upstream=has_upstream,
        connectivity_ok=connectivity_ok, row_count=len(rows), priced=priced)


def _token_plan(snapshot: Snapshot) -> View:
    """共享 Token Plan：共享状态 + 我的上游 + 预算 + 今日用量 + 一个去配置的入口。"""
    plan = _section(snapshot, "token_plan")
    try:
        step = int(plan.get("step") or 0)
    except (TypeError, ValueError):
        step = 0
    if step not in (0, 1, 2, 3, 4, 5, 6):
        step = 0
    # #5（0.7.8）：贡献显示页的本机状态（controller 内存；没有 = 还没开始共享）
    contrib = plan.get("contrib") if isinstance(plan.get("contrib"), Mapping) else {}
    if step == 6 and not contrib:
        step = 0
    # TOKENPLAN v1 开关（默认关）：关 → 强制走 0.6.x 旧单页；开 → 五步向导默认。
    ui_v2 = bool(plan.get("ui_v2"))
    step_explicit = bool(plan.get("step_explicit"))
    show_all = bool(plan.get("show_all"))
    if not ui_v2:
        step = 0
    auto_report = (plan.get("auto_report") if isinstance(plan.get("auto_report"), Mapping)
                   else {})
    auto_on = bool(auto_report.get("enabled"))
    auto_text = str(auto_report.get("text") or "持续共享状态读不到")
    access = _section(snapshot, "access")
    config = access.get("config") if isinstance(access.get("config"), Mapping) else {}
    binding = access.get("binding") if isinstance(access.get("binding"), Mapping) else {}
    account = _section(snapshot, "account")
    profile = account.get("profile") if isinstance(account.get("profile"), Mapping) else {}
    security = account.get("security") if isinstance(account.get("security"), Mapping) else {}
    status = _section(snapshot, "status")
    receipts = _section(snapshot, "receipts")
    receipt_rows = [row for row in (receipts.get("rows") or []) if isinstance(row, Mapping)]
    # 绑定态走**唯一判定源**（#9）：总览 / 账户页 / 这里三处必须同一个答案
    bound, _plan_node_id = binding_state(snapshot)
    online = str(status.get("state") or "") == "online"
    state = str(status.get("state") or "")
    # 「清退」是云端不可逆状态：优先于 online/stopped 等进程态展示，否则客户会以为
    # 「进程在跑」就能继续共享（实际注册已被云端拒绝）。判据用 reason_code，不用中文标签。
    daemon = access.get("daemon") if isinstance(access.get("daemon"), Mapping) else {}
    retired = str(daemon.get("reason_code") or "") == "retired"
    state_text, state_tone = (
        (MARK_FAIL + " 已清退", "red") if retired else
        (MARK_DONE + " 已上线", "mint") if online else
        (MARK_WAIT + " 启动中", "amber") if state in ("starting", "updating") else
        (MARK_WAIT + " 已暂停", "amber") if state == "paused" else
        (MARK_IDLE + " 未运行", "muted") if state == "stopped" else
        (MARK_FAIL + " 错误", "red") if state == "error" else
        (MARK_UNKNOWN + " 状态未知", "muted"))
    if not snapshot.ok("status") and not retired:
        state_text, state_tone = MARK_UNKNOWN + " 暂不可用", "muted"
    bound_text, bound_tone = (
        (_flag(True, "已绑定", "未绑定"), "mint") if bound is True else
        (_flag(False, "已绑定", "未绑定"), "amber") if bound is False else
        (_flag(None, "已绑定", "未绑定"), "muted"))
    node_id = str(profile.get("node_id") or binding.get("node_id")
                  or config.get("node_id") or "—")
    rows = _token_plan_rows(plan.get("upstreams"))
    verified_upstreams = sum(1 for row in (plan.get("upstreams") or [])
                             if isinstance(row, Mapping)
                             and str(row.get("state") or "") == "verified")
    limits = plan.get("limits") if isinstance(plan.get("limits"), Mapping) else {}
    daily = _token_plan_usage(plan, "daily")
    used = daily.get("used")
    daily_limit = daily.get("limit", limits.get("daily_tokens"))
    budget = ("并发 " + _num(limits.get("concurrent")) + " · 每日 "
              + _num(limits.get("daily_tokens")) + " tokens")
    budget_meta = "周 " + (str(limits.get("weekly_tokens")) if limits.get("weekly_tokens")
                          else "未启用") + " · 月 " + (
        str(limits.get("monthly_tokens")) if limits.get("monthly_tokens") else "未启用")
    if not limits:
        # 限额读不到时不许说「周/月未启用」—— 那是把缺数据编成配置结论
        # （daemon 没起时 status 只回 state、不带 profile，这一支就是常态）
        budget, budget_meta = UNAVAILABLE, ""
    shared_value = (_num(used) + " tokens") if snapshot.ok("token_plan") else UNAVAILABLE
    shared_meta = ((str(len(receipt_rows)) + " 张收据 · 今日上限 " + _num(daily_limit))
                   if snapshot.ok("receipts") else UNAVAILABLE)
    notes: list[str] = []
    if retired:
        notes.append("这台节点已被云端清退（不可逆）：旧节点不会复活。点「去接入配置重新注册」"
                     "会用同一台机器开一个新节点 ID；拿到新 ID 后要在「账户与安全」重新绑定"
                     "网页端，才能继续共享。")
    if bound is False and not retired:
        notes.append("节点还没绑定：先去「账户与安全」用网页端一次性绑定码完成绑定，"
                     "再把 Token Plan 共享出去。")
    if snapshot.ok("token_plan") and not rows:
        notes.append(TOKEN_PLAN_EMPTY + "（A1 直填 Key / A2 本机代理，都在「接入配置」里）。")
    notes.append("验证状态来自本机探针（L2 推理通过）；"
                 "未验证的模型不可供，也不会产生共享收益；复检超窗只降分级。")
    notes.append("「最大 QPS」是本机按并发上限分摊给已验证模型的数值（公告口径），不是实测吞吐。")
    notes.append("逐模型三价（USD / 百万 token）：未命中=普通输入，命中=缓存输入，"
                 "输出=生成；命中价不得高于未命中价，输出价必须 > 0。"
                 "未设价的模型默认不共享，不会被云端当「未申报」静默跳过。")
    _ = None
    if not (snapshot.ok("access") and snapshot.ok("account")):
        notes.append("接入配置 / 账户数据暂不可用：绑定状态暂时无法确认，点「刷新」重试。")
    if plan.get("note"):
        notes.append(str(plan.get("note")))
    # E（RC14 IA 拆分）：原来只有一颗「去接入配置（添加上游 / 绑定节点）」——两件事挤在
    # 一句话里，跳到的是**本机设置**页，那里既不能添加上游也没有绑定按钮（死路）。
    # 现在拆成两颗，各自跳到真正能做这件事的地方：
    #   * 添加上游 → 本页「添加接入」（第 1 步就在下方，item 11 落地表单）
    #   * 绑定节点 → 账户与安全（绑定的唯一位）
    # F30（2026-11-24 真机）：七颗按钮挤一行，1360px 宽时右侧被裁（「开启中继接入」只露一半）。
    # 按「第 1 步 / 第 2 步」分组，每组一行 ≤4 颗。
    plan_actions = [Action("token_plan.add_upstream", "添加模型服务（填地址与密钥）",
                           primary=True, group="第 2 步 · 连接模型服务")]
    if retired:
        # 清退恢复不在本页直接重启（危险动作留在「接入配置」页二次确认）；
        # 这里只给唯一入口，避免客户在 Token Plan 页反复点「上报」。
        plan_actions.append(Action("token_plan.goto_access_reset",
                                   "去接入配置重新注册（清退恢复）",
                                   group="需要处理", nav="access", danger=True))
    if bound is True:
        plan_actions.append(Action("token_plan.bind_node", "已绑定这台电脑", enabled=False,
                                   group="第 1 步 · 绑定电脑",
                                   reason="已绑定 · 解绑/换绑在「账户与安全」"))
    else:
        plan_actions.append(Action("token_plan.bind_node", "绑定这台电脑（拿共享收益）",
                                   group="第 1 步 · 绑定电脑"))
    plan_actions.append(Action("token_plan.refresh", "刷新", group="第 1 步 · 绑定电脑"))

    # ── RC14 I/J：一 Key 多模型 + 逐模型底价（三步同页）
    bids = plan.get("bids") if isinstance(plan.get("bids"), Mapping) else {}
    bid_rows = _bid_rows(plan, bids)
    cloud = bids.get("cloud") if isinstance(bids.get("cloud"), Mapping) else {}
    cloud_pending = str(cloud.get("state") or "") != "ok"
    selected_model = str(plan.get("selected_model") or "").strip()
    suggested_rows: dict[str, Mapping[str, Any]] = {}
    if str(cloud.get("state") or "") == "ok":
        for item in cloud.get("models") or []:
            if isinstance(item, Mapping) and item.get("model"):
                suggested_rows[str(item["model"])] = item
    suggested_for_selected = _suggested_price_values(suggested_rows.get(selected_model))
    _vectors = bids.get("vectors") if isinstance(bids.get("vectors"), Mapping) else {}
    selected_vector = (_vectors.get(selected_model)
                       if isinstance(_vectors.get(selected_model), Mapping) else {})
    cloud_text = (("来源 " + str(cloud.get("source"))
                   + ("（回退自 " + str(cloud.get("fallback_from")) + "）"
                      if cloud.get("fallback_from") else ""))
                  if not cloud_pending else str(cloud.get("text") or "待云端开通"))
    priced = sum(1 for row in bid_rows if row.cells[4] != "未设价")
    conn = plan.get("connectivity") if isinstance(plan.get("connectivity"), Mapping) else {}
    conn_state = str(conn.get("state") or "idle")
    conn_text = str(conn.get("text") or "")
    conn_next = str(conn.get("next") or "")
    conn_tone = {"ok": "mint", "fail": "red", "running": "amber"}.get(conn_state, "muted")
    # R8-F6：一次性上报的状态 / 具体阻断（未绑定 / 无底价 / 进行中），不再用
    # 「云端接口未开通」这种过期文案——按钮该灰就灰，但理由必须是**现在**能做的事。
    report = plan.get("report") if isinstance(plan.get("report"), Mapping) else {}
    report_state = str(report.get("state") or "idle")
    report_text = str(report.get("text") or "")
    report_blocker = str(bids.get("report_blocker") or "")
    if retired:
        report_blocker = ("节点已被云端清退（不可逆）：先去「接入配置」重新注册这台机器，"
                          "拿到新节点 ID 并重新绑定后再上报底价")
    elif bound is not True:
        report_blocker = ("节点未绑定：先到「账户与安全」用网页端绑定码完成绑定，才能上报底价"
                          if bound is False else
                          "绑定状态未知：先到「账户与安全」确认节点已绑定，再上报")
    elif not report_blocker and priced == 0:
        report_blocker = "还没有可上报的底价：先在表格里选模型、填价、保存"
    if report_state == "running":
        report_blocker = "正在上报…（结果出来会自动更新，不用重复点）"
    # TOKENPLAN v1：默认按当前状态落到**推荐步**（首次进入 / 业务成功后都走这里）；
    # 用户点单个步骤只是临时看那一屏；「显示全部」也不锁自动推荐（0.7.4）。
    recommended_step = _recommend_token_plan_step(
        retired=retired, bound=bound,
        has_upstream=(bool(str(plan.get("base_url") or "").strip())
                      and bool(str(plan.get("secret_seen") or "").strip())
                      and str(plan.get("secret_seen") or "").strip() != "未保存"),
        connectivity_ok=(conn_state == "ok"),
        row_count=len(bid_rows), priced=priced)
    if ui_v2:
        if show_all:
            step = 0
        elif not step_explicit:
            step = 6 if contrib else recommended_step
    preview = bids.get("preview") if isinstance(bids.get("preview"), Mapping) else {}
    preview_models = [item for item in (preview.get("models") or [])
                      if isinstance(item, Mapping)]
    discover_note = str(plan.get("discover_note") or "")
    # TOKENPLAN v1：独立「确认开始共享」页（不再复用弹窗）；只留 2 颗按钮。
    if ui_v2 and plan.get("confirm_open"):
        _unpriced = max(0, len(bid_rows) - priced)
        _ready = (bound is True and conn_state == "ok" and priced > 0
                  and not report_blocker)
        _checks = (
            ("节点已绑定", "✅" if bound is True else "❌ 先去「账户与安全」完成绑定"),
            ("连接正常", "✅" if conn_state == "ok"
             else "⚠️ 还没测通：先回第 2 步点「① 测试联通」"),
            ("已定价", ("✅ " + str(priced) + " 个") if priced and not _unpriced
             else ("⚠️ 还有 " + str(_unpriced) + " 个未定价（不会共享）")),
        )
        return View(
            key="token_plan",
            title="确认开始共享",
            subtitle="只确认三件事：共享哪些模型、三价是多少、是否持续共享。",
            cards=(
                Card("共享模型", str(priced) + " / " + str(len(bid_rows)),
                     "已定价 / 全部"),
                Card("持续共享", "已开启" if auto_on else "未开启",
                     "关闭时只共享 2 分钟，到期自动停止接单"),
            ),
            notes=(tuple("共享前检查：" + _label + " " + _state
                         for _label, _state in _checks)
                   + ((("阻断：" + report_blocker),) if report_blocker else ())
                   + ("确认后平台会把请求路由到这台电脑；价格只保存在本机。",)),
            actions=(
                Action("token_plan.confirm_back", "返回修改", group="确认"),
                Action("token_plan.confirm_share", "确认开始共享", primary=True,
                       enabled=_ready,
                       reason="" if _ready else (report_blocker
                                                  or "还有未定价模型：先补价再共享")),
            ),
        )
    # #5（0.7.8 / 设计 05）：上报成功后的第 6 屏「贡献显示」（不再回推荐步）。
    if ui_v2 and contrib and step == 6:
        return _token_plan_contrib_view(snapshot, plan, contrib)
    fields = (
        Field("协议", str(plan.get("protocol") or ""), key="protocol", editable=True,
              choices=tuple(facts.UPSTREAM_PROTOCOLS),
              hint="推荐 " + facts.UPSTREAM_PROTOCOL_LABELS.get(
                  facts.DEFAULT_UPSTREAM_PROTOCOL, facts.DEFAULT_UPSTREAM_PROTOCOL)),
        Field("请求地址", str(plan.get("base_url") or ""), key="base_url", editable=True,
              prefill=False, hint=BASE_URL_HINT),
        # 密钥只存本机 0600；显示按钮由 Field.can_reveal 自动给（G7）
        Field("密钥", str(plan.get("secret_seen") or "未保存"), key="upstream_secret",
              editable=True, secret=True, prefill=False,
              hint="只存本机（0600）；云端只知道「已登记」",
              # #4（0.7.8 / 设计 03）：密钥行内「测试联通性」4 态（未测/测试中/成功/失败）；
              # 改协议/地址/密钥任一字段 → controller 的指纹对不上 → 自动回「未测」。
              inline_action=Action(
                  "token_plan.test_connectivity_inline",
                  {"running": "正在测试…", "ok": "重新测试",
                   "fail": "重试"}.get(conn_state, "测试联通性"),
                  enabled=conn_state != "running",
                  reason="正在测试这一条：结果出来会自动更新（不用重复点）"
                  if conn_state == "running" else "")),
        # RM-078：三价是主路径；旧版单价格只留作兼容入口，默认折叠进「高级」。
        # 以前它和三价并排，客户不知道「最低申报价」和「输出价」哪个才算数。
        Field("兼容价（旧版单价格）", str(plan.get("selected_price") or ""), key="min_price",
              editable=True, prefill=False, advanced=True,
              # F28（2026-11-24 真机）：原来一句话塞了「云端跳过 / 成交规则 / 平台服务费 /
              # 客户实付 / 服务端快照」五个概念，客户读不完。现在只留「填什么 + 怎么成交 + 抽成」。
              hint=((("当前选中 " + str(plan.get("selected_model")) + " 已存 "
                       + str(plan.get("selected_price")) + "；") if plan.get("selected_price")
                      else (("当前选中：" + str(plan.get("selected_model")) + "（未设价）；")
                            if plan.get("selected_model")
                            else ("还没有模型：填地址与密钥，点「① 测试联通」→「② 保存链接」；"
                                  if not bid_rows
                                  else "先在上面的表格里选一行；")))
                    + "只给旧版单价格用；填了三价就不用填它。USD/百万 token，最小 0.01；低于此价不成交，平台抽 "
                    + format(facts.service_fee_percent(_plan_fee_bps(plan)), "g") + "%（客户实付 ×"
                    + format(1 + _plan_fee_bps(plan) / 10000.0, "g") + "）")),
        Field("输入·未命中", str(selected_vector.get("price_in_cache_miss") or ""),
              key="price_in_cache_miss", editable=True,
              prefill=True,
              placeholder=suggested_for_selected.get("price_in_cache_miss", ""),
              hint="USD/百万 token，最多 6 位小数；0 = 免费输入"),
        Field("输入·缓存命中", str(selected_vector.get("price_in_cache_hit") or ""),
              key="price_in_cache_hit", editable=True,
              prefill=True,
              placeholder=suggested_for_selected.get("price_in_cache_hit", ""),
              hint="必须 ≤ 未命中价；常见为未命中的 5%–25%"),
        Field("输出", str(selected_vector.get("price_out") or ""), key="price_out",
              editable=True,
              prefill=True,
              placeholder=suggested_for_selected.get("price_out", ""),
              hint="USD/百万 token，必须 > 0；通常为输入价的 3–5 倍"),
        Field("云端建议价来源", cloud_text, key="bid_cloud",
              hint="只做参考；保存以本页填写的三价为准（不自动提交灰色建议价）"),
        # R2.1 ③：联通测试的**结果区**（进行中 / 成功 / 失败 + 下一步）。
        # 以前点完只有状态栏一闪，客户回头看页面什么都看不到（真机「点了没反应」）。
        Field("联通性", conn_text, key="connectivity_state", tone=conn_tone,
              hint=conn_next),
        Field("持续共享", auto_text, key="auto_report",
              tone="mint" if auto_on else "muted",
              hint=("daemon 按本机三价自动续报；暂停接单或关掉开关即停"
                    if auto_on else
                    "默认关闭：一次性上报到期不续；要持续接单就打开")),
        Field("设置进度", ("全部步骤" if step == 0 else
                           "第 " + str(step) + " / 5 步 · "
                           + _TOKEN_PLAN_STEP_TITLES[step]),
              key="wizard_step",
              hint=(
                  "点下面的步骤按钮只看这一步；不会改任何数据" if not ui_v2 else
                  ("当前是推荐步骤（完成后会自动进入下一步）；"
                   "点下面的步骤按钮只看这一步，不会改任何数据"
                   if step == recommended_step else
                   "当前推荐：第 " + str(recommended_step) + " / 5 步 · "
                   + _TOKEN_PLAN_STEP_TITLES[recommended_step]
                   + "；点下面的步骤按钮只看这一步，完成后会自动回到推荐步骤"
                   "（不会改任何数据）"))),
    )
    # #4（0.7.8）：云端建议价（只读；state != ok 时 models 可能是残留，一律不展示）
    _cloud_models: dict[str, Mapping[str, Any]] = {}
    _cloud_section = bids.get("cloud") if isinstance(bids.get("cloud"), Mapping) else {}
    cloud_models_ok = str(_cloud_section.get("state") or "") == "ok"
    if cloud_models_ok:
        for _item in _cloud_section.get("models") or []:
            if isinstance(_item, Mapping) and _item.get("model"):
                _cloud_models[str(_item["model"])] = _item
    if bid_rows:
        planned = "已设价 " + str(priced) + " / " + str(len(bid_rows)) + " 个模型"
    else:
        planned = "还没有上游模型：先填链接与密钥 → ① 测试联通 → ② 保存链接"
    # 2026-11-20：底价区不许再「静默为空」。两种真实现象都必须说出来：
    #   ① 账本读不到（异常被吞）→ 直接显示原因；
    #   ② 账本里有价、但一条都没对上模型表（id 不一致）→ 说明是映射问题，不是没设价。
    ledger_rows = bids.get("rows") if isinstance(bids.get("rows"), Mapping) else {}
    bid_unavailable = str(bids.get("unavailable") or "")
    if bid_unavailable:
        notes.append(bid_unavailable + "：底价区已降级；这一栏的「未设价」不代表你没设过价。")
    elif ledger_rows and priced == 0:
        notes.append("本机账本里有 " + str(len(ledger_rows)) + " 条底价，但没对上当前模型表"
                     "（模型 id 不一致）：底价仍保存在本机，不会丢。")
    notes.append("一次性上报只发已设三价的模型：价格会进入撮合，TTL = 2 × 发布周期"
                 "（默认 120s），到期自动撤下，不会自动续期。")
    notes.append("「上报到云端」只报这一次，不打开自动上报；自动续报是另一个开关（默认关）。")
    if report_text:
        notes.append(report_text)
    plan_actions.extend([
        # CR-20261119-CLIENT-TOKENPLAN-NOOP：读清单同时**保存接入**（第 1 步与第 2 步
        # 合成一颗按钮）——旧文案只写「读取模型清单」，客户以为读完就完事，实际上
        # 桌面端根本没落盘，模型表永远空。
        # 2026-11-20：「测试联通」独立成一步 —— 先探活（只读、不写盘），
        # 拿到「N 个模型 / X ms」再决定要不要保存接入。
        Action("token_plan.test_connectivity",
               "① 测试中…（进行中）" if conn_state == "running" else "① 测试联通",
               group="第 2 步 · 连接模型服务",
               enabled=conn_state != "running",
               reason="正在测试这一条：结果出来会自动更新（不用重复点）"
               if conn_state == "running" else ""),
        # 0.7.6：② 保存链接 = 保存连接 + 落模型清单（旧版「保存接入并读取模型」太拗口）；
        # 未测试通过前置灰，reason 写清「先测试联通」。
        Action("token_plan.discover", "② 保存链接",
               group="第 2 步 · 连接模型服务",
               # 向导模式（ui_v2）必须 ① 测通才可保存；回滚到旧单页时保持旧行为（恒可点）。
               enabled=(conn_state == "ok") if ui_v2 else True,
               reason=("" if (not ui_v2 or conn_state == "ok")
                       else "先测试联通（① 通过后才能保存链接）")),
        # relay 接入开关默认关闭；以前只在 CLI 报错可见，GUI 表现为「点了没反应」。
        # 这里给一键开启（flag 自带 owner/expire/rollback，失败会回话）。
        Action("token_plan.enable_relay", "本机代理（高级）",
               group="第 2 步 · 连接模型服务"),
        # #4（0.7.8 / 设计 04）：第 4 步改「模型清单一屏」——每行自己带「设置三价 / 停止共享」
        # （Row.actions，选行时画在详情下）；旧「编辑三价（弹窗）」「保存本页三价」
        # 「填入建议价」三颗页面级按钮整体删掉。这里只留「按照推荐价格（全部）」。
        Action("token_plan.goto_step_4", "下一步：逐模型设置价格",
               group="第 3 步 · 展示全部模型"),
        Action("token_plan.apply_suggested_all", "按照推荐价格（全部）",
               enabled=bool(cloud_models_ok),
               reason=("" if cloud_models_ok else "云端建议价暂缺（不补 0）：请手动逐行填写三价"),
               group="第 4 步 · 逐模型设置价格"),
        # 设计 04 下排：第 2 步页面底部「删除这个模型服务（停止共享）」——危险动作，二次确认
        Action("token_plan.remove_upstream", "删除这个模型服务（停止共享）", danger=True,
               group="删除模型服务（危险操作）"),
        Action("token_plan.preview_report", "预览共享内容", group="第 5 步 · 开始共享"),
        # R8-F6：一次性上报是**真发**（点击 + 确认 → worker 逐条 POST）。
        # 未绑定 / 无底价 / 正在上报时置灰，并在 reason 里写具体原因（不再说「接口未开通」）。
        Action("token_plan.report",
               "上报中…（进行中）" if report_state == "running"
               else "确认开始共享",
               enabled=not report_blocker and report_state != "running",
               group="第 5 步 · 开始共享", reason=report_blocker),
        (Action("token_plan.disable_auto_report", "暂停持续共享",
                group="第 5 步 · 开始共享")
         if auto_on else
         Action("token_plan.enable_auto_report", "开启持续共享（自动续期）",
                group="第 5 步 · 开始共享")),
        Action("token_plan.step_all", "显示全部", group="步骤导航 · 后半"),
    ])
    # 2026-11-19（全功能 UX 复查）：七颗按钮同一视觉权重，客户不知道「下一步是哪颗」。
    # 主操作随阶段走：没上游 → 添加上游；有上游没清单 → 读取清单；有清单 → 上报（不可用时退预览）。
    _has_upstream = bool(str(plan.get("base_url") or "").strip()) and \
        bool(str(plan.get("secret_seen") or "").strip()) and \
        str(plan.get("secret_seen") or "").strip() != "未保存"
    _has_models = bool(bid_rows)
    if retired:
        _primary_key = "token_plan.goto_access_reset"
    elif not _has_upstream:
        _primary_key = "token_plan.add_upstream"
    elif not _has_models:
        _primary_key = "token_plan.discover"
    elif not report_blocker:
        _primary_key = "token_plan.report"
    else:
        _primary_key = "token_plan.preview_report"
    _step_primary = {1: "token_plan.bind_node", 2: "token_plan.test_connectivity",
                     3: "token_plan.goto_step_4", 4: "token_plan.apply_suggested_all",
                     5: "token_plan.report"}
    if step and not retired:
        _primary_key = _step_primary[step]
    _secondary_key = ""
    if not ui_v2:
        # 旧行为（0.6.x）：只标主操作，动作栏原样保留。
        plan_actions = [replace(_a, primary=(_a.key == _primary_key))
                        for _a in plan_actions]
    else:
        # 导航按钮优化（owner 2026-12-11）：每屏只留 1 主 1 次；其余动作收进「更多操作」，
        # 步骤导航按钮不参与收敛、始终可见。底部不再出现一排同权重的按钮。
        _secondary_by_primary = {
            "token_plan.add_upstream": "token_plan.test_connectivity",
            "token_plan.bind_node": "token_plan.refresh",
            "token_plan.discover": "token_plan.test_connectivity",
            "token_plan.test_connectivity": "token_plan.discover",
            "token_plan.open_price_drawer": "token_plan.save_price",
            "token_plan.save_price": "token_plan.open_price_drawer",
            "token_plan.preview_report": "token_plan.report",
            "token_plan.report": "token_plan.preview_report",
            "token_plan.goto_access_reset": "token_plan.refresh",
            "token_plan.refresh": "token_plan.preview_report",
        }
        _secondary_by_step = {
            1: "token_plan.refresh",
            2: "token_plan.discover",
            3: "token_plan.refresh",
            4: "token_plan.preview_report",
            5: "token_plan.preview_report",
        }
        _is_nav = lambda _a: str(getattr(_a, "group", "") or "").startswith("步骤导航")
        _by_key = {_a.key: _a for _a in plan_actions}
        _secondary_key = (_secondary_by_step.get(step, "") if step
                          else _secondary_by_primary.get(_primary_key, ""))
        _secondary = _by_key.get(_secondary_key)
        # 0.7.6：步骤显式指定的次操作要留在「当前步骤」位——第 2 步「② 保存链接」
        # 在未测通时置灰（reason=「先测试联通」），不能因为置灰就被换成别的按钮。
        _explicit_step_secondary = (
            bool(step) and _secondary is not None
            and _secondary.key != _primary_key and not _is_nav(_secondary))
        if not _explicit_step_secondary and (
                _secondary is None or _secondary.key == _primary_key
                or not _secondary.enabled or _is_nav(_secondary)):
            _secondary = next((_a for _a in plan_actions
                               if _a.key != _primary_key
                               and not _is_nav(_a) and _a.enabled), None)
        _secondary_key = _secondary.key if _secondary is not None else ""
        _core = []
        for _a in plan_actions:
            if _is_nav(_a):
                continue
            if _a.key == _primary_key:
                _core.append(replace(_a, primary=True, group="当前步骤"))
            elif _secondary_key and _a.key == _secondary_key:
                _core.append(replace(_a, primary=False, group="当前步骤"))
        _core.sort(key=lambda _a: 0 if _a.key == _primary_key else 1)
        _more = [replace(_a, primary=False, group="更多操作")
                 for _a in plan_actions
                 if not _is_nav(_a)
                 and _a.key not in {_primary_key, _secondary_key}]
        _nav = [_a for _a in plan_actions if _is_nav(_a)]
        plan_actions = _core + _more + _nav
    # 五步向导（2026-12-11 设计定稿）：step=0 保留完整页面；1..5 只显示这一步。
    # #4（0.7.8）：每屏标题「第 N 步 · 标题」取代「操作指引」+ wizard_step 字段；
    # 第 4 步不再放价格输入框（改模型清单 + 行内「设置三价」弹窗，设计 04）。
    step_fields = {
        1: set(),
        2: {"protocol", "base_url", "upstream_secret", "connectivity_state"},
        3: {"connectivity_state"},
        4: {"bid_cloud"},
        5: {"auto_report"},
    }
    step_actions = {
        1: {"token_plan.bind_node", "token_plan.refresh",
            "token_plan.goto_access_reset"},
        2: {"token_plan.test_connectivity", "token_plan.test_connectivity_inline",
            "token_plan.discover", "token_plan.enable_relay", "token_plan.refresh",
            "token_plan.remove_upstream"},
        3: {"token_plan.goto_step_4", "token_plan.test_connectivity",
            "token_plan.enable_relay", "token_plan.refresh", "token_plan.step_all"},
        4: {"token_plan.apply_suggested_all", "token_plan.preview_report",
            "token_plan.enable_relay", "token_plan.refresh", "token_plan.step_all"},
        5: {"token_plan.report", "token_plan.preview_report",
            "token_plan.enable_auto_report", "token_plan.disable_auto_report",
            "token_plan.step_all"},
    }
    nav_actions = {"token_plan.step_1", "token_plan.step_2", "token_plan.step_3",
                   "token_plan.step_4", "token_plan.step_5", "token_plan.step_all"}
    visible_fields = tuple(field for field in fields
                           if not step or field.key in step_fields[step])
    # 动作条按步骤顺序分组：同名分组必须连续，否则 1360px 下会出现三个「第 2 步」标题。
    _group_order = ("第 1 步 · 绑定电脑", "第 2 步 · 连接模型服务",
                    "第 3 步 · 展示全部模型", "第 4 步 · 逐模型设置价格",
                    "第 5 步 · 开始共享", "需要处理", "步骤导航", "步骤导航 · 后半")
    plan_actions.sort(key=lambda _a: (_group_order.index(_a.group)
                                      if _a.group in _group_order else len(_group_order)))
    visible_actions = tuple(action for action in plan_actions
                            if not step or action.key in step_actions[step]
                            or action.key in nav_actions
                            or action.key in {_primary_key, _secondary_key})
    if step:
        if step == 4:
            # #4（0.7.8 / 设计 04）：第 4 步 = 模型清单一屏；每行「设置三价」（+ 已设价行
            # 再给「停止共享」）；未设价单元格给灰字建议价（云端建议价，不补 0）。
            _step4_rows: list[Row] = []
            for _row in bid_rows:
                _cells = _row.cells
                _model = str(_cells[0])
                _priced = str(_cells[7]) != "未设价"
                _source = str(_cells[9])
                _state = ("✓ 已共享" if _source == BID_SOURCE_TEXT["cloud"]
                          else "✓ 已设价" if _priced else "未设价")
                _guess = _suggested_price_values(_cloud_models.get(_model)) or {}

                def _price_cell(index: int, key: str) -> str:
                    text = str(_cells[index]).replace(" 元/百万", "")
                    if text != "未设价":
                        return text
                    value = str(_guess.get(key) or "")
                    return ("建议 " + value) if value else "—"

                _row_actions: list[Action] = [Action("token_plan.open_price_drawer", "设置三价")]
                if _priced:
                    _row_actions.append(Action("token_plan.stop_share", "停止共享"))
                _step4_rows.append(Row(
                    (_model, _state, _price_cell(4, "price_in_cache_miss"),
                     _price_cell(5, "price_in_cache_hit"), _price_cell(6, "price_out")),
                    key=_model, tone="default" if _priced else "muted",
                    actions=tuple(_row_actions)))
            table = Table(("模型", "状态", "未命中", "命中", "输出"), tuple(_step4_rows),
                          note=planned + "｜灰字 = 云端建议价（不是已设价）；选中一行后点详情下的「设置三价」",
                          empty="还没有模型行：先完成第 2 步「② 保存链接」",
                          title="模型清单（逐模型设置价格）")
        else:
            table = Table(("模型", "上游", "目录", "探针", "未命中", "命中", "输出",
                           "本机底价", "云端建议价", "生效来源"),
                          tuple(bid_rows) if step in (3, 5) else (),
                          narrow_hide=("目录",),
                          note=planned + ("｜" + discover_note if discover_note else ""),
                          empty=("这一步先不展开模型表；点「④ 逐模型设置价格」或「显示全部」查看"
                                 if step in (1, 2) else
                                 "还没有模型行：先完成第 2 步"),
                          title="上游报价")
        second_tables = (Table(("上游", "接入", "验证状态", "模型", "最大 QPS", "最近验证"),
                               tuple(rows) if step == 1 else (),
                               narrow_hide=("最近验证",),
                               note="首次验证通过的模型即持续可供（分级随复检调整）",
                               empty="这一屏只看接入；切到「显示全部」看上游明细",
                               title="上游接入"),)
    else:
        table = Table(("模型", "上游", "目录", "探针", "未命中", "命中", "输出",
                       "本机底价", "云端建议价", "生效来源"),
                      tuple(bid_rows),
                      narrow_hide=("目录",),
                      note=planned + ("｜" + discover_note if discover_note else ""),
                      empty=("还没有模型行：填「请求地址」与「密钥」，再点「② 保存链接」。"
                             if snapshot.ok("token_plan") else UNAVAILABLE), title="上游报价")
        second_tables = (Table(("上游", "接入", "验证状态", "模型", "最大 QPS", "最近验证"),
                               tuple(rows),
                               narrow_hide=("最近验证",),
                               note="首次验证通过的模型即持续可供（分级随复检调整）",
                               empty=(TOKEN_PLAN_EMPTY if snapshot.ok("token_plan") else UNAVAILABLE),
                               title="上游接入"),)
    # 动作条已按步骤顺序排好（见 visible_fields 之前），这里直接返回。
    step_tabs: tuple[StepTab, ...] = ()
    heading = ""
    if ui_v2 and step:
        step_tabs = tuple(StepTab(label=item.label, action=item.key,
                                  active=(index == step))
                          for index, item in enumerate(_TOKEN_PLAN_STEP_TABS, start=1))
        if contrib:
            step_tabs = step_tabs + (StepTab(label="⑥ 贡献显示",
                                             action="token_plan.contrib.show",
                                             active=(step == 6)),)
        heading = "第 " + str(step) + " 步 · " + _TOKEN_PLAN_STEP_TITLES.get(step, "")
        # 0.7.8 / #4：原 wizard_step 字段的「推荐步骤」说明搬到页脚（字段已随「操作指引」一起删）
        notes.append(
            ("当前是推荐步骤（完成后会自动进入下一步）" if step == recommended_step else
             "当前推荐：第 " + str(recommended_step) + " / 5 步 · "
             + _TOKEN_PLAN_STEP_TITLES[recommended_step]
             + "；完成后会自动回到推荐步骤")
            + "；点顶部步骤条只看这一屏，不会改任何数据。")
    return View(
        key="token_plan", title="提供 Token Plan",
        steps=step_tabs, heading=heading,
        subtitle=(("下一步：填「请求地址」和「密钥」→ 点「① 测试联通」（只探活，不保存）")
                  if not (str(plan.get("base_url") or "").strip()
                          and str(plan.get("secret_seen") or "").strip() not in ("", "未保存"))
                  else (("下一步：点「② 保存链接」把模型落到本机")
                        if not rows else
                        ("下一步：第 4 步逐模型填三价——在模型清单每行点「设置三价」"
                         "（弹窗里填未命中/命中/输出）；也可以点「按照推荐价格（全部）」"))),
        cards=(
            Card("共享状态", state_text, bound_text + " · 节点 " + mask_node_id(node_id),
                 "amber" if bound is False else state_tone),
            Card("我的 Token Plan（上游）",
                 _count(snapshot, "token_plan", str(len(rows)) + " 条上游"),
                 (("已验证 " + str(verified_upstreams) + " 条 · 详见下表") if rows
                  else "点下面「添加上游」填请求地址") if snapshot.ok("token_plan") else "",
                 "mint" if rows else "amber"),
            Card("共享预算", budget, budget_meta + "（本机限额设置）", "default"),
            Card("今日已共享", shared_value, shared_meta, "mint" if used else "muted"),
        ),
        table=table,
        tables=second_tables,
        fields=visible_fields,
        actions=visible_actions,
        unavailable=_missing(snapshot, ("token_plan",)),
        notes=tuple(notes),
    )


# ── #5（0.7.8 / 设计 05）：贡献显示页（第 6 屏）─────────────────────────────────
#: 7 态的状态字与颜色（判定在 :func:`_token_plan_contrib_view`；顺序即判定优先级）。
CONTRIB_STATE_TEXT: dict[str, tuple[str, str]] = {
    "starting": ("上报中", "amber"),
    "sharing": ("正在共享", "mint"),
    "paused": ("已暂停", "amber"),
    "stopped": ("已停止", "muted"),
    "expired": ("已到期", "amber"),
    "gated": ("门控中", "amber"),
    "offline": ("离线", "red"),
}


def _contrib_clock(epoch: Any) -> str:
    """epoch 秒 → 本地 ``HH:MM:SS``；解析不了给 ``—``（不猜）。"""
    try:
        return datetime.fromtimestamp(float(epoch)).strftime("%H:%M:%S")
    except (TypeError, ValueError, OSError):
        return "—"


def _contrib_duration(seconds: Any) -> str:
    """秒 → ``HH:MM:SS``（「已持续 00:03:12 / TTL 01:48」）；缺失给 ``—``。"""
    try:
        total = max(0, int(float(seconds)))
    except (TypeError, ValueError):
        return "—"
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return str(hours).zfill(2) + ":" + str(minutes).zfill(2) + ":" + str(secs).zfill(2)


def _token_plan_contrib_view(snapshot: Snapshot, plan: Mapping[str, Any],
                             contrib: Mapping[str, Any]) -> View:
    """#5（0.7.8 / 设计 05）：第 6 屏「贡献显示」——7 态状态机 + 4 卡 + 实时调用清单。

    数据全在本机：``status`` / ``token_plan`` / ``receipts`` / ``earnings``。不改账本、
    不加契约字段；「今日 Tokens / 条数」由本机 receipts 的当日行汇总（不改 receipts 形状）。
    """
    now = datetime.now().timestamp()
    status = _section(snapshot, "status")
    receipts = _section(snapshot, "receipts")
    earnings = _section(snapshot, "earnings")
    receipt_rows = [row for row in (receipts.get("rows") or []) if isinstance(row, Mapping)]

    def _epoch(key: str) -> float:
        try:
            return float(contrib.get(key) or 0.0)
        except (TypeError, ValueError):
            return 0.0

    started_at = _epoch("started_at")
    published_at = _epoch("published_at") or started_at
    expires_at = _epoch("expires_at")
    try:
        ttl_s = int(contrib.get("ttl_s") or 0)
    except (TypeError, ValueError):
        ttl_s = 0
    remaining = max(0.0, expires_at - now) if expires_at else 0.0
    elapsed = max(0.0, now - started_at) if started_at else 0.0

    report = plan.get("report") if isinstance(plan.get("report"), Mapping) else {}
    report_state = str(report.get("state") or "idle")
    status_state = str(status.get("state") or "")
    status_ok = bool(snapshot.ok("status"))
    accepting = status.get("accepting")
    auto_report = plan.get("auto_report") if isinstance(plan.get("auto_report"), Mapping) else {}
    auto_on = bool(auto_report.get("enabled"))
    auto_text = str(auto_report.get("text") or ("已开启" if auto_on else "未开启"))

    bids = plan.get("bids") if isinstance(plan.get("bids"), Mapping) else {}
    bid_rows = _bid_rows(plan, bids)
    total_models = len(bid_rows)
    priced = sum(1 for row in bid_rows
                 if row.cells[4] != "未设价" or row.cells[7] != "未设价")
    announceable = sum(1 for row in bid_rows if row.cells[3].startswith(MARK_DONE))
    reported_models = len([name for name in (contrib.get("models") or [])
                           if str(name or "").strip()])
    model_count = reported_models or priced
    total_for_cards = total_models or model_count

    # ── 7 态判定：starting → stopped → expired → paused → offline → gated → sharing
    if report_state == "running":
        state = "starting"
    elif bool(contrib.get("stopped")):
        state = "stopped"
    elif expires_at and now >= expires_at:
        state = "expired"
    elif bool(contrib.get("paused")) or status_state == "paused":
        # 0.7.8 复核（P2）：status 说 paused 一律归「已暂停」（自动暂停也不许落 offline）。
        state = "paused"
    elif (not status_ok) or status_state != "online":
        state = "offline"
    elif announceable == 0:
        # 0.7.8 复核（P2）：可公告模型为 0（含 total_models == 0 的「还没有模型」）→ 门控中，
        # 不许写「正在共享」。
        state = "gated"
    else:
        state = "sharing"
    state_label, state_tone = CONTRIB_STATE_TEXT[state]
    uplink = {"starting": "上报中…", "sharing": "已上线", "paused": "已暂停接单",
              "stopped": "已停止", "expired": "已到期", "gated": "门控中",
              "offline": "daemon 离线"}[state]
    strip_bits = [uplink, str(model_count) + " 个模型"]
    if state in ("sharing", "paused"):
        strip_bits.append("报价 TTL " + _contrib_duration(remaining))
        strip_bits.append("已持续 " + _contrib_duration(elapsed))
    strip_meta = " · ".join(strip_bits)
    if state == "starting":
        line = (str(report.get("text") or "") or
                ("正在上报 " + str(model_count) + " 个模型到云端…（通常几秒内完成）"))
    elif state == "sharing":
        line = "正在共享：报价已上线，网关会把符合条件的请求路由到这台电脑。"
    elif state == "paused":
        pause_reason = str(status.get("reason_label") or status.get("reason") or "")
        if pause_reason in ("", "user_paused"):
            line = "已暂停接单：在途任务照常完成，服务没有停止；点「继续共享」立刻恢复接单。"
        else:
            line = ("已暂停接单（" + pause_reason + "）：在途任务照常完成，服务没有停止；"
                    "先处理暂停原因，再点「继续共享」。")
    elif state == "stopped":
        line = "已停止共享：不再续期、不再接新任务；已上报的报价到期后自动撤下。"
    elif state == "expired":
        line = "报价已到期（TTL 走完）：云端已自动撤下，不再接新任务。"
    elif state == "gated":
        line = ("门控：可公告模型为 0（" +
                ("还没有模型：先完成第 2 步「② 保存链接」和第 4 步逐模型设价"
                 if total_models == 0 else "探针未通过 / 还没公告模型") +
                "）——网关不会把请求路由过来。")
    else:
        line = ("daemon 没在运行（或状态读不到）：这台电脑现在收不到任务。"
                + ("" if status_ok else "（状态暂不可用）"))

    # ── 动作：顶部条 = 当前态的「下一步」+ 暂停/停止/续期/收据；更多操作 = 持续共享开关
    actions: list[Action] = []
    if state in ("paused",):
        actions.append(Action("token_plan.contrib.resume", "继续共享", primary=True,
                              group="贡献显示"))
    elif state in ("sharing", "starting"):
        actions.append(Action("token_plan.contrib.pause", "暂停共享",
                              primary=(state == "sharing"), group="贡献显示",
                              enabled=(state == "sharing"),
                              reason="正在上报，等结果出来再暂停" if state == "starting" else ""))
    elif state in ("stopped", "expired"):
        actions.append(Action("token_plan.contrib.restart", "重新开始共享", primary=True,
                              group="贡献显示"))
    elif state == "gated":
        actions.append(Action("token_plan.contrib.goto_probe", "去看探针", primary=True,
                              group="贡献显示", nav="models"))
    else:                                            # offline
        actions.append(Action("token_plan.contrib.retry", "重试", primary=True,
                              group="贡献显示"))
    actions.append(Action(
        "token_plan.contrib.stop", "停止共享", danger=True, group="贡献显示",
        enabled=state not in ("stopped", "expired", "starting"),
        reason={"starting": "正在上报，等结果出来再停止",
                "stopped": "已经停止共享了",
                "expired": "报价已到期，无需再停"}.get(state, "")))
    actions.append(Action(
        "token_plan.contrib.extend", "立即续期", group="贡献显示",
        enabled=state == "sharing",
        reason={"starting": "正在上报，结果出来会自动更新到期时刻",
                "paused": "先「继续共享」再续期",
                "stopped": "已停止共享：点「重新开始共享」",
                "expired": "已到期：点「重新开始共享」",
                "gated": "门控中：先解决可公告模型（去看探针）",
                "offline": "daemon 离线：先重试直到上线"}.get(state, "")))
    actions.append(Action("token_plan.contrib.receipts", "查看收益收据", group="贡献显示",
                          nav="receipts"))
    actions.append(Action("token_plan.contrib.auto",
                          ("关闭持续共享" if auto_on else "开启持续共享"),
                          group="更多操作"))

    # ── 实时调用清单：本机 receipts 最近 20 条（新的在上面）
    stamped: list[tuple[float, Mapping[str, Any]]] = []
    for row in receipt_rows:
        moment = _parse_ts(row.get("created_at") or row.get("issued_at") or row.get("ts"))
        stamped.append((moment.timestamp() if moment is not None else 0.0, row))
    stamped.sort(key=lambda item: item[0], reverse=True)
    table_rows: list[Row] = []
    for epoch, row in stamped[:20]:
        state_raw = str(row.get("state") or row.get("status") or "")
        mark = (MARK_DONE if state_raw in ("accepted", "verified", "ok", "done", "settled")
                else MARK_WAIT if state_raw in ("pending", "buffered", "recorded")
                else MARK_FAIL if state_raw in ("rejected", "expired", "failed", "error")
                else MARK_UNKNOWN)
        label = str(row.get("state_text") or STATE_TEXT.get(state_raw, "") or state_raw
                    or "待回执")
        amount = str(row.get("amount") or row.get("amount_usd") or "—")
        table_rows.append(Row(
            (_contrib_clock(epoch) if epoch else "—",
             str(row.get("model") or "—"),
             _num(row.get("tokens") or row.get("tokens_total")),
             mark + " " + label,
             amount),
            key=str(row.get("receipt_id") or row.get("id") or ""),
            tone=tone_for_state(state_raw)))
    table = Table(("时间", "模型", "Tokens", "状态", "金额"), tuple(table_rows),
                  title="实时调用清单",
                  note="每 3 秒本地刷新（今日收据缓存 60 秒）；新调用会出现在最上面。",
                  empty=("还没调用：报价已发出，正在等网关把第一条请求路由到这台电脑；"
                         "有调用后会自动出现在这里（不用刷新）。"))

    # ── 4 张卡（今日 tokens / 条数从本机 receipts 当日行汇总；读不到说读不到，不补 0）
    day_start = datetime.now().replace(hour=0, minute=0, second=0,
                                       microsecond=0).timestamp()

    def _tokens(row: Mapping[str, Any]) -> int:
        try:
            return int(float(row.get("tokens") or row.get("tokens_total") or 0))
        except (TypeError, ValueError):
            return 0

    today_rows = [row for epoch, row in stamped if epoch and epoch >= day_start]
    today_tokens = sum(_tokens(row) for row in today_rows)
    hour_tokens = sum(_tokens(row) for epoch, row in stamped if epoch >= now - 3600)
    receipts_ok = bool(snapshot.ok("receipts"))
    today_amount = str(earnings.get("today") or "").strip()
    currency = str(earnings.get("currency") or "USDT")
    fee_pct = format(facts.service_fee_percent(_plan_fee_bps(plan)), "g")
    # 0.7.8 复核（P2）：``settled`` 是金额字符串 —— "0" / "0.00" 也是非空，不能算「已结算」；
    # 按 Decimal > 0 判；读不出来（脏值）按未结算（不谎报已结算）。
    try:
        settled_flag = Decimal(str(earnings.get("settled") or "0").strip() or "0") > 0
    except (InvalidOperation, ValueError, TypeError):
        settled_flag = False
    latest_epoch, latest_row = stamped[0] if stamped else (0.0, {})
    if latest_epoch:
        last_call = _ago(max(0, int(now - latest_epoch)))
        last_meta = (str(latest_row.get("model") or "—") + " · "
                     + _num(latest_row.get("tokens") or latest_row.get("tokens_total"))
                     + " tok")
    else:
        last_call, last_meta = "—", "还没有调用"
    cards = (
        Card("共享状态", state_label, strip_meta, state_tone),
        Card("今日 Tokens",
             (_num(today_tokens) if receipts_ok else UNAVAILABLE),
             (("近 1 小时 +" + _num(hour_tokens)) if receipts_ok
              else "本机收据读不到：稍后刷新"),
             "mint" if today_tokens else "muted"),
        Card("今日收益", (today_amount + " " + currency) if today_amount else UNAVAILABLE,
             "费率 " + fee_pct + "% · " + ("已结算" if settled_flag else "以结算页为准"),
             "mint" if today_amount else "muted"),
        Card("共享模型", str(priced) + " / " + str(total_for_cards),
             ("全部已设价" if total_for_cards and priced == total_for_cards
              else (str(max(0, total_for_cards - priced)) + " 个未设价")
              if total_for_cards else "还没有模型"),
             "mint" if total_for_cards and priced == total_for_cards else "amber"),
        Card("最近调用", last_call, last_meta, "mint" if latest_epoch else "muted"),
    )

    node = plan.get("node") if isinstance(plan.get("node"), Mapping) else {}
    node_id = str(node.get("node_id") or "")
    preset = str(plan.get("preset") or "")
    accepting_text = ({True: "接单中", False: "未接单"}.get(accepting, "接单未确认")
                      if isinstance(accepting, bool) else "接单未确认")
    notes = (
        line,
        "共享概况：报价提交 " + _contrib_clock(published_at) + " · 到期 "
        + _contrib_clock(expires_at) + "（TTL 剩 " + _contrib_duration(remaining) + "）",
        "持续共享（自动续期）：" + ("开" if auto_on else "关") + " · 关闭后到期自动撤下（"
        + auto_text + "）",
        "本机状态：" + (status_state or "未知") + " · " + accepting_text
        + " · 档位 " + (preset or "—")
        + (" · 节点 " + mask_node_id(node_id) if node_id else ""),
        "「暂停只停接新任务，不停服务」·「停止共享 = 不续期 + 暂停接单，已上报的报价到期自动撤下（要确认）」",
        "数据都在本机（status / token_plan / receipts / earnings）；3 秒本地刷新，不打服务器。",
        # rev-node 复核 P2：「已暂停 / 已停止」的本地标记只在本次会话内；重启客户端后按本机
        # daemon 的实际状态（status）重判 —— 不谎称「永久记住」。
        "「已暂停 / 已停止」的本地标记只在本次会话内有效；重启客户端后按本机服务的实际状态重判。",
    )
    step_tabs = tuple(StepTab(label=item.label, action=item.key, active=False)
                      for item in _TOKEN_PLAN_STEP_TABS) + (
        StepTab(label="⑥ 贡献显示", action="token_plan.contrib.show", active=True),)
    return View(
        key="token_plan", title="贡献显示",
        subtitle="共享状态、实时调用清单与共享概况（全在本机，不改账本）。",
        steps=step_tabs, heading="第 6 步 · 贡献显示",
        cards=cards, table=table, actions=tuple(actions), notes=tuple(notes),
        unavailable=_missing(snapshot, ("token_plan",)),
    )


def _payout_state(access: Mapping[str, Any]) -> dict[str, Any]:
    """USDT 收款地址的云端状态（**唯一**计算处：「账户与安全」页用）。

    ok=True + 空 dict = 云端确实没登记过（尚未提交）；ok=False = 这一轮没读到。
    两种都不能显示成「已生效」——收款地址写错就是钱打到别人账上。
    """
    payout = _mapping(access.get("payout"))
    ok = payout.get("ok") is True
    row = dict(_mapping(payout.get("data"))) if ok else None
    disabled = payout.get("disabled") is True
    state = "服务未开放" if disabled else payout_mod.short_state(row)
    reason = str(payout.get("reason") or "").strip()
    if disabled:
        hint, meta = "服务未开放（等平台开启后再提交）", reason or "等平台开启"
    elif ok:
        hint = state
        meta = mask_address(str(row.get("address") or "")) or "—"
        # 2026-11-18 owner 纠正：`cooldown_until` 是「可出款时间」（新地址 72h 冷却），
        # **不是**「可再改时间」；改地址看 `changed_at + 24h`。两个时间点分开写。
        if payout_mod.cooldown_active(row):
            meta += "．" + payout_mod.cooldown_notice(row)
        change = payout_mod.change_notice(row)
        if change:
            meta += "．" + change
    else:
        hint = payout_mod.UNREADABLE
        meta = reason or "完成节点绑定后重试"
    tone = {"已生效": "mint", "待审核": "amber", "冷却中": "amber",
            "已拒绝": "red", "已撤销": "red"}.get(state, "muted")
    return {"ok": ok, "row": row, "disabled": disabled, "state": state, "hint": hint,
            "meta": meta, "tone": tone,
            "can_submit": payout.get("can_submit") is True,
            "local": str(_mapping(access.get("config")).get("usdt_address") or "—")}


def _access(snapshot: Snapshot) -> View:
    access = _section(snapshot, "access")
    config = access.get("config") if isinstance(access.get("config"), Mapping) else {}
    binding = access.get("binding") if isinstance(access.get("binding"), Mapping) else {}
    bound = _binding_bound(binding)
    valid = access.get("valid")
    # 节点标识：数据层已按 access.json → 本机凭据 → 状态库 三级回退（datasource._resolve_node_id）。
    # 只有用户手填的（source == "config"）才可编辑；服务端下发的一律只读——否则「保存并回读」
    # 会把展示文案当值写回 access.json（动作执行前会把所有可编辑字段收成草稿）。
    node_id = str(access.get("node_id") or "")
    node_source = str(access.get("node_id_source") or "")
    if not node_id:
        # 老调用方（demo 数据 / FakeDataSource / 旧快照）没有新字段：退回 config 里的手填值，
        # 保证行为与 0.3.2 一致；真数据源总会带 node_id（含三级回退结果）。
        from_config = str(config.get("node_id") or "")
        if from_config and from_config != "—":
            node_id, node_source = from_config, "config"
    diag = [row for row in (access.get("node_id_diag") or []) if isinstance(row, Mapping)]
    daemon = access.get("daemon") if isinstance(access.get("daemon"), Mapping) else {}
    # 「清退」是**不可逆**状态：判据用 code（reason 是本地化标签，不能拿来做条件）
    retired = str(daemon.get("reason_code") or "") == "retired"
    # R2.1 ②（owner D1）：日常只显示短标签；完整 ID 折叠进「高级（排障用）」并保留复制。
    # 可编辑的 ``node_id`` 框仍在折叠区里且 **prefill=False**：预填完整 ID 等于把长串摆回
    # 界面，而「粘新的才覆盖」这条 KEEP 语义已经够用（空 = 不改）。
    node_display = node_label(node_id, access.get("display_name"))
    if node_id:
        node_hint = ("日常只看后 8 位；客服核对用「复制节点 ID」（完整值在「高级」里）"
                     if node_source != "config" else
                     "本机手填的 ID：要改就在「高级（排障用）」里粘完整值")
        node_field = Field("节点标识", node_display, key="node_label", hint=node_hint)
    else:
        # 旧文案「先启动一次」把三种完全不同的故障说成一句话，客户照做也没用。
        # 现在按**已知原因**说下一步；原因不明时给可执行的排查入口。
        daemon_reason = str(daemon.get("reason") or "").strip()
        if not daemon.get("running") and daemon_reason:
            node_value = "尚未生成（节点进程没起来）"
            node_hint = daemon_reason
        elif not daemon.get("running"):
            node_value = "尚未生成（节点进程没起来）"
            node_hint = "先看「节点进程」这一行的原因；启动失败时日志在 logs/djb.log"
        else:
            node_value = "尚未生成（节点进程在跑，注册没成功）"
            node_hint = "看下面「注册状态」的原因；修好后点右上角「刷新」即可，不用重装"
        node_field = Field("节点标识", node_value, key="node_id", hint=node_hint)
    # 「节点绑定」卡的副标题也带节点 ID（云端口径优先；``display()`` 的占位「—」不算值）
    card_node = str(binding.get("node_id") or "").strip()
    for candidate in (config.get("node_id"), node_id):
        text = str(candidate or "").strip()
        if not card_node and text and text != "—":
            card_node = text
    # E（RC14 IA 拆分）：收款地址的**状态卡不再放本页**（唯一位在「账户与安全」，
    # 计算收敛到 :func:`_payout_state`，避免两页各算一遍、说法不一致）。：本页退为「本机设置」——只放**本机**配置（价格模式 / 节点凭证 /
    # 配置文件 / 只读诊断）。绑定与收款地址搬去「账户与安全」：同一件事只允许一个入口，
    # 否则客户在两边填、两边都以为生效（报告 §E 的原始投诉）。
    return View(
        key="access", title="本机设置",
        subtitle="价格模式 · 节点凭证 · 配置文件（绑定与收款在「账户与安全」）",
        cards=(Card("配置有效性",
                    "尚未保存" if access.get("saved") is False
                    else _flag(valid, "通过校验", "有字段需修正"), "",
                    "amber" if access.get("saved") is False or not valid else "mint"),
               Card("节点绑定", _flag(bound if bound is not None else None, "已绑定", "未绑定"),
                    mask_node_id(card_node) if card_node else "—", "default"),
               # 第三张卡给「本页能做什么」：客户在本页找不到绑定时，得知道去哪
               Card("绑定与收款", "在「账户与安全」",
                    "本页只存本机配置（0600）", "muted")),
        fields=(
            node_field,
            # 只读排障字段：节点进程 / 注册状态（有则显示事实，无则写原因 + 下一步）
            Field("节点进程",
                  ("运行中" if daemon.get("running") else "未运行")
                  + ("（" + str(daemon.get("state")) + "）" if daemon.get("state") else ""),
                  key="daemon_state", hint=str(daemon.get("reason") or "—")),
            Field("注册状态",
                  ("已注册" if node_id else "未注册"),
                  key="register_state",
                  hint=(("节点 ID 来源：" + str(access.get("node_id_source") or "—"))
                        if node_id else _diag_hint(diag))),
            Field("价格模式", str(config.get("price_mode") or "—"), key="price_mode",
                  editable=True,
                  hint="auto / manual；当前：" + str(config.get("price_mode_label") or "—")),
            # 完整节点 ID：客服核对 / 重绑时才需要（日常界面只有后 8 位）。
            # 没有 ID 时整条不渲染（否则与上面那条只读字段撞同一个 key）。
            *((Field("完整节点 ID", node_id, key="node_id",
                     editable=node_source == "config", advanced=True, prefill=False,
                     hint=("粘贴完整 ID 才会覆盖；日常不需要改"
                           if node_source == "config" else
                           "服务端下发的完整值（只读）；客服核对时点「复制节点 ID」")),)
              if node_id else ()),
            # 节点凭证 = 节点密钥（排障要用，绝不能占首屏）→ 折叠进「高级（排障用）」
            Field("节点凭证", str(config.get("node_secret") or "—"), key="node_secret",
                  editable=True, secret=True, advanced=True,
                  hint="掩码显示；粘贴新值才会覆盖"),
        ),
        # RC15-039 #4：自动刷新是**本机界面**设置（不是服务端配置），所以单独一条开关，
        # 不进表单、不参与「保存并回读」（那会把界面偏好写进接入配置）。
        switches=(Toggle("auto_refresh", "自动刷新",
                         value=bool(access.get("auto_refresh", True)),
                         action="access.toggle_auto_refresh",
                         hint="页面可见时每 10 秒；最小化或空闲 60 秒；只读本机数据"),),
        # F27（2026-11-24 真机）：五个按钮挤一条栏，最右一个被卡片右边界裁掉
        # （真机只看到「绑定与…」）。按用途分两组，每组一行，避免溢出。
        actions=(Action("access.save", "保存并回读", primary=True, group="接入配置"),
                 copy_action("access.copy_node_id", "节点 ID", enabled=bool(node_id), group="接入配置",
                             reason=("还没有节点 ID，无法复制（原因见「注册状态」一行："
                                     + _diag_hint(diag) + "）") if not node_id else ""),
                 Action("access.reset_node", "重新注册这台机器（清退恢复）", danger=True,
                        group="维护", enabled=retired,
                        # 2026-11-19 验收 P3：旧文案把「只有被清退才需要」与「当前原因：
                        # daemon 未运行」糊成一句，daemon 没跑时读起来自相矛盾。
                        # 拆成两条独立原因：节点没跑就只说"怎么把节点弄起来"。
                        # 审计 P1-4（2026-12-13）：旧文案写「点「启动节点」」，可界面里
                        # **没有**这颗按钮（全仓 grep 只有文案，无 Action/Button）——
                        # 换成两条真能走的路：重开客户端会自动拉起节点；装 CLI 的可
                        # 在终端 djb start。
                        reason="" if retired
                        else ("节点进程未运行：退出并重新打开客户端会自动启动节点；"
                              "或在终端 djb start（「重新注册」只在节点被云端清退后才需要）"
                              if not daemon.get("running")
                              else "只有节点被云端清退后才需要（当前原因："
                                   + str(daemon.get("reason") or "—") + "）")),
                 Action("access.reload", "请求 daemon 重载", group="维护"),
                 # 搬走的两个入口在这里只留**指路**（不是按钮）：本页不能做，就别假装能做
                 Action("access.goto_account", "绑定与收款在「账户与安全」",
                        group="维护")),
        unavailable=_missing(snapshot, ("access",)),
        notes=(str(access.get("note") or ""),
               *(() if node_id else tuple(
                   "节点 ID 三级回退：" + row.get("level", "?") + " → "
                   + ("读到" if row.get("ok") else str(row.get("reason") or "读不到"))
                   for row in diag)),
               (("节点进程下一步：节点已清退（不可逆）——「重新注册这台机器」会用同一台机器"
                 "开一个新节点 ID（旧节点保留为档案，不复活）；新节点要在「账户与安全」"
                 "重新绑定网页端才能接单。需要云端已上线 214（同机重注册）迁移。")
                if retired
                else (("节点进程下一步：" + str(daemon.get("next_step")))
                      if daemon.get("next_step") else "")),
               "配置文件：" + str(access.get("path") or "—") + "（0600，只在本机）",
               ("收款地址只支持 Polygon（ERC20，0x 开头 42 位）；TRC20 暂不支持"
                "（云端出款链只有 Polygon）—— 填地址与提交都在「账户与安全」。"),
               "该文件只存本机接入配置（节点密钥 / 收款地址 / 价格模式），"
               "不含账号登录态；账户资料要等节点绑定后从云端读取。"),
    )


def _diag_hint(diag: Sequence[Mapping[str, Any]]) -> str:
    """三级回退里**第一条真故障**的原因（跳过「手填为空」这种常态，也跳过最末级的连带现象）。

    「access.json 里没有手填值」是注册成功时的正常形态，不能当原因；
    「状态库读不到」往往是前一级失败后的连带现象（库都没建）。所以取第一条**有意义的**
    失败原因——它就是客户要动手的那一环。
    """
    for row in diag:
        if not isinstance(row, Mapping) or row.get("ok"):
            continue
        if str(row.get("level") or "").startswith("access.json"):
            continue
        reason = str(row.get("reason") or "")
        if reason:
            step = str(row.get("next_step") or "")
            return reason + ("（" + step + "）" if step else "")
    return "原因未知：看 logs/djb.log"


def _today_note(today: Any) -> str:
    """「今日」按 UTC 日界（服务端口径）；本地时区跨日时数字会看起来对不上，得写明。"""
    if today in (None, ""):
        return "服务端没有下发今天的数字（不是 0）"
    return "服务端下发值（UTC 日界）；本机不换算"


#: RC15-039 #17：档位**只有三个**（owner 2026-11-16 D-1：``paused`` 是状态，不是第四档）。
#: 每项 = (表内键, 档位文案, ``djb limits --preset`` 的取值)。
#: 第三列是**写命令**的取值（「全速」在本机命令里叫「全力以赴」），必须一一对上，
#: 否则切完回读永远不一致。前两列之外的地方不许再手写档位名。
#:
#: RC15-039 复核 M7（owner a′）：原来的第四列「一句话说明」写的是"只要接单就满载 /
#: 工作时段实时算力 / 只在我不使用电脑时工作"——这三句描述的是**本版 daemon 不做**的事
#: （`facts.PRESET_CONCURRENCY` 零消费），与页脚"本版不按档位调整"同屏矛盾，整列删掉。
YIELD_TIERS: tuple[tuple[str, str, str], ...] = (
    ("full", "全速", "全力以赴"),
    ("balanced", "均衡", "均衡"),
    ("saver", "省心", "省心"),
)
#: 表内键 → 写命令取值 / 档位文案 → 写命令取值（动作层按选中的**标签**查）
YIELD_PRESET_BY_KEY: dict[str, str] = {key: preset for key, _l, preset in YIELD_TIERS}
#: 键 → 中文档位名（复核 SHOULD-FIX 7：总览卡以前直接印原始键 `balanced`，中文界面里冒英文）
YIELD_LABEL_BY_KEY: dict[str, str] = {key: label for key, label, _p in YIELD_TIERS}
YIELD_PRESET_BY_LABEL: dict[str, str] = {label: preset for _k, label, preset in YIELD_TIERS}


def _yield_state_text(state: str) -> str:
    """让路页的状态卡：没跑就别说「运行中」（本地状态词只有 stopped/paused/online…）。"""
    if state == "paused":
        return MARK_WAIT + " 已暂停"
    if state in ("online", "running", "full", "balanced", "saver"):
        return MARK_DONE + " 运行中"
    if state == "stopped":
        return MARK_IDLE + " 已停止"
    return MARK_UNKNOWN + " 状态未知（" + (state or "未知") + "）"


def _yield_state_tone(state: str) -> str:
    if state == "paused":
        return "amber"
    if state in ("online", "running", "full", "balanced", "saver"):
        return "mint"
    return "muted"


#: #10（0.7.8）三档卡片的说明（设计 10）。数字只写本版真实存在的（facts.PRESET_CONCURRENCY
#: + DEFAULT_PRESET）：设计稿的「2.0× 收益 / 约 60% 占用」本版 daemon 不做，不写（RC15-039
#: 复核 M7 的教训：说明列许诺没实现的东西会和页脚「本版只记录档位偏好」自相矛盾）。
YIELD_TIER_DESC: dict[str, str] = {
    "full": "不限制 · 优先多用本机；并发上限 " + str(facts.PRESET_CONCURRENCY["全力以赴"]),
    "balanced": "推荐 · 适中占用；并发上限 " + str(facts.PRESET_CONCURRENCY["均衡"]),
    "saver": "低占用 · 少打扰；并发上限 " + str(facts.PRESET_CONCURRENCY["省心"]) + "（默认）",
}

#: #10：开关关/过期时的说明块（设计 10：不画灰按钮，改说明 + 去网页端入口）
YIELD_CONTROL_OFF_NOTE = (
    "本机接单控制已关闭（client.tray.control.enabled=false / 过期）——"
    "开关没打开之前「暂停接单 / 恢复接单」点多少次都不会生效；"
    "要暂停/恢复接单，先点下面「去网页端打开控制开关」，在网页端打开这个开关（或等它重新打开）。")


def _heartbeat_text(value: Any) -> str:
    """心跳时间 → 「12 秒前 / 2 分钟前」；读不到如实说「—」。"""
    moment = _parse_ts(value)
    if moment is None:
        return "—" if not value else str(value)
    delta = max(0, int((datetime.now(timezone.utc) - moment).total_seconds()))
    if delta < 60:
        return str(delta) + " 秒前"
    if delta < 3600:
        return str(delta // 60) + " 分钟前"
    return str(delta // 3600) + " 小时前"


def _yield(snapshot: Snapshot) -> View:
    data = _section(snapshot, "yield")
    available = snapshot.ok("yield")
    state = str(data.get("state") or "unknown")
    paused = state == "paused"
    reason_raw = str(data.get("reason") or "")
    reason = data.get("reason_label") or data.get("reason")
    # #10（0.7.8）：接单控制开关（client.tray.control.enabled）。字段缺省按开（0.7.7 行为）。
    control_raw = data.get("control_enabled")
    control_on = True if control_raw is None else bool(control_raw)
    can_pause = state in ("online", "starting")
    can_resume = paused and reason_raw in ("", "user_paused")
    if can_pause:
        pause_reason = ""
    elif paused:
        pause_reason = "已经是暂停状态"
    else:
        pause_reason = "daemon 当前没有在接单（" + state + "）：先启动/修复后再暂停"
    if can_resume:
        resume_reason = ""
    elif not paused:
        resume_reason = "当前不是暂停状态"
    else:
        resume_reason = ("当前是自动暂停（" + str(reason or reason_raw or "原因未知")
                         + "），不是用户暂停：不能手动恢复；先按提示处理暂停原因")
    # RC15-039 #17：当前档位以**本机配置里的 preset** 为准（``djb limits --preset`` 写的就是它），
    # 不从 yield_mode 猜：以前那行「模式」读的是另一个键，跟切档根本不是一个东西。
    preset = str(data.get("preset") or "")
    # RC15-039 复核 M7：首屏**没有**任何回读动作（数据来自本机配置），所以只说「本机配置」；
    # 「已回读」只在切档动作成功后出现（控制器注入 `readback_ok`）。
    verified = bool(data.get("readback_ok"))
    active_key = next((key for key, _l, value in YIELD_TIERS if value == preset), "")
    active_label = YIELD_LABEL_BY_KEY.get(active_key, "")
    # ── 顶部状态行（设计 10：● 接单中 · 档位：均衡 / online · accepting=true · 心跳 12 秒前）
    accepting = data.get("accepting")
    accepting_text = "true" if accepting is True else "false" if accepting is False else "—"
    heartbeat = _heartbeat_text(data.get("heartbeat_at"))
    if state in ("online", "starting", "running"):
        status_value = "● 接单中" + (" · 档位：" + active_label if active_label else "")
        status_tone = "mint"
    elif paused:
        if reason_raw == "user_paused":
            status_value = "● 已暂停接单 · 由本机手动暂停（user_paused）"
        else:
            status_value = "● 已暂停接单 · " + str(reason or reason_raw or "原因未知")
        status_tone = "amber"
    elif state == "stopped":
        status_value = "○ 已停止"
        status_tone = "muted"
    elif state in ("offline", "disconnected"):
        status_value = "○ 离线"
        status_tone = "muted"
    else:
        status_value = "○ 状态未知（" + state + "）"
        status_tone = "muted"
    status_meta = (state + " · accepting=" + accepting_text
                   + (" · 心跳 " + heartbeat if heartbeat else "")
                   + (" · " + str(reason) if reason else ""))
    if active_key:
        now_text = active_label
        now_meta, now_tone = ("本机配置 · 已回读" if verified else "本机配置"), "mint"
    else:
        now_text = "未知（没有回读到）"
        now_meta, now_tone = "读不到就不猜；点下面三档之一可重新写一次", "amber"
    # ── 三档卡片（#10）：点即切（表格行 = 一张档位卡；行内按钮 / 回车双击 / 单击都走 yield.tier）
    rows = tuple(
        Row((label, YIELD_TIER_DESC.get(key, ""),
             (MARK_DONE + " 当前") if key == active_key else ""),
            key=key,
            actions=(Action("yield.tier", "切到" + label),))
        for key, label, _value in YIELD_TIERS)
    cards: list[Card] = [Card("当前状态", status_value, status_meta, status_tone)]
    if paused:
        cards.append(Card("已暂停接单", status_value,
                          "不接新任务；已接的任务照常完成；恢复点右边按钮即可。", "amber"))
    cards.extend((Card("接单", _flag(accepting, "允许", "禁止", "未确认"), "", "default"),
                  Card("档位", now_text, now_meta, now_tone)))
    if not control_on:
        # 开关关/过期：不画灰按钮，改说明块 + 「去网页端打开控制开关 ↗」
        actions: tuple[Action, ...] = (
            Action("yield.control_console", "去网页端打开控制开关 ↗"),
            Action("yield.refresh", "刷新状态"),
        )
    else:
        actions = (Action("yield.pause", "暂停接单", enabled=can_pause,
                          reason=pause_reason, primary=True),
                   Action("yield.resume", "恢复接单", enabled=can_resume,
                          reason=resume_reason),
                   Action("yield.refresh", "刷新状态"))
    notes = [
        "点「全速 / 均衡 / 省心」→ 小确认「切到 全速？」→ 写入 → 回读 → 对勾移到新档；失败红字 + 原因。",
        "切档不打断在跑的任务、不重启服务；暂停/恢复是另一个动作，与托盘读同一份状态。",
        "本版只记录档位偏好；并发控制与自动暂停在后续版本生效。",
    ]
    if not control_on:
        notes.insert(0, YIELD_CONTROL_OFF_NOTE)
    elif control_raw is None:
        pass
    return View(
        key="yield", title="暂停接单",
        # 「暂停」是**状态**不是档位（owner D-1）：它只由下面两个按钮进出
        subtitle="三档模式 · 暂停是状态，不占档位",
        cards=tuple(cards),
        table=Table(("档位", "说明", "当前"), rows, empty="档位暂不可用",
                    activate="yield.tier", click_activate=True, title="档位"),
        actions=actions,
        unavailable=_missing(snapshot, ("yield",)),
        notes=tuple(notes),
    )


def binding_state(snapshot: Snapshot) -> tuple[bool | None, str]:
    """**绑定态的唯一判定源**（RC15-039 #9）：返回 ``(是否已绑定, 节点 ID)``。

    总览「三步接上」与账户页「节点绑定」都从这里取，不许各算各的——以前总览看「本机有没有
    节点凭据」、账户页看「服务端 binding」，于是同一屏同时出现「3 / 3 接入完成」和「未绑定」（#9），
    还把「节点 ID 存在」读成「没注册」（#33）。
    """
    account = _section(snapshot, "account")
    access = _section(snapshot, "access")
    profile = _mapping(account.get("profile"))
    security = _mapping(account.get("security"))
    binding = _mapping(access.get("binding"))
    bound = _account_bound(profile, security, binding)
    node_id = str(profile.get("node_id") or security.get("node_id") or "")
    return bound, node_id


#: 云端节点 ID 前缀（``n_`` / 旧版 ``nd_``）：**日常界面不许出现**
NODE_ID_PREFIXES: tuple[str, ...] = ("n_", "nd_")
#: 云端 ``user_code`` 契约：``^[A-Z2-9]{8}$``（不含 0/1/I/O 这类易混字符）
SHORT_CODE_LEN = 8
_SHORT_CODE_ALPHABET = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ23456789")


def copy_action(key: str, what: str, *, enabled: bool = True, reason: str = "",
                group: str = "", primary: bool = False) -> Action:
    """**统一复制组件**（R2.1 ④）：绑定码 / 链接 / 地址 / 密钥 都走这一个入口。

    复制这条路以前四页各写一遍按钮：文案有的叫「复制」有的叫「…到剪贴板」，禁用态有的
    有原因有的空白，反馈只活在状态栏。现在统一三件事：

    * 文案固定 ``复制 + what``（what 是**客户认得的那个东西**，如「绑定码」）；
    * 禁用必须给 ``reason``（说不出为什么能点/不能点，等于让客户猜）；
    * 成败反馈由 app 的 ``copy_text`` 统一 toast（成功「已复制 …」，失败说剪贴板被占）。
    """
    return Action(key, "复制" + what, enabled=enabled, reason=reason, group=group,
                  primary=primary)


def format_short_code(code: object) -> str:
    """8 位绑定码 → ``XXXX-XXXX``（去分隔符 / 转大写；不是 8 位就原样返回）。

    绑定码**只用于绑定**（owner D1 / CHG-20261219-02 §17.3）：它是一次性的、10 分钟过期，
    当「节点号」用会误导客户以为可以长期对外报这个号。这里只负责显示口径，不判断有效性
    （有效性在 device_flow 里）。
    """
    text = str(code or "").strip().upper().replace("-", "").replace(" ", "")
    if len(text) != SHORT_CODE_LEN or any(ch not in _SHORT_CODE_ALPHABET for ch in text):
        return str(code or "").strip()
    return text[:4] + "-" + text[4:]


def mask_node_id(node_id: object) -> str:
    """节点 ID → 日常展示用的短标签（``…3f9a2c1b``）；**绝不返回 ``n_`` 长串**。

    为什么不是全文：节点 ID 是 ``n_`` + 32 位十六进制，塞进首屏/卡片副标题后每条都折行
    （R2.1 ② DoD「界面不出现 n_ 长串」）。客户日常认「后 8 位」足够；客服核对要走
    「复制节点 ID」或「高级（排障用）」里的完整值。
    """
    text = str(node_id or "").strip()
    if not text or text in ("—", "None"):
        return "—"
    for prefix in NODE_ID_PREFIXES:
        if text.lower().startswith(prefix):
            text = text[len(prefix):]
            break
    text = text.strip() or str(node_id or "").strip()
    return ("…" + text[-8:]) if len(text) > 8 else text


def node_label(node_id: object, display_name: object = "") -> str:
    """人看的节点名：有设备名用设备名，否则用 :func:`mask_node_id` 的短标签。

    设备名（``profile.display_name``）是客户自己在网页端起的名字，比 ID 好认；
    这里**不做截断**（改名是客户的事），只在没有名字时才退回短标签。
    """
    name = str(display_name or "").strip()
    if name and name not in ("—", "None"):
        return name
    return mask_node_id(node_id)


def _origin_text(origin: object) -> str:
    """数据来源的人话（``local`` → 本机，``cloud`` → 云端；未知值原样，不吞信息）。"""
    text = str(origin or "local").strip().lower()
    return {"local": "本机", "cloud": "云端", "cache": "缓存"}.get(text, str(origin or "本机"))


def _account_bound(profile: Mapping[str, Any], security: Mapping[str, Any],
                   binding: Mapping[str, Any]) -> bool | None:
    """账户页的绑定态：服务端 binding 优先，其次 profile.bound，最后看本机有没有节点凭据。

    ``binding.state`` 是网页端/云端口径（bound / active / unbound…）；本机没登录时
    两者都缺，按「未绑定」处理，这样「绑定网页端」入口才会出现在新用户眼前。

    2026-12-14（RM-078）：本机有 ``node_id`` **不等于**已绑定。节点注册成功但网页端还没
    绑定账号时，``binding`` 可能整段缺失（旧云端/查询失败）；0.5.8 的假绑定就是把它读成
    「已绑定」。现在这种情况返回 ``None``（未确认），由账户页显示「未确认 + 去绑定」，
    绝不再从 ``node_id`` 推断 ``True``。
    """
    server = _binding_bound(binding) if isinstance(binding, Mapping) else None
    if server is not None:
        return server
    value = profile.get("bound")
    if isinstance(value, bool):
        return value
    if profile.get("node_id") or security.get("node_id"):
        return None
    return False if (profile or security) else None


def _account(snapshot: Snapshot) -> View:
    account = _section(snapshot, "account")
    raw_profile = account.get("profile")
    profile_available = isinstance(raw_profile, Mapping)
    profile = raw_profile if profile_available else {}
    security = account.get("security") if isinstance(account.get("security"), Mapping) else {}
    access = _section(snapshot, "access")
    binding = access.get("binding") if isinstance(access.get("binding"), Mapping) else {}
    unavailable = _missing(snapshot, ("account",))
    profile_note = str(account.get("note") or "").strip()
    status_section = _section(snapshot, "status")
    # 真实 ``djb status --json`` / daemon status 只有 ``reason``（代码值）+ ``reason_label``；
    # ``reason_code`` 是旧/测试形状。两种都认，避免真实载荷下 credential_invalid 分支永不命中。
    status_reason = str(status_section.get("reason_code")
                        or status_section.get("reason") or "").strip()
    if not profile_available and status_reason == "credential_invalid":
        # 2026-12-17 日志证据（djb.log channel.auth_failed → daemon credential_invalid）：
        # 云端 401 不是网络问题，是节点密钥已失效；直接告诉用户怎么恢复，别只说「读取失败」。
        profile_note = ("节点密钥已失效（credential_invalid）：云端拒绝了本机凭据；"
                        "在下方「" + GROUP_BIND + "」重新绑定即可恢复本机身份")
    # 节点侧接口给的是**节点身份**（node_id/state/region/platform/bound），
    # 旧/演示形状给的是账户（email/role/2FA）；两种都如实展示，缺的字段给「—」。
    # 2026-12-17 真人测试：云端 profile 401/网络失败时 profile={}，旧实现只看云端
    # node_id → 整页读不到「本机与身份」，反而滑到「双因素验证」卡。本机 security
    # 里已经有节点 ID，优先云端、缺失时回退本机（绑定状态仍由 binding_state 判定）。
    security_node_id = str(security.get("node_id") or "").strip()
    node_id = str(profile.get("node_id") or "").strip() or None
    if not node_id and not profile_available:
        # 只在云端资料确实没读到时回退本机；profile 正常返回账户形状（只有邮箱、
        # 没有 node_id）时保持旧口径，第一栏仍叫「邮箱」。
        node_id = security_node_id or None
    email = profile.get("email")
    # R2.1 ②：身份栏日常只显示「设备名 / 后 8 位」，完整 ID 折叠进「高级（排障用）」。
    identity = node_label(node_id, profile.get("display_name")) if node_id else str(email or "—")
    full_node_id = str(node_id or "")
    identity_meta = str(profile.get("state") or profile.get("role")
                        or ("本机凭据（云端资料读取失败）" if node_id and not profile_available
                            else "—"))
    bound, bound_node_id = binding_state(snapshot)
    # 绑定入口**不能**被「本域暂不可用」挡掉：未登录时账户域本来就取不到云端数据，
    # 而那正是最需要「绑定网页端」的时刻（2026-11-11 正式环境实测：账户页只剩一行
    # 「账户资料暂不可用」，按钮全被隐藏，用户没有任何可点的下一步）。
    can_bind = bound is not True
    # R8（F1）：节点密钥失效后的自动恢复状态由 controller 注入（视图只读）。
    # 恢复中：置灰所有绑定入口 + 一句话说清「正在自动恢复」；失败：给重试/网页解绑两条路。
    recovery = account.get("binding_recovery")
    recovery = recovery if isinstance(recovery, Mapping) else {}
    recovery_state = str(recovery.get("state") or "").strip().lower()
    if recovery_state not in ("recovering", "failed"):
        recovery_state = ""
    recovery_reason = public_reason(recovery.get("reason"))
    recovery_text = ""
    if recovery_state == "recovering":
        recovery_text = BIND_RECOVERING_TEXT
    elif recovery_state == "failed":
        recovery_text = BIND_RECOVER_FAILED_TEMPLATE.format(reason=recovery_reason)
    recovery_blocked = bool(recovery_state)
    # 置灰入口旁只要一句短话：长文只在「节点密钥」字段出现**一次**。
    # （2026-12-18 真机 0.7.6：同一条长 reason 挂在 3 个置灰入口上各渲一列 → 整页炸版。）
    recovery_block_reason = ""
    if recovery_state == "recovering":
        recovery_block_reason = BIND_RECOVERING_TEXT
    elif recovery_state == "failed":
        recovery_block_reason = "节点密钥待恢复：先点「" + BIND_RECOVER_RETRY_LABEL + "」"
    if unavailable and can_bind:
        # unavailable 是 tuple（每个不可用数据域一条原因）：只给账户这一条追加可操作解释，
        # 别把整页顶部变成一长串。
        unavailable = tuple(
            item + "（按下方步骤绑定后即可读取账户资料；不是配置损坏）" if index == 0 else item
            for index, item in enumerate(unavailable))
    twofa = profile.get("twofa_enabled", profile.get("mfa_enabled"))
    if not profile_available:
        twofa = None
    if bound is not None:
        # RC15-039 #33：「未绑定」只说**网页端账号**没绑到这个节点，不等于节点没注册。
        # F49（2026-11-24 真机）：这张卡只说「未绑定」，不给动作，客户不知道去哪点。
        # 卡片本身不能放按钮，就把去处写在卡里（和下方动作区的分组标题一字不差）。
        binding_meta = ("服务端视图（只读）" if bound is True else
                        ("本机已有节点凭据，只是网页端账号还没绑到它 → 下方「" + GROUP_BIND + "」"
                         if (bound_node_id or security.get("node_id")) else
                         "还没绑到网页端账号 → 下方「" + GROUP_BIND + "」里点「绑定网页端」"))
        second = Card("节点绑定", _flag(bound, "已绑定", "未绑定"),
                      binding_meta, "mint" if bound is True else "amber")
    elif node_id:
        # 2026-12-14（RM-078）：有节点 ID 但服务端没给绑定态 → 不能显示「已绑定」。
        # 这不是「未绑定」：可能是云端查询失败，也可能是网页端还没绑；如实说「未确认」。
        second = Card(
            "节点绑定", "未确认",
            ("云端资料读取失败：本机节点身份已读到，但不能当作绑定成功；"
             "先在下方「" + GROUP_BIND + "」核对/重新绑定"
             if not profile_available else
             "服务端没有返回绑定状态：点下方「" + GROUP_BIND + "」里的"
             "「绑定网页端」核对；未确认前不要当作绑定成功"),
            "amber")
    else:
        second = Card(
            "本机与身份", "未读取到",
            ("云端资料读取失败，本机也没有节点凭据：先检查网络/登录，再在下方「"
             + GROUP_BIND + "」重新绑定" if not profile_available else
             "还没有节点身份：先在下方「" + GROUP_BIND + "」绑定这台电脑"
             + ("；双因素验证是可选设置，不影响绑定与共享" if twofa is not True else "")),
            "amber")
    if node_id:
        fields: list[Field] = [Field("节点标识", identity, key="node_label",
                                     hint="日常只看后 8 位（客服核对用「复制节点 ID」）",
                                     group=GROUP_IDENTITY),
                               Field("完整节点 ID", full_node_id, key="node_id",
                                     advanced=True,
                                     hint="服务端下发的完整值（只读）；排障/客服核对用",
                                     group=GROUP_IDENTITY)]
    else:
        fields = [Field("邮箱", identity, key="email", hint="登录后在服务端修改",
                        group=GROUP_IDENTITY)]
    if node_id:
        fields.extend([
            Field("节点状态", str(profile.get("state") or
                                  ("云端资料读取失败" if not profile_available else "—")),
                  key="state",
                  group=GROUP_IDENTITY),
            Field("地域", str(profile.get("region") or "—"), key="region",
                  group=GROUP_IDENTITY),
            Field("平台", str(profile.get("platform") or "—"), key="platform",
                  group=GROUP_IDENTITY),
            Field("最后在线", _local_time(profile.get("last_seen_at")), key="last_seen_at",
                  group=GROUP_IDENTITY),
        ])
    if node_id and not profile_available:
        fields.append(Field("云端资料",
                            profile_note or "云端资料暂不可用",
                            key="profile_note", tone="amber", group=GROUP_IDENTITY,
                            hint=("本机节点身份仍在（上面显示的是本机凭据）；"
                                  + ("点下方「重新绑定」恢复云端连接"
                                     if status_reason == "credential_invalid" else
                                     "检查网络/登录状态后点刷新，或重新绑定"))))
    if node_id and email:
        fields.append(Field("邮箱", str(email), key="email", hint="登录后在服务端修改",
                            group=GROUP_IDENTITY))
    if profile.get("role"):
        fields.append(Field("角色", str(profile.get("role") or "—"), key="role",
                            group=GROUP_IDENTITY))
    if twofa is not None:
        fields.append(Field("2FA 状态（可选）", _flag(twofa, "已开启", "未开启"), key="twofa",
                            hint=("两步验证是可选设置，不影响绑定与共享；需要时在网页端自行管理"
                                  if twofa is not True else "已开启，可在网页端管理"),
                            group=GROUP_IDENTITY))
    if can_bind:
        fields.append(Field("网页端", facts.WEB_CONSOLE_URL, key="web_console",
                            hint="在网页端 → 共享算力 → 节点与绑定 → 生成绑定码，然后粘贴到这里",
                            group=GROUP_BIND))
    if recovery_text:
        fields.append(Field("节点密钥", recovery_text, key="binding_recovery",
                            tone="amber", group=GROUP_BIND,
                            hint=("正在自动重新登记这台电脑的节点身份：请稍候，不需要重复点击"
                                  if recovery_state == "recovering" else
                                  "下一步：" + BIND_RECOVER_RETRY_LABEL + " / "
                                  + BIND_RECOVER_WEB_LABEL)))
    # E（RC14 IA 拆分）：USDT 收款地址**只在这里**（原来在「接入配置」，两处都能填、
    # 两处都以为生效）。输入框不预填掩码（prefill=False），否则一点保存就把掩码写回配置。
    payout = _payout_state(access)
    fields.append(Field("USDT 收款地址", payout["local"], key="usdt_address", editable=True,
                        prefill=False,
                        hint=(payout_mod.CHAIN_HINT + "｜本机已存：" + payout["local"]
                              + "｜云端：" + payout["hint"]),
                        group=GROUP_PAYOUT))
    # 原来「USDT 收款地址（云端）」是首排第 4 张卡：和身份卡并排，等于把「收款」又和
    # 「身份/绑定」混在一屏。现在降成收款区里的一行只读状态，整页只剩 3 张身份卡。
    fields.append(Field("云端收款状态", payout["state"], key="payout_state",
                        hint=payout["meta"], tone=payout["tone"],
                        group=GROUP_PAYOUT))
    # R2.1 ④：地址也走统一复制组件（填了就复制；没填先给原因，不让点空白按钮）
    address_ready = bool(payout["local"] and payout["local"] != "—")
    actions_payout = [copy_action("account.copy_address", "收款地址", enabled=address_ready,
                                  reason="" if address_ready else "本机还没填收款地址",
                                  group=GROUP_PAYOUT)]
    # RC14 C 设备码状态（开关关 → 整段不渲染，连状态都不显示）
    device = account.get("device_flow") if isinstance(account.get("device_flow"), Mapping) else {}
    device_on = bool(device.get("enabled"))
    device_state = str(device.get("state") or "idle")
    if device_on and can_bind:
        from .. import device_flow as flow_mod

        state_text = flow_mod.STATE_TEXT.get(device_state, device_state)
        # R2.1 ② + §17.3（0.7.8）：绑定码按契约显示成 XXXX-XXXX（原来是 8 位连写，客户照着
        # 念会错位），并在旁边给「复制绑定码」——统一叫「绑定码」（不再叫「短码/设备码」），
        # 绑定完成后不再显示（owner D1）；等待态显示剩余时间与 5/15/30 s 退避。
        short_code = format_short_code(device.get("user_code"))
        link = str(device.get("confirm_url") or device.get("verify_url") or "")
        remaining = ""
        if device_state == "pending":
            try:
                left = int(device.get("expires_in") or 0) - int(device.get("elapsed_s") or 0)
            except (TypeError, ValueError):
                left = 0
            if left > 0:
                remaining = "还剩 %d:%02d" % (left // 60, left % 60)
        detail = "｜".join(item for item in (
            short_code,
            remaining,
            "在已打开的网页点「确认绑定」" if device_state == "pending" and link else "",
            ("等待第 " + str(device.get("attempts") or 0) + " 次确认（5/15/30 s 退避）"
             if device_state == "pending" else ""),
            str(device.get("reason") or "")) if item)
        fields.append(Field("绑定码", detail or "未申请", key="device_state",
                            group=GROUP_BIND,
                            hint=(("打开 " + (link or "确认链接")
                                   + " 并在网页里点「确认绑定」；本机每 5/15/30 秒自动问一次，"
                                   "10 分钟停（绑定码只用于绑定，一次性；成功前不失效，"
                                   "成功后这个码作废）")
                                  if device_state == "pending" else
                                  "状态：" + state_text + "（"
                                  + (str(device.get("hint") or "") or "点左边按钮开始") + "）"
                                  + "；绑定码只用于绑定，10 分钟内一次性"
                                  + "；成功前不失效（可重试），成功后这个码作废")))
    fields.append(Field("会话", "本机窗口", key="session", hint="关闭窗口不会退出登录",
                        group=GROUP_IDENTITY))
    actions: list[Action] = list(actions_payout)
    # RC14 C 设备码：主按钮 = 「在浏览器确认绑定」（开关关着 → 只保留老的手输码入口）
    if device_on and can_bind:
        actions.append(Action("account.bind_device", "在浏览器确认绑定", primary=True,
                              enabled=device_state not in ("pending",) and not recovery_blocked,
                              reason=(recovery_block_reason if recovery_blocked else
                                      ("正在等待网页确认（" + format_short_code(device.get("user_code"))
                                       + "）：确认后本机会自动接上；要重来先点「停止等待」"
                                       if device_state == "pending" else "")),
                              group=GROUP_BIND))
        if device_state == "pending":
            actions.append(Action("account.bind_device_cancel", "停止等待", group=GROUP_BIND))
            if short_code:
                actions.append(copy_action("account.copy_short_code", "绑定码",
                                           group=GROUP_BIND))
            if device.get("confirm_url") or device.get("verify_url"):
                actions.append(copy_action("account.copy_verify_url", "一键确认链接",
                                           group=GROUP_BIND))
    if recovery_state == "failed":
        # 失败态的两条下一步（spec §2）：点此重试 / 到网页端解绑后重新绑定。
        actions.append(Action("account.bind_recover", BIND_RECOVER_RETRY_LABEL,
                              primary=True, group=GROUP_BIND))
        actions.append(Action("account.recover_open_web", BIND_RECOVER_WEB_LABEL,
                              group=GROUP_BIND))
    if can_bind:
        actions.append(Action("account.bind", "绑定网页端" if not device_on else "手输绑定码",
                              primary=not device_on and not recovery_blocked,
                              enabled=not recovery_blocked,
                              reason=recovery_block_reason if recovery_blocked else "",
                              group=GROUP_BIND))
    # 2026-12-17 真人测试：2FA 是可选安全设置，不应在账户页被当成必做步骤推销。
    # 只有已经开启时才保留「去控制台管理 2FA」入口；未开启/未知时不再显示「开启 2FA」，
    # 也不再抢占 primary。
    if twofa is True:
        actions.append(Action("account.open_2fa_page", "去控制台管理 2FA",
                              group=GROUP_IDENTITY))
    # ── G4（RC14 P0）：更新检查入口 + 九状态下的可操作项
    # 放在「账户与安全」而不是总览：低频操作，且本页已有「网页端」等外链字段。
    update = account.get("update") if isinstance(account.get("update"), Mapping) else {}
    update_unavailable = str(update.get("unavailable") or "")
    checked_at = str(update.get("checked_at") or "")
    verify_state = str(update.get("verify_state") or "")
    state_text = UPDATE_STATE_TEXT.get(verify_state) or (
        "尚未检查过" if not verify_state else verify_state)
    # D2（2026-11-18 客户报障）：版本卡必须写**实际在跑的程序版本**。
    # 旧实现读 ``current_version``（= 安装记录），手工解压换包不会写记录，于是
    # 侧栏 v0.3.11 / 本条 0.3.0 自相矛盾。记录值只在提示里出现（并且明说已校正），
    # 后端字段 ``package_version`` / ``install_record_version`` 见 ``update.status()``。
    package_version = str(update.get("package_version") or update.get("current_version") or "")
    recorded_version = str(update.get("install_record_version") or "")
    record_stale = bool(package_version and recorded_version
                        and recorded_version != package_version)
    version_hint = (str(update.get("channel") or "") + " 渠道 · "
                    + (str(update.get("edition") or "") or "本机"))
    if record_stale:
        version_hint += "（安装记录为 " + recorded_version + "，已按实际程序显示）"
    fields.extend([
        Field("当前版本", package_version or "暂不可用",
              key="update_version",
              hint=version_hint,
              tone="amber" if record_stale else "muted",
              group=GROUP_IDENTITY),
        # F47（2026-11-24 真机）：「上次检查 还没检查过」+「上次结果 尚未检查」两行同义并存。
        # 合成一行：时间在前、结果在后，一个 Field 说清一件事。
        Field("上次检查",
              ((_local_time(checked_at) + " · ") if checked_at else "")
              + (update_unavailable or state_text),
              key="update_checked_at",
              hint=str(update.get("hint") or ""),
              tone="amber" if update_unavailable else "muted",
              group=GROUP_IDENTITY),
    ])
    update_actions: list[Action] = [Action("update.check", "检查更新",
                                           enabled=not update_unavailable,
                                           reason=update_unavailable or "",
                                           group=GROUP_IDENTITY)]
    if verify_state == "eligible":
        # 2026-11-19：换装能力还没上线（N4），旧文案「安装更新（重启生效）」会让客户以为
        # 点完重启就变新版，实际只是下载校验。改成实话，别把「没反应」再造一次。
        update_actions.append(Action("update.apply", "下载更新包（不自动替换当前版本）", primary=True,
                                     group=GROUP_IDENTITY))
    elif verify_state == "no_artifact":
        # 只写「暂无安装包」客户会以为「没有更新」→ 必须给一条能点的路（G4-4）
        update_actions.append(Action("update.download", "去下载页手动下载", primary=True,
                                     group=GROUP_IDENTITY))
    actions.extend(update_actions)
    actions.append(Action("account.submit_payout", "提交收款地址到云端",
                          enabled=payout["can_submit"], group=GROUP_PAYOUT,
                          reason="" if payout["can_submit"] else
                          ("云端收款地址功能还没开放（等平台开启后再提交）"
                           if payout["disabled"] else
                           ("先填好 Polygon 收款地址再点这里提交"
                            if bound is True else
                            "节点还没绑定账户：先完成上面的绑定"))))
    # RC14 B：引导重跑入口**永久**在本页（不是只在首次启动出现）；开关关 → 隐藏
    onboarding = access.get("onboarding") if isinstance(access.get("onboarding"), Mapping) else {}
    if onboarding.get("enabled"):
        actions.append(Action("account.rerun_onboarding", "重新运行首次引导",
                              group=GROUP_IDENTITY))
    # 解绑 = 原来「接入配置」页那颗「粘贴绑定码绑定」的对偶：绑定与解绑都只在本页。
    # 键名保留 ``account.logout``（接口只加不改）：它就是「解绑 + 清本机密钥」那一个动作。
    # 2026-11-24（R2 生产 E2E）：未绑定账户时这颗按钮仍叫「解绑这台电脑（登出…）」，
    # 可本机根本没有账户可登出——点下去只是清本机密钥。按有没有账户说人话：
    # 绑定 → 解绑并清密钥；未绑定 → 清除本机节点身份（重新注册）。
    actions.append(Action(
        "account.logout",
        ("解绑这台电脑（登出并清本机密钥）" if bound
         else "清除本机节点身份（用于重新注册）"),
        danger=True,
        enabled=bool(security.get("node_id")) and not recovery_blocked,
        reason=(recovery_block_reason if recovery_blocked else
                ("" if security.get("node_id")
                 else ("本机无凭据（解绑要清本机密钥）" if node_id else "尚未登录"))),
        group=GROUP_IDENTITY))
    if can_bind:
        actions.append(Action("account.open_web", "打开网页端", group=GROUP_IDENTITY))
    notes = [str(account.get("note") or "未登录时只显示本机信息。"),
             ("收款地址只支持 Polygon（ERC20，0x 开头 42 位）；TRC20 暂不支持"
              "（云端出款链只有 Polygon）。"),
             payout_mod.summarize(payout["row"]) if payout["ok"] else ""]
    if verify_state == "failed_verify":
        notes.insert(0, "上次更新校验失败，已拒装（安全拦截）；版本未变，请联系客服核查更新源。")
    elif verify_state == "no_artifact":
        notes.insert(0, "本平台暂无安装包——这不是「没有更新」，请点「去下载页手动下载」。")
    elif verify_state == "not_eligible":
        notes.insert(0, "上次未命中灰度桶（当前 " + str(update.get("bucket") or "?")
                     + "%），本轮不更新；下一波会自动再检查。")
    if can_bind:
        notes = [
            # RC15-039 #11：绑定是**界面内动作**（「手输绑定码」按钮弹输入框，界面自己调本机命令），
            # 不再甩半条 CLI 命令当解决方案。
            "绑定：在网页端 → 共享算力 → 节点与绑定 → 生成绑定码，回到这一页点「手输绑定码」"
            "（或「绑定网页端」）把码粘进去。",
            "网页端：" + facts.WEB_CONSOLE_URL,
        ] + notes
        if not (security.get("node_id") or profile.get("node_id")):
            # 首启脚注（spec §2）：Windows 首次监听 1717 会弹防火墙授权，没点允许
            # 客户看到的是「客户端卡住」。把授权口径写在绑定页，别让人猜。
            notes = [FIREWALL_NOTE] + notes
    if bound is False and (bound_node_id or security.get("node_id")):
        # RC15-039 #33：一句话说清三个状态的关系，别让「未绑定 / 在线 / 有凭据」互相打脸。
        notes = [
            "「未绑定」只说网页端账号还没绑到这个节点；节点本身是存在的"
            "（节点 ID 见「账户」卡，本机凭据见「本机凭据」卡）。"
        ] + notes
    return View(
        key="account", title="账户与安全",
        subtitle="节点身份 · 绑定 · 双因素 · 登出",
        # 2026-11-19：首排只留**身份**三张卡。USDT 云端状态挪进「收款区」（见上），
        # 否则收款信息又和身份并排出现，等于把刚分开的两件事重新混在一屏。
        cards=(Card("账户", identity, identity_meta, "default"), second,
               Card("本机凭据", _storage_text(security.get("storage")),
                    str(security.get("node_id") or "本机未保存"), "muted")),
        fields=tuple(fields),
        actions=tuple(actions),
        unavailable=unavailable,
        notes=tuple(notes),
    )


# ─────────────────────────────────────────────────────────── RC14 B 首次引导（应用内面板）
@dataclass(frozen=True)
class OnboardingPanel:
    """首启引导的**投影**（无 Tk）：标题 / 正文 / 步骤序号 / 动作。

    应用层把它画成主界面上方的一条面板（**不是模态**：不遮挡、不拦点击），并直接复用
    同一套 :class:`Action`（键名与其它页一致，点下去仍走 controller.action）。
    """

    step: int                  # 1..3；4 = 完成页
    total: int
    title: str
    body: str
    actions: tuple[Action, ...] = ()

    @property
    def done(self) -> bool:
        return self.step > self.total


def onboarding_panel(step: int, *, total: int = 3, bound: bool | None = None,
                     upstream_count: int = 0, device_on: bool = False) -> OnboardingPanel:
    """按步骤给面板（跳过按钮在**每一步**都有：这是 owner 的硬要求）。"""
    step = max(1, min(total + 1, int(step)))
    from .. import onboarding as onboarding_mod

    if step > total:
        marks = []
        marks.append("✓ 已绑定" if bound is True else
                     "· 还没绑定（随时可在「账户与安全」绑定）")
        marks.append("✓ 已提供 " + str(upstream_count) + " 个接入"
                     if upstream_count else "· 还没提供上游（随时可在「提供 Token Plan」添加）")
        return OnboardingPanel(
            step=step, total=total, title=onboarding_mod.DONE_TITLE,
            body="  ".join(marks),
            actions=(Action("onboarding.finish", "进入主界面", primary=True),
                     Action("onboarding.rerun", "重新运行引导")))
    actions = [Action("onboarding.next", "开始" if step == 1 else "下一步", primary=True)]
    if step == 2:
        # 审计 P1-2（2026-12-13）：旧实现固定挂 ``account.bind``（弹「粘贴绑定码」输入框）
        # 却写「在浏览器确认绑定」——不打开浏览器，取消后首跑客户手里没有任何码 = 卡死。
        # 与账户页同一口径（见本文件 account 视图）：设备码开关开着 → ``account.bind_device``
        # （浏览器确认）；关着 → 只剩手输码这一条路，就照实写「手输绑定码」。
        if device_on:
            actions.append(Action("account.bind_device", "在浏览器确认绑定"))
        else:
            actions.append(Action("account.bind", "手输绑定码"))
    if step == 3:
        actions.append(Action("token_plan.add_upstream", "去填接入"))
    actions.append(Action("onboarding.skip", "跳过这一步"))
    if step == 1:
        actions.append(Action("onboarding.skip_all", "跳过设置，直接进入"))
    if step > 1:
        actions.append(Action("onboarding.back", "上一步"))
    body = onboarding_mod.step_body(step)
    if step == 2:
        # F4 首启脚注（spec §2）：绑定这一步正好是 Windows 首次监听镜像端口的时候。
        body = body + "  " + FIREWALL_NOTE
    return OnboardingPanel(
        step=step, total=total, title=onboarding_mod.step_title(step),
        body=body, actions=tuple(actions))


#: 日志级别 → 客户看到的筛选文案（值仍是契约里的 ``debug``/``info``/…）
LOG_LEVEL_TEXT = {"all": "全部级别", "debug": "debug（调试）", "info": "info（信息）",
                  "warning": "warning（警告）", "error": "error（错误）",
                  "critical": "critical（严重）"}


def dataclass_is_instance(value: Any) -> bool:
    """``is_dataclass`` 对**类**也回真；这里只认实例。"""
    return not isinstance(value, type) and is_dataclass(value)


def _content_key(prefix: str, parts: Any, seen: dict[str, int]) -> str:
    """列表项的内容身份：``<prefix>-<内容哈希>``；**逐字相同**的行才补 ``#2``。

    用途：Treeview 的 iid 必须唯一（撞了会 TclError 打死窗口），但 id 又不能用序号，
    否则上面插一行、下面全变。两行内容逐字相同时它们本来不可区分，计数器是唯一选择。
    """
    digest = hashlib.sha1("\x1f".join(str(part) for part in parts).encode("utf-8")).hexdigest()[:10]
    key = prefix + "-" + digest
    if key in seen:
        seen[key] += 1
        return "%s#%d" % (key, seen[key])
    seen[key] = 0
    return key


def _logs(snapshot: Snapshot) -> View:
    logs = _section(snapshot, "logs")
    total = logs.get("total")
    rows = []
    seen: dict[str, int] = {}
    for index, row in enumerate(logs.get("rows") if isinstance(logs.get("rows"), list) else []):
        if not isinstance(row, Mapping):
            continue
        level = str(row.get("level") or "unknown")
        mark = (MARK_FAIL if level in ("error", "critical") else
                MARK_WAIT if level == "warning" else
                MARK_UNKNOWN if level == "unknown" else MARK_IDLE)
        tone = ("red" if level in ("error", "critical") else
                "amber" if level == "warning" else
                "muted" if level == "unknown" else "default")
        # RC15-039 #5：错误行自带的原因/下一步**原样上屏**（`_parse_log_line` 已把它们
        # 摊在 row["fields"] 里）。没有就写「—」，绝不拿别的东西冒充一句原因。
        payload = row.get("fields") if isinstance(row.get("fields"), Mapping) else {}
        reason = str(payload.get("reason") or "").strip()
        next_step = str(payload.get("next_step") or "").strip()
        # key = **内容身份**，不许带序号（复核 MF-1：`logs-%04d-<ts>` 里的序号会让
        # 顶部插一行时下面每行的 a11y 路径全变，读屏焦点跟着跳到别人身上）。
        # 仍然必须唯一：同一微秒可能被写两遍（init 与 daemon 各写一遍同一事件），
        # 完全相同的两行只能用「同内容计数器」区分——那是这类行唯一的不稳定点，已写进
        # `a11y/tree._row_id` 的文档。
        rows.append(Row((mark + " " + level, str(row.get("ts") or "—"),
                         str(row.get("event") or "—"),
                         reason or "—", next_step or "—"),
                        key=_content_key("logs", (level, str(row.get("ts") or ""),
                                                  str(row.get("event") or ""),
                                                  reason, next_step), seen),
                        tone=tone))
    level = str(logs.get("level") or "all")
    levels = [str(item) for item in (logs.get("levels") or []) if str(item)]
    options = (("all", LOG_LEVEL_TEXT["all"]),) + tuple(
        (item, LOG_LEVEL_TEXT.get(item, item)) for item in levels)
    filtered = level != "all"
    count_meta = ("共 " + str(total) + " 行 · 已筛选" if filtered and _is_number(total)
                  else "共 " + str(total) + " 行" if _is_number(total) else "尾部 200 行")
    # RC15-039 复核 M4：筛到 0 行时旧文案写「日志文件尚未生成」——同屏卡片却写着「共 N 行」，
    # 屏幕上的事实性错误。行的有无有三种原因，文案必须分开说，不许拿「文件没生成」兜一切。
    if rows:
        empty_text = _empty_text(snapshot, "logs", "日志文件尚未生成")
    elif filtered:
        # 级别名用**裸名**（`LOG_LEVEL_TEXT` 里是「debug（调试）」，套进括号会变成套娃）
        empty_text = ("当前筛选（" + level + "）下没有日志行；换一个级别，或选「"
                      + LOG_LEVEL_TEXT["all"] + "」。")
    elif _is_number(total) and int(total) > 0:
        empty_text = "日志里有 " + str(total) + " 行，但没能解析出可显示的行（详情见日志文件）。"
    else:
        empty_text = "日志文件尚未生成（本机还没有任何日志行）。"
    return View(
        key="logs", title="日志",
        subtitle="本机日志 · 本页显示最近 200 行（级别筛选只改显示）",
        cards=(Card("行数", _count(snapshot, "logs", str(len(rows))), count_meta, "default"),),
        # 窄窗先让出「原因/下一步」（正文在下面详情抽屉里，点一行就能看全）
        table=Table(("级别", "时间", "事件", "原因", "下一步"), tuple(rows),
                    note=str(logs.get("note") or ""),
                    empty=empty_text,
                    narrow_hide=("时间", "原因", "下一步"),
                    narrow_headers=(("下一步", "下一步"),), title="日志"),
        filters=(Filter("log_level", "级别", options=options, value=level,
                        action="logs.filter",
                        hint="只改本页显示；日志文件不动。"),) if levels else (),
        # 审计 P2-4：同上——可点就不该再挂着"没有日志行"的理由
        actions=(copy_action("logs.copy", "当前筛选", enabled=bool(rows),
                             reason="" if rows else "没有日志行"),
                 Action("logs.open_dir", "打开日志目录")),
        unavailable=_missing(snapshot, ("logs",)),
        # 旧页脚许诺「级别筛选：all / debug / …」却**没有**任何筛选控件（走查原话：
        # 「页脚承诺的功能根本不存在」）。现在筛选是真的，页脚只说它真做了什么。
        notes=("筛选只改本页显示；日志文件本身一个字都不动。",),
    )


#: 数据域 → 构建器
_BUILDERS = {
    "overview": _overview, "bench": _bench, "models": _models, "gpu": _gpu,
    "tasks": _tasks, "receipts": _receipts, "earnings": _earnings, "agent": _agent,
    "token_plan": _token_plan, "access": _access, "yield": _yield, "account": _account,
    "logs": _logs,
}


def build_view(key: str, snapshot: Snapshot) -> View:
    """构建单个视图；未知 key 抛 ``ValueError``（拼错不静默给空页）。

    出口处统一过一遍 :func:`terminalize`（RC15-039 #11）：CLI 的 ``next_step`` 无论从哪个
    域来（access / bench / daemon…），上屏前都会带上「这条要在终端里跑」。
    """
    builder = _BUILDERS.get(str(key or ""))
    if builder is None:
        raise ValueError("未知视图：" + str(key))
    return _terminalize_tree(builder(snapshot))


def build_views(snapshot: Snapshot) -> dict[str, View]:
    """一次构建 13 个视图（顺序同 :data:`VIEWS`）。"""
    return {key: build_view(key, snapshot) for key in VIEW_KEYS}
