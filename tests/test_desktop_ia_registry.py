# SPDX-License-Identifier: Apache-2.0
"""IA 骨架的可执行裁决（0.3.5 · M1-T1 → CR-20261208 A2 结构）。

结构以 ``changes/CR-20261208-CLIENT-NAV-VISUAL.md`` §3（owner 2026-12-08 批准 A/B/C）为准：
**4 个分组 + 1 个独立置顶项（总览）**，13 项一个不删不并。

两条边界必须同时成立，因此本文件有两组互相牵制的断言：

* **新表合格**：A2 表满足全部 IA 不变量（``violations() == []``）；
* **旧表未动**：``views.NAV_SECTIONS`` 仍是 0.3.4 的 4 组 ⇒ ``DJB_UI_IA=legacy`` 能原样回滚。
  改了结构而旧表跟着变，回滚就是假的，所以这里钉死旧表。
"""
from __future__ import annotations

import ast
import inspect

import pytest

from djb_node.desktop import ia
from djb_node.desktop import views


# ────────────────────────────────────────────────────────────── 不变量
def test_invariants_have_no_violation():
    assert ia.violations() == []


def test_thirteen_pages_are_mounted_exactly_once():
    """§1 约束：13 项不删不并。"""
    keys = ia.flat_keys()
    assert len(keys) == 13
    assert sorted(keys) == sorted(views.VIEW_KEYS)
    assert len(set(keys)) == 13


def test_token_plan_is_one_screen_away():
    """CR-20261208 §3：总览置顶后 token_plan 是**第 2 项**（一屏内、紧跟在总览后面）。"""
    assert ia.index_of(ia.FOCUS_KEY) == 1
    assert ia.index_of(ia.FOCUS_KEY) < ia.MIN_GPU_INDEX
    share = ia.section_for("token_plan")
    assert (share.key, share.title) == ("share", "共享")
    assert share.keys[0] == ia.FOCUS_KEY


def test_overview_is_pinned_above_every_group():
    """CR-20261208 §3：「总览」是独立项——置顶、不归组、不参与折叠。

    「不属于任何分组」这件事必须**同时**在两个方向上成立：它不在任何 SectionSpec 的 keys 里，
    且 ``section_for`` 对它返回 None（否则页头眉标会凭空多出一个「诊断 /」前缀）。
    """
    pinned = ia.pinned_keys()
    assert pinned == ("overview",)
    assert ia.flat_keys()[0] == "overview"
    assert all("overview" not in section.keys for section in ia.IA_SECTIONS_A2)
    assert ia.section_for("overview") is None
    assert ia.page("overview").section == ""


def test_share_group_leads_and_agent_sits_second():
    """CR-20261208 §3：组序 共享 / 收益 / 本机 / 账户；``agent`` 移到共享组第 2 位。

    与 D17 的差别只有这一处位置变化（D17 里 agent 在「接入」组首项），
    所以「agent 在 token_plan 之后、且同属共享组」就是这条裁决的可执行形态。
    """
    assert [section.key for section in ia.IA_SECTIONS_A2][0] == "share"
    assert ia.index_of("agent") == 2
    assert ia.section_for("agent").key == "share"
    assert ia.index_of("agent") > ia.index_of("token_plan")
    # access 随「本机设置」并入本机组首位（原「接入」组已解散）
    assert ia.section_for("access").key == "machine"
    assert ia.index_of("access") == 8


def test_gpu_left_the_primary_path():
    """§1/§5.3：GPU 不在前 5 项（首屏不出现 GPU 主 CTA）；A2 落在「本机」组第 3 位。"""
    index = ia.index_of("gpu")
    assert ia.MIN_GPU_INDEX == 5
    assert index > ia.MIN_GPU_INDEX
    # 本机组 = 本机设置 / 性能基准 / GPU 监控 / 日志 ⇒ GPU 是组内第 3 项、全表第 11 项
    assert ia.section_for("gpu").keys[2] == "gpu"
    assert index == 10
    assert ia.section_for("gpu").key == "machine"


def test_gpu_is_beta_with_a_subtitle():
    gpu = ia.page("gpu")
    assert gpu.beta is True
    assert gpu.subtitle
    assert gpu.title == "GPU 共享"
    assert "本机监控" in gpu.subtitle


def test_four_groups_plus_a_pinned_item():
    """CR-20261208 §3：4 个分组 + 1 个独立项，顺序 共享 / 收益 / 本机 / 账户。"""
    assert [section.key for section in ia.IA_SECTIONS_A2] == [
        "share", "earn", "machine", "account",
    ]
    assert ia.SECTION_ORDER == ("share", "earn", "machine", "account")
    # 2026-11-23 R2.1 ⑤：眉标中文化（英文残留 0 处），组名与微标同词
    assert [section.micro for section in ia.IA_SECTIONS_A2] == [
        "共享", "收益", "本机", "账户",
    ]
    # §4.3 的拉丁副标（8px/700 装饰位）：只做视觉分层，不参与 has_english
    assert [section.latin for section in ia.IA_SECTIONS_A2] == [
        "SHARE", "EARN", "MACHINE", "ACCOUNT",
    ]
    # 13 项一个不少：置顶项 + 4 组，组内顺序即侧栏顺序
    assert ia.flat_keys() == (
        "overview",
        "token_plan", "agent", "models", "tasks",
        "receipts", "earnings", "yield",
        "access", "bench", "gpu", "logs",
        "account",
    )


def test_pinned_keys_are_empty_for_the_rollback_and_mutation_tables():
    """置顶项只属于 A2 表：回滚表/变异表派生出来必须是空的（否则旧顺序不再等于 0.3.4）。"""
    assert ia.pinned_keys(ia.IA_SECTIONS_LEGACY) == ()
    assert ia.pinned_keys(()) == ()
    assert ia.flat_keys(ia.IA_SECTIONS_LEGACY)[0] == "overview"     # 旧表里总览也在最前
    assert ia.flat_keys(ia.IA_SECTIONS_LEGACY)[2] == "gpu"          # 但旧顺序不变


# ────────────────────────────────────────────────────────────── 校验器不是空转
@pytest.mark.parametrize(
    ("table", "expected"),
    [
        # GPU 抢回主路径第 1 项
        ((ia.SectionSpec("run", "运行", "RUN", ("gpu", "overview", "bench", "models", "tasks")),
          ia.SectionSpec("earn", "收益", "EARN", ("receipts", "earnings", "token_plan")),
          ia.SectionSpec("connect", "接入", "CONNECT", ("agent", "access")),
          ia.SectionSpec("system", "系统", "SYSTEM", ("yield", "account", "logs"))),
         "GPU 在侧栏第 1 项"),
        # token_plan 掉到 access 之后
        ((ia.SectionSpec("share", "共享", "SHARE", ("models", "access", "token_plan")),
          ia.SectionSpec("run", "运行", "RUN", ("overview", "bench", "tasks")),
          ia.SectionSpec("earn", "收益", "EARN", ("receipts", "earnings")),
          ia.SectionSpec("connect", "接入", "CONNECT", ("agent",)),
          ia.SectionSpec("system", "系统", "SYSTEM", ("yield", "gpu", "account", "logs"))),
         "分组顺序是"),
        # token_plan 被挤出前 5 项（一屏看不见）
        ((ia.SectionSpec("connect", "接入", "接入", ("agent", "access")),
          ia.SectionSpec("share", "共享", "共享", ("models",)),
          ia.SectionSpec("earn", "收益", "收益", ("receipts", "earnings")),
          ia.SectionSpec("account", "账户", "账户", ("yield", "account")),
          ia.SectionSpec("diag", "诊断", "诊断",
                         ("overview", "bench", "tasks", "gpu", "logs", "token_plan"))),
         "token_plan 在侧栏第"),
        # 重复挂载
        ((ia.SectionSpec("share", "共享", "SHARE", ("token_plan", "models", "access")),
          ia.SectionSpec("run", "运行", "RUN", ("overview", "bench", "tasks", "tasks")),
          ia.SectionSpec("earn", "收益", "EARN", ("receipts", "earnings")),
          ia.SectionSpec("connect", "接入", "CONNECT", ("agent",)),
          ia.SectionSpec("system", "系统", "SYSTEM", ("yield", "gpu", "account", "logs"))),
         "页面重复出现"),
        # 漏挂一页
        ((ia.SectionSpec("share", "共享", "SHARE", ("token_plan", "models", "access")),
          ia.SectionSpec("run", "运行", "RUN", ("overview", "bench", "tasks")),
          ia.SectionSpec("earn", "收益", "EARN", ("receipts", "earnings")),
          ia.SectionSpec("connect", "接入", "CONNECT", ("agent",)),
          ia.SectionSpec("system", "系统", "SYSTEM", ("yield", "gpu", "account"))),
         "页面未挂载：logs"),
        # 空组 + 非 ASCII 微标
        ((ia.SectionSpec("share", "共享", "SHARE", ("token_plan", "models", "access")),
          ia.SectionSpec("run", "运行", "运行中", ("overview", "bench", "tasks")),
          ia.SectionSpec("earn", "收益", "EARN", ("receipts", "earnings")),
          ia.SectionSpec("connect", "接入", "CONNECT", ("agent",)),
          ia.SectionSpec("system", "系统", "SYSTEM", ("yield", "gpu", "account", "logs")),
          ia.SectionSpec("extra", "多余", "EXTRA", ())),
         "空组"),
    ],
)
def test_validator_catches_mutations(table, expected):
    """变异测试：把设计违规塞回去，校验器必须**指名**报出来（否则它是空转的）。"""
    problems = ia.violations(table)
    assert problems, "违规表却报告合格"
    assert any(expected in problem for problem in problems), problems


def test_validator_catches_a_pinned_item_that_is_also_grouped():
    """置顶项不许两头挂：塞回分组里必须被指名（否则「独立项」只是文档上的字）。"""
    broken = tuple(
        ia.SectionSpec(part.key, part.title, part.micro, part.keys + ("overview",),
                       latin=part.latin) if part.key == "machine" else part
        for part in ia.IA_SECTIONS_A2)
    problems = ia.violations(broken, pinned=("overview",))
    assert any("同时出现在分组" in problem for problem in problems), problems
    assert any("应排在最前" in problem for problem in problems), problems


def test_validator_rejects_a_pinned_block_inside_the_group_table():
    """``pinned=True`` 的渲染块只许 ``app.nav_plan`` 临时造，不许混进正式分组表。"""
    broken = ia.IA_SECTIONS_A2 + (
        ia.SectionSpec("", "", "", ("overview",), pinned=True),
    )
    problems = ia.violations(broken, pinned=("overview",))
    assert any("置顶块" in problem for problem in problems), problems


def test_validator_catches_a_page_registered_in_the_wrong_section():
    pages = dict(ia.PAGES)
    pages["gpu"] = ia.PageSpec("gpu", "GPU 共享", "显卡监控", "share", beta=True,
                               subtitle="当前仅本机监控，共享能力后续开放")
    assert any("不一致" in problem for problem in ia.violations(pages=pages))


# ────────────────────────────────────────────────────────────── 与现有视图层一致
def test_titles_and_kickers_match_the_view_layer():
    """页面注册表不许和 ``views`` 漂移：标题/眉标/13 个 key 逐项相等。"""
    assert tuple(ia.PAGES) != () and sorted(ia.PAGES) == sorted(views.VIEW_TITLES)
    for key, spec in ia.PAGES.items():
        assert spec.title == views.VIEW_TITLES[key], key
        assert spec.kicker == views.PAGE_MICROS[key], key


def test_legacy_table_equals_the_0_3_4_navigation():
    """回滚路径：``DJB_UI_IA=legacy`` 必须逐字还原 0.3.4 的 ``NAV_SECTIONS``。"""
    assert len(ia.IA_SECTIONS_LEGACY) == len(views.NAV_SECTIONS) == 4
    for legacy, current in zip(ia.IA_SECTIONS_LEGACY, views.NAV_SECTIONS):
        assert (legacy.key, legacy.title, legacy.micro, legacy.keys) == (
            current.key, current.title, current.micro, current.keys)


def test_ui_appearance_is_untouched_this_slice():
    """本轮只落数据结构：侧栏仍是 4 组、GPU 仍在第 3 项（接线前不许改外观）。"""
    assert len(views.NAV_SECTIONS) == 4
    assert views.VIEW_KEYS.index("gpu") == 2
    assert views.VIEW_KEYS.index("token_plan") == 7


# ────────────────────────────────────────────────────────────── 取数据 / 模式解析
def test_page_lookup_raises_on_unknown_key():
    with pytest.raises(KeyError) as caught:
        ia.page("dashboard")
    assert "dashboard" in str(caught.value)


def test_index_of_and_section_for_are_total_functions():
    assert ia.index_of("nope") == -1
    assert ia.section_for("nope") is None
    assert ia.section_for("token_plan").key == "share"
    assert ia.index_of("logs") == 11
    assert ia.index_of("account") == 12          # 末项仍是账户与安全


def test_resolve_ia_defaults_to_share_and_honours_legacy():
    """§6：``DJB_UI_IA=legacy`` 回旧顺序（代码保留旧表）。"""
    default = ia.resolve_ia()
    assert (default.mode, default.raw, default.ignored) == ("share", None, False)
    assert default.sections == ia.IA_SECTIONS_SHARE

    legacy = ia.resolve_ia("legacy")
    assert legacy.mode == "legacy" and legacy.sections == ia.IA_SECTIONS_LEGACY
    assert ia.flat_keys(legacy.sections)[2] == "gpu"        # 旧顺序里 GPU 仍第 3

    assert ia.resolve_ia("  LEGACY ").mode == "legacy"
    assert ia.resolve_ia("share").mode == "share"


def test_unrecognised_ia_mode_is_reported_not_silently_swallowed():
    """未知值不静默当默认：回 share 生效，但 ``ignored=True`` 让诊断能说一句。"""
    for raw in ("", "v2", "经典"):
        decision = ia.resolve_ia(raw)
        assert decision.mode == "share"
        assert decision.ignored is True
        assert decision.raw == raw


def test_ia_module_is_pure_python_without_tk():
    tree = ast.parse(inspect.getsource(ia))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert "tkinter" not in imported
    assert "os" not in imported            # env 由调用方注入，便于回放
    assert imported <= {"__future__", "dataclasses", "typing"}
