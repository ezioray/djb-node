# SPDX-License-Identifier: Apache-2.0
"""CR-20261208-CLIENT-AGENT-A2-PROMPT 回流 0.7.8：Agent 接入页「看得懂 + 有提示词 + 可复制 + 没有假按钮」。

背景：CR-20261208 在 0.6.5 线已开发（537ce6a/f2ff29f），0.7.0 换 V5 导航时漏带 →
CHG-20261219-02 §18.3 决定 0.7.8 按 0.7.7 结构原样移植（不 merge 整包、不重设计）。
本文件把「补上了没有」写成**可断言的字**（全部 GUI-free：只读投影层与控制器类的方法面，
不建窗口、不联网、不写用户目录）：

* **说明段**：页头（``View.subtitle``）要说清「这一页把调用权交给 Agent 侧」+ ① / ② 方向；
* **三步入门**：① 填上游地址 → ② 把提示词给 Agent → ③ Agent 起转发口并写清单；
* **五字段**：提示词里五个字段名一个不少，清单路径是 ``~/.djb/a2.json``；
* **零凭据**：提示词不含任何疑似真实凭据（``sk-`` / ``djb_sc_`` / ``Bearer`` / 长 hex）；
* **没有假按钮**：每个动作都有 ``_act_*`` 处理器（或有 ``nav`` 目标），置灰必须写原因；
  ``agent.copy_prompt`` 有处理器 ``_act_agent_copy_prompt`` 且返回整段提示词（effect=copy）。
* **0.7.7 的 F-05 不回归**：空地址是 placeholder 不是字段值。
"""
from __future__ import annotations

import re

import pytest

from djb_node.desktop import datasource as ds
from djb_node.desktop import views as vw
from djb_node.desktop.app import demo_snapshot
from djb_node.desktop.controller import DesktopController
from djb_node.desktop.datasource import FakeDataSource

#: 票面 §4 的五字段回执契约，缺一不可
FIVE_FIELDS = ("endpoint", "model", "credential_ref", "concurrency_limit", "receipt_sample")

#: 疑似**真实凭据**的形态（命中即失败）：提示词里只许出现占位符、路径、环境变量名。
CREDENTIAL_PATTERNS = (
    ("sk- 前缀", r"sk-"),
    ("scoped token 带正文", r"djb_sc_[0-9A-Za-z]"),
    ("API key 带正文", r"djb_sk_[0-9A-Za-z]"),
    ("节点密钥带正文", r"djb_ns_[0-9A-Za-z]"),
    ("32 位以上 hex", r"\b[0-9a-fA-F]{32,}\b"),
    ("Bearer 后跟长串", r"Bearer\s+\S{16,}"),
    ("AWS 风格 key", r"AKIA[0-9A-Z]{12,}"),
    ("PEM 私钥头", r"-----BEGIN"),
)


def _agent_view(snapshot=None) -> vw.View:
    return vw.build_view("agent", snapshot if snapshot is not None else demo_snapshot())


def _agent_actions(view: vw.View) -> list[vw.Action]:
    actions: list[vw.Action] = list(view.actions)
    if view.hero is not None:
        actions.extend(view.hero.actions)
    for rail in view.rail:
        actions.extend(rail.actions)
    for table in (((view.table,) + view.tables) if view.table is not None else view.tables):
        if getattr(table, "activate", ""):
            actions.append(vw.Action(table.activate, "激活行"))
    return actions


# ── 1. 功能说明：客户第一眼要知道「这一页干什么」
def test_page_header_explains_what_this_page_does():
    view = _agent_view()
    subtitle = str(view.subtitle or "")
    assert "Agent 侧" in subtitle, subtitle
    assert "凭据" in subtitle, subtitle
    assert "① 客户端 → Agent 上行" in subtitle, subtitle
    assert "② Agent → TokenBank 下行" in subtitle, subtitle


def test_notes_give_the_three_step_onboarding_and_the_three_boundaries():
    notes = " ".join(_agent_view().notes)
    assert "三步入门" in notes
    assert "① 在上面填上游请求地址" in notes
    assert "② 把下面这段 A2 提示词" in notes
    assert "③" in notes and "起好" in notes
    assert "三条边界" in notes
    assert "127.0.0.1" in notes
    assert "凭据不出你的设备" in notes


# ── 2. 五字段：票面 §4 的结构必须一个不少
@pytest.mark.parametrize("name", FIVE_FIELDS)
def test_prompt_requires_each_receipt_field(name):
    assert name in vw.A2_PROMPT, "提示词没要求 " + name
    assert name in _agent_view().plain_text(), "页面上看不到 " + name


def test_prompt_names_the_preferred_manifest_path():
    assert vw.A2_MANIFEST_PATH == "~/.djb/a2.json"
    assert vw.A2_MANIFEST_PATH in vw.A2_PROMPT
    assert vw.A2_MANIFEST_PATH in " ".join(_agent_view().notes)


def test_prompt_points_at_localhost_only():
    assert "127.0.0.1:8791" in vw.A2_PROMPT
    assert "禁止 0.0.0.0" in vw.A2_PROMPT
    assert "A2_READY" in vw.A2_PROMPT
    assert "A2_FAILED" in vw.A2_PROMPT
    assert "A2_UNSUPPORTED" in vw.A2_PROMPT


# ── 3. 凭据红线：提示词里 0 处疑似真实凭据
@pytest.mark.parametrize("label,pattern", CREDENTIAL_PATTERNS)
def test_prompt_contains_no_credential_like_text(label, pattern):
    for field, text in (("A2_PROMPT", vw.A2_PROMPT),
                        ("A2_ROLE", vw.A2_ROLE),
                        ("A2_STEPS", vw.A2_STEPS),
                        ("A2_BOUNDARY", vw.A2_BOUNDARY),
                        ("A2_RECEIPT_NOTE", vw.A2_RECEIPT_NOTE)):
        hit = re.search(pattern, text)
        assert hit is None, f"{field} 命中「{label}」：{hit.group(0) if hit else ''!r}"


def test_credential_ref_is_a_reference_never_a_secret():
    assert "env:你的变量名" in vw.A2_PROMPT
    assert "绝不写明文" in vw.A2_PROMPT
    assert "绝不写明文" in vw.A2_RECEIPT_NOTE


# ── 4. 没有假按钮：动作必须接得到处理器，置灰必须写原因
def test_every_action_on_the_agent_page_has_a_controller_handler():
    controller = DesktopController(FakeDataSource(dict(demo_snapshot().sections), source="test"))
    unwired: list[str] = []
    for action in _agent_actions(_agent_view()):
        if action.nav:
            assert action.nav in vw.VIEW_KEYS, "nav 目标不是合法视图：" + action.nav
            continue
        handler = getattr(controller, "_act_" + action.key.replace(".", "_"), None)
        if not callable(handler):
            unwired.append(action.key + "（" + action.label + "）")
    assert not unwired, "这些动作没有接线（点了只回「未接线动作」）：" + " / ".join(unwired)


def test_greyed_actions_on_the_agent_page_explain_why():
    missing = [action.key + "（" + action.label + "）"
               for action in _agent_actions(_agent_view())
               if not action.enabled and not str(action.reason or "").strip()]
    assert not missing, "置灰但没有原因：" + " / ".join(missing)


def test_copy_prompt_action_copies_the_whole_prompt_verbatim():
    """``agent.copy_prompt`` → ``_act_agent_copy_prompt`` 返回整段提示词（effect=copy）。"""
    view = _agent_view()
    action = next(a for a in view.actions if a.key == "agent.copy_prompt")
    assert action.enabled, action.reason
    controller = DesktopController(FakeDataSource(dict(demo_snapshot().sections), source="test"))
    result = controller.action("agent.copy_prompt")
    assert result.ok, result.message
    assert result.effect == "copy"
    assert result.payload == vw.A2_PROMPT
    assert str(len(vw.A2_PROMPT.splitlines())) in result.message
    # 提示词不是靠按钮兜着的：它整段在页面上（--export-text / 证据层都取得到）
    assert vw.A2_PROMPT in view.plain_text()


# ── 5. 数据没到时也要看得到说明与提示词（空态不假成功）
def test_prompt_and_explanation_survive_an_unavailable_agent_section():
    snapshot = ds.Snapshot({name: ds.Unavailable("测试：数据源未接线") for name in ds.SECTIONS})
    view = vw.build_view("agent", snapshot)
    assert view.unavailable, "数据不可用必须照实报，不许静默"
    text = view.plain_text()
    assert vw.A2_PROMPT in text
    assert "三步入门" in text
    assert vw.A2_PROMPT_LEAD in text


# ── 6. 既有能力不塌：这一页还是那 4 个字段 + 1 颗主按钮 + F-05 占位
def test_existing_fields_and_the_single_primary_action_are_kept():
    view = _agent_view()
    assert [field.key for field in view.fields] == [
        "openai_base_url", "anthropic_base_url", "agent_downlink_url", "scoped_token"]
    primaries = [action.key for action in view.actions if action.primary]
    assert primaries == ["agent.save"]


def test_empty_agent_urls_still_use_placeholder_not_value():
    """F-05（0.7.6/0.7.7 修复）不回归：空地址是 placeholder，不是字段值。"""
    empty = ds.Snapshot({"agent": {"upstream": {"openai": "", "anthropic": ""},
                                   "downlink": {"url": "", "token": "—"}, "note": ""}})
    fields = {field.key: field for field in vw.build_view("agent", empty).fields}
    for key in ("openai_base_url", "anthropic_base_url"):
        assert fields[key].value == ""
        assert fields[key].placeholder == "未设置"


# ── 7. CR §3 的三处实际取值 + 第 2 步 /v1/messages + A2_READY 的 mode=A|B（rev-node P2）
def test_prompt_carries_the_concrete_defaults_and_an_anthropic_messages_endpoint():
    text = vw.A2_PROMPT
    assert "127.0.0.1:8791" in text                       # PORT = 8791（CR §3 默认）
    assert "并发上限：2" in text                          # CONCURRENCY = 2
    assert "并发超过 2 就返回 429" in text
    assert "POST /v1/messages" in text and "Anthropic 形状" in text
    # A2_READY 回执块必须带 mode=A|B
    block = text.split("A2_READY", 1)[1]
    assert "mode=A|B" in block


def test_prompt_fills_the_model_from_the_token_plan_model_list():
    snapshot = demo_snapshot()
    sections = dict(snapshot.sections)
    plan = dict(sections.get("token_plan") or {})
    plan["models"] = [{"model": "claude-sonnet-4", "upstream_id": "up_1"},
                      {"model": "gpt-5.2", "upstream_id": "up_1"}]
    sections["token_plan"] = plan
    text = vw.agent_prompt_for(ds.Snapshot(sections))
    assert "对外模型标识：claude-sonnet-4" in text
    assert "model=claude-sonnet-4" in text
    assert vw.A2_MODEL_FALLBACK not in text               # 有实际模型就不留占位
    view = vw.build_view("agent", ds.Snapshot(sections))
    assert "对外模型标识：claude-sonnet-4" in view.plain_text()


def test_prompt_keeps_a_replaceable_placeholder_when_there_is_no_model():
    assert "对外模型标识：" + vw.A2_MODEL_FALLBACK in vw.A2_PROMPT
    assert "model=" + vw.A2_MODEL_FALLBACK in vw.A2_PROMPT
    assert "可替换" in vw.A2_MODEL_FALLBACK


def test_copy_prompt_uses_the_same_actual_model_as_the_page():
    sections = dict(demo_snapshot().sections)
    plan = dict(sections.get("token_plan") or {})
    plan["models"] = [{"model": "claude-sonnet-4", "upstream_id": "up_1"}]
    sections["token_plan"] = plan
    controller = DesktopController(FakeDataSource(sections, source="test"))
    result = controller.action("agent.copy_prompt")
    assert result.ok and result.payload == vw.agent_prompt_for(controller.snapshot)
    assert "model=claude-sonnet-4" in result.payload
