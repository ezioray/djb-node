# SPDX-License-Identifier: Apache-2.0
"""IA 骨架（0.3.5 · M1-T1）：导航分组 / 页面注册表的**数据结构**，不改 UI 外观。

设计源：``reports/CLIENT-UX-20261112/02-IA-TOKENPLAN.md`` §2 方案 A（共享前置）、
§4 兼容（视图 key 不变、``DJB_UI_IA=legacy`` 回旧顺序）、§5 量化验收；
结构以 **``changes/CR-20261208-CLIENT-NAV-VISUAL.md`` §3** 为准（owner 2026-12-08 批准 A/B/C）。

**本轮只落数据 + 纯函数**：:mod:`djb_node.desktop.views` 一个字节不动，
**接线状态（第三轮，已接）**：``app.py`` 的侧栏 / ``Ctrl+1…9`` / 窄窗下拉 / 页头眉标
全部由本模块驱动（``app.nav_plan`` / ``nav_order`` / ``nav_kicker`` / ``nav_combo_values``）；
``views.NAV_SECTIONS`` 只作为 **0.3.4 回滚基线**保留，回滚键是 ``DJB_UI_IA=legacy``。

A2 结构（CR-20261208 §3 逐行誊写：4 个分组 + 1 个独立置顶项）
=============================================================

    总览                ← 独立项（:data:`IA_PINNED`），不归组、置顶、不可折叠
    共享 SHARE          token_plan, agent, models, tasks
    收益 EARN           receipts, earnings, yield
    本机 MACHINE        access, bench, gpu, logs
    账户 ACCOUNT        account

13 项一个不加、一个不删、一个不改名；与 0.6.5（D17 五组）相比唯一的位置变化是
``agent`` 从「接入」组移到「共享」组第二位，``access`` 随「本机设置」并入本机组。

校验（:func:`violations`，全部可执行）：13 项恰好覆盖一次（含置顶项）、置顶项**不在**任何分组里
且排在最前、``token_plan`` 在前 5 项内、``gpu`` 不在前 5 项、``gpu`` 带 BETA 副标、
眉标**不含英文**（2026-11-23 R2.1 ⑤：侧栏与页头眉标全部中文化，英文残留 0 处）。

为什么 ``legacy`` 表也留在这里
==============================

§6「回滚」写明：运维可用 ``DJB_UI_IA=legacy`` 回旧顺序（代码保留旧表，仅排障用）。
把它落成本模块的一张数据表，才能在不改代码的前提下回滚——否则「回滚」只是文档上的字。
:data:`IA_SECTIONS_LEGACY` 与 0.3.4 的 ``views.NAV_SECTIONS`` 逐项一致，
``tests/test_desktop_ia_registry.py`` 会断言这一点（漂移即红）。

⚠️ **legacy 表只用于回滚，不参与合规判定**：``violations(IA_SECTIONS_LEGACY)`` 会返回
**十余条「不合规」**（11 条注册表 ``section`` 与旧分组表不一致 + ``token_plan`` 掉到第 8 项 +
分组顺序不是 A2 的四组 + GPU 在第 3 项），那是**故意的**——它就是 0.3.4 的原样，用来兜
「回滚到旧顺序」这条退路。合规口径只对 :data:`IA_SECTIONS_A2`（``violations()`` 默认参数）
生效，且必须为 0 条；下位复核看到 legacy 那一串不要当成 IA 实现有 bug。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence

__all__ = [
    "FOCUS_KEY", "IA_PINNED", "IA_SECTIONS_A2", "IA_SECTIONS_LEGACY", "IA_SECTIONS_SHARE",
    "IA_MODES", "LATIN_LETTERS", "MIN_GPU_INDEX", "SECTION_ORDER", "IaDecision", "PageSpec",
    "SectionSpec", "flat_keys", "has_english", "index_of", "nav_sections", "page",
    "pinned_keys", "resolve_ia", "section_for", "violations",
]

#: 首屏第一组、一屏可见的「共享 Token Plan」——产品主路径（§1 现状：它原来是第 8 项）
FOCUS_KEY = "token_plan"

#: GPU 不许进前 N 项（§5.3：首屏不出现 GPU 主 CTA）
MIN_GPU_INDEX = 5

#: 置顶独立项（CR-20261208 §3）：**不属于任何分组**，永远排在所有分组之前、不可折叠。
#: 它们参与 13 项覆盖计数与快捷键编号，但不出现在任何 :class:`SectionSpec` 里——
#: ``app.nav_plan`` 会为它单独生成一个 ``pinned=True`` 的渲染块（无分组头、无折叠）。
IA_PINNED: tuple[str, ...] = ("overview",)

#: 可选的 IA 模式：``share``（默认，A2 结构）/ ``legacy``（0.3.4 旧顺序，仅排障）
IA_MODES: tuple[str, ...] = ("share", "legacy")

#: 眉标里**不许**出现的拉丁字母（R2.1 ⑤：侧栏 / 页头眉标全中文，英文残留 0 处）。
#:
#: 只查 A–Z/a–z：数字、空格、``/``、``·`` 与中文照常允许（「组名 / 页名」两级结构不变）。
#: 刻意不用 ``re``：本模块要保持「只依赖 dataclasses/typing」的纯数据边界。
LATIN_LETTERS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz")


def has_english(text: object) -> bool:
    """眉标/微标里是否还有英文字母（数字与分隔符不算）。"""
    return any(ch in LATIN_LETTERS for ch in str(text or ""))


@dataclass(frozen=True)
class SectionSpec:
    """侧栏分组：一个使用场景 = 一段连续页面。"""

    key: str            # 组 key（英文小写，测试/样式用）
    title: str          # 中文组名（侧栏分组头主文案）
    micro: str          # 中文微标（2026-11-23 起不用拉丁；英文残留 0 处）
    keys: tuple[str, ...]   # 组成员，顺序即侧栏顺序
    #: 拉丁副标（CR-20261208 §4.3：8px/700，仅装饰）。**不参与** ``has_english`` 判定——
    #: 那条规则管的是眉标/微标，拉丁副标是设计稿 ``共享 SHARE`` 的第二段。默认空 = 不画。
    latin: str = ""
    #: 置顶独立项块（CR-20261208 §3）：不画分组头、不可折叠、组员不属于任何分组。
    #: 只有 :func:`pinned_keys` 返回的那种**渲染块**会带 ``True``，正式分组表里恒为 ``False``。
    pinned: bool = False


@dataclass(frozen=True)
class PageSpec:
    """页面注册表的一条：key 是**契约**（深链 / ``djb --view`` / 快捷键都用它）。"""

    key: str
    title: str              # 侧栏标题（中文）
    kicker: str             # 页头眉标的页名部分（中文；不再用拉丁）
    section: str            # 所属分组 key（与 :class:`SectionSpec.key` 对应）
    subtitle: str = ""      # 页头副标（如 GPU 的 BETA 说明）
    beta: bool = False      # 是否为滞后/BETA 能力（渲染层加徽标，并降主 CTA 权重）
    hidden: bool = False    # 不进侧栏（深链仍可达）


#: 侧栏分组序（CR-20261208 §3）：共享 / 收益 / 本机 / 账户（总览是置顶独立项，不在此表）。
SECTION_ORDER: tuple[str, ...] = ("share", "earn", "machine", "account")

#: A2 落地：**按模块**分四组，组内保留现有侧栏顺序；13 项不删不并、不改名。
#:
#: 记一次是**有意**的判断（CR-20261208 §3 给了组名与成员，顺序照抄原型 ``ui/v5/``）：
#:   共享 SHARE    token_plan, agent, models, tasks
#:                                        我能拿什么去共享（接入向导属于共享侧的第一步）
#:   收益 EARN     receipts, earnings, yield
#:                                        共享换回来多少钱（让路=不接单时的收益策略）
#:   本机 MACHINE  access, bench, gpu, logs
#:                                        这台机器的设置与排障（原「诊断」组 + 本机设置）
#:   账户 ACCOUNT  account                绑定与收款
#: 与 D17（2026-11-24 五组）相比：``connect`` 组消失（``agent`` → 共享第二位、
#: ``access`` → 本机组首位），``diag`` 改名 ``machine``（总览移出成为置顶项）。
#: 组 key 用 ``machine`` 而不是沿用 ``diag``：本机组已经吸收 ``access``，语义不再是「诊断」。
IA_SECTIONS_A2: tuple[SectionSpec, ...] = (
    SectionSpec("share", "共享", "共享", ("token_plan", "agent", "models", "tasks"), latin="SHARE"),
    SectionSpec("earn", "收益", "收益", ("receipts", "earnings", "yield"), latin="EARN"),
    SectionSpec("machine", "本机", "本机", ("access", "bench", "gpu", "logs"), latin="MACHINE"),
    SectionSpec("account", "账户", "账户", ("account",), latin="ACCOUNT"),
)

#: 兼容旧名：``IA_SECTIONS_SHARE`` 一直是「``DJB_UI_IA=share``（默认模式）生效的那张表」，
#: 与「共享组」重名纯属历史巧合。A2 起它就是 :data:`IA_SECTIONS_A2`（同一个对象）。
IA_SECTIONS_SHARE: tuple[SectionSpec, ...] = IA_SECTIONS_A2

#: 0.3.4 现状（回滚路径）：4 组，与 ``views.NAV_SECTIONS`` 逐项一致
IA_SECTIONS_LEGACY: tuple[SectionSpec, ...] = (
    SectionSpec("run", "运行", "运行", ("overview", "bench", "gpu", "models", "tasks")),
    SectionSpec("earn", "收益", "收益", ("receipts", "earnings", "token_plan")),
    SectionSpec("connect", "接入", "接入", ("agent", "access")),
    SectionSpec("system", "系统", "系统", ("yield", "account", "logs")),
)

#: 页面注册表：13 项一个不少、一个不并（§1 约束）。标题/眉标与 ``views`` 逐项相等，
#: 只有 ``section`` 随 CR-20261208 §3 的分组归属改（``agent``→share、``access/bench/gpu/logs``
#: →machine、``overview``→置顶项所以是**空串**）。
PAGES: dict[str, PageSpec] = {
    "token_plan": PageSpec("token_plan", "共享 Token Plan", "提供套餐", "share",
                           subtitle="接入 / 模型清单 / 逐模型底价 / 探针"),
    "models": PageSpec("models", "模型与探针", "模型与探针", "share"),
    "access": PageSpec("access", "本机设置", "本机设置", "machine",
                       subtitle="价格模式 / 节点凭证 / 配置文件（绑定与收款在「账户与安全」）"),
    #: 置顶独立项：不属于任何分组 ⇒ ``section=""``（violations 会钉住这一点）。
    "overview": PageSpec("overview", "总览", "总览", ""),
    "bench": PageSpec("bench", "性能基准", "性能基准", "machine"),
    "tasks": PageSpec("tasks", "任务队列", "任务队列", "share"),
    "receipts": PageSpec("receipts", "收据", "收据", "earn"),
    "earnings": PageSpec("earnings", "收益", "收益", "earn"),
    "agent": PageSpec("agent", "Agent 接入", "接入向导", "share"),
    "yield": PageSpec("yield", "暂停接单", "让路与节能", "earn"),
    "gpu": PageSpec("gpu", "GPU 共享", "显卡监控", "machine", beta=True,
                    subtitle="当前仅本机监控，共享能力后续开放"),
    "account": PageSpec("account", "账户与安全", "账户与安全", "account"),
    "logs": PageSpec("logs", "日志", "运行日志", "machine"),
}


# ── 取数据
def page(key: str) -> PageSpec:
    """按 key 取页面；未知 key 抛 KeyError（深链校验靠它，不猜、不返回 None）。"""
    name = str(key or "").strip()
    try:
        return PAGES[name]
    except KeyError:
        raise KeyError("未知视图 key：" + repr(key) + "（已知：" + " / ".join(PAGES) + "）") from None


def nav_sections(legacy: bool = False) -> tuple[SectionSpec, ...]:
    """当前生效的分组表。``legacy=True`` 回 0.3.4 旧顺序（§6 排障用）。"""
    return IA_SECTIONS_LEGACY if legacy else IA_SECTIONS_A2


def pinned_keys(sections: Sequence[SectionSpec] | None = None) -> tuple[str, ...]:
    """置顶独立项的 key（A2 才有；legacy 回滚没有置顶项）。

    判定按**表本身**做（与 :data:`IA_SECTIONS_A2` 相等才算），不引入第二份真值：
    回滚表/变异表天然拿到空元组，「旧顺序逐项等于 0.3.4」这条不变量就不会被置顶项破坏。
    """
    table = IA_SECTIONS_A2 if sections is None else tuple(sections)
    return IA_PINNED if table == IA_SECTIONS_A2 else ()


def flat_keys(sections: Sequence[SectionSpec] | None = None) -> tuple[str, ...]:
    """把分组表展平成侧栏顺序（与 ``Ctrl+1…9`` 的序号一致）。

    置顶项排在最前（``总览`` = ``Ctrl+1``），然后是各组成员——侧栏、快捷键、窄窗下拉
    三处共用这一条顺序。
    """
    table = IA_SECTIONS_A2 if sections is None else tuple(sections)
    return pinned_keys(table) + tuple(key for section in table for key in section.keys)


def index_of(key: str, sections: Sequence[SectionSpec] | None = None) -> int:
    """页面在侧栏里的序号；不在表里返回 ``-1``（调用方 decide，别在这里抛）。"""
    keys = flat_keys(sections)
    name = str(key or "").strip()
    return keys.index(name) if name in keys else -1


def section_for(key: str, sections: Sequence[SectionSpec] | None = None) -> SectionSpec | None:
    """页面所属分组（面包屑/组头用）；置顶项与不在表里的 key 都返回 None。"""
    name = str(key or "").strip()
    if not name or name in pinned_keys(sections):
        return None
    for section in (IA_SECTIONS_A2 if sections is None else sections):
        if getattr(section, "pinned", False):
            continue
        if name in section.keys:
            return section
    return None


def violations(sections: Sequence[SectionSpec] | None = None,
               pages: Mapping[str, PageSpec] | None = None,
               pinned: Sequence[str] | None = None) -> list[str]:
    """返回 IA 表的不变量违规（空列表 = 合格）。参数可注入 ⇒ 变异测试能证明它不是空转。

    ``pinned`` 默认按表推导（:func:`pinned_keys`）；变异测试可以显式塞一份置顶表进来，
    证明「置顶项必须在最前、且不许同时挂在分组里」这两条不是空转。
    """
    table = IA_SECTIONS_A2 if sections is None else sections
    registry = PAGES if pages is None else pages
    head = pinned_keys(table) if pinned is None else tuple(pinned)
    problems: list[str] = []
    expected = set(registry)

    # 0) 置顶独立项（CR-20261208 §3）：注册过、不许同时挂在分组里、且必须排在最前
    for key in head:
        if key not in registry:
            problems.append(f"置顶项 {key} 不在页面注册表里")
        if str(getattr(registry.get(key), "section", "") or ""):
            problems.append(f"置顶项 {key} 声明了分组 {registry[key].section!r}（应留空）")
    for section in table:
        if getattr(section, "pinned", False):
            problems.append(f"分组表里出现了置顶块 {section.key!r}（置顶项只由 app.nav_plan 生成）")
        for key in section.keys:
            if key in head:
                problems.append(f"置顶项 {key} 同时出现在分组 {section.key} 里")

    # 1) 13 项恰好覆盖一次、无重复、无空组
    seen: list[str] = []
    for section in table:
        if not section.keys:
            problems.append(f"分组 {section.key} 是空组")
        if has_english(section.micro):
            problems.append(f"分组 {section.key} 的微标还有英文：{section.micro!r}")
        for key in section.keys:
            if key not in registry:
                problems.append(f"分组 {section.key} 含未注册页面 {key}")
            seen.append(key)
    all_keys = list(head) + seen
    duplicates = sorted({key for key in all_keys if all_keys.count(key) > 1})
    if duplicates:
        problems.append("页面重复出现：" + " / ".join(duplicates))
    mounted = set(head) | set(seen)
    missing = sorted(expected - mounted)
    if missing:
        problems.append("页面未挂载：" + " / ".join(missing))
    extra = sorted(mounted - expected)
    if extra:
        problems.append("表里有注册表外的页面：" + " / ".join(extra))
    # 置顶项必须真的在最上面（否则「置顶」只是文档上的字）
    order = flat_keys(table)
    if head and order and order[0] not in head:
        problems.append("侧栏第 1 项是 " + order[0] + "，置顶项 " + " / ".join(head) + " 应排在最前")

    # 2) 页面注册表的 section 反指必须与分组表一致（置顶项已由 0) 单独判定）
    for key, spec in registry.items():
        if has_english(spec.kicker):
            problems.append(f"{key}: 眉标还有英文：{spec.kicker!r}")
        owner = section_for(key, table)
        if owner is None:
            continue
        if spec.section != owner.key:
            problems.append(f"{key}: 注册表 section={spec.section} 与分组表 {owner.key} 不一致")

    # 3) 产品主路径：token_plan **一屏可见**（前 5 项，含置顶项在内的真实侧栏序号）。
    #    CR-20261208 把总览置顶、agent 挪进共享组第二位之后，token_plan 是第 2 项；
    #    这里钉的是「一屏可见」，不钉死某个组的名字（组名由 owner 裁决改过两轮）。
    focus = index_of(FOCUS_KEY, table)
    if focus == -1:
        problems.append("共享 Token Plan 不在侧栏里")
    elif focus >= MIN_GPU_INDEX:
        problems.append(f"token_plan 在侧栏第 {focus + 1} 项（要求前 {MIN_GPU_INDEX} 项内一屏可见）")
    # 3b) CR-20261208：四组、且顺序为 共享 / 收益 / 本机 / 账户（总览是置顶独立项）
    keys_order = tuple(section.key for section in table)
    if keys_order != SECTION_ORDER:
        problems.append("分组顺序是 " + " / ".join(keys_order)
                        + "，应为 " + " / ".join(SECTION_ORDER))

    # 4) GPU 降级：不在前 5 项、并且带 BETA 标记
    gpu = index_of("gpu", table)
    if gpu != -1 and gpu < MIN_GPU_INDEX:
        problems.append(f"GPU 在侧栏第 {gpu + 1} 项（要求 ≥ 第 {MIN_GPU_INDEX + 1} 项）")
    gpu_spec = registry.get("gpu")
    if gpu_spec is not None:
        if not gpu_spec.beta:
            problems.append("gpu 页没有标 BETA（§5.3 要求首屏不出现 GPU 主 CTA）")
        if not gpu_spec.subtitle:
            problems.append("gpu 页缺 BETA 副标文案")

    # 5) 回滚路径也必须是完整的 13 项
    legacy_problems = _coverage_problems(IA_SECTIONS_LEGACY, expected)
    problems.extend("legacy: " + item for item in legacy_problems)

    return problems


def _coverage_problems(sections: Sequence[SectionSpec], expected: set[str]) -> list[str]:
    keys = [key for section in sections for key in section.keys]
    problems: list[str] = []
    if sorted(keys) != sorted(expected):
        problems.append("分组表未恰好覆盖 13 个页面")
    if len(keys) != len(set(keys)):
        problems.append("分组表有重复页面")
    return problems


@dataclass(frozen=True)
class IaDecision:
    """``DJB_UI_IA`` 的裁决：``mode`` ∈ :data:`IA_MODES`，``raw`` 是原始值（留证）。"""

    mode: str
    raw: str | None
    sections: tuple[SectionSpec, ...]
    ignored: bool = False


def resolve_ia(raw: object = None) -> IaDecision:
    """按 ``DJB_UI_IA`` 选表：``legacy`` → 旧顺序；其它/未设 → A2（CR-20261208 结构）。

    未识别的值**不静默当默认**：回 ``ignored=True``，由调用方在诊断里说一句
    「DJB_UI_IA=xxx 未识别，已按 share 生效」。
    """
    if raw is None:
        return IaDecision("share", None, IA_SECTIONS_SHARE)
    text = str(raw).strip().lower()
    if not text:
        return IaDecision("share", str(raw), IA_SECTIONS_SHARE, ignored=True)
    if text in IA_MODES:
        return IaDecision(text, str(raw), nav_sections(legacy=text == "legacy"))
    return IaDecision("share", str(raw), IA_SECTIONS_SHARE, ignored=True)