# SPDX-License-Identifier: Apache-2.0
"""0.7.8 / #4（CHG-20261219-02 §17.4 / 图 03 + 图 04）：Token Plan 向导 v2 改版。

覆盖：
* 顶部步骤 tab（``View.steps``，当前步高亮）+ 每屏标题「第 N 步 · 标题」（``View.heading``），
  取代旧「操作指引」大标题 + ``wizard_step`` 字段 + 底部「步骤导航」按钮组；
* 第 2 步：密钥行内「测试联通性」4 态（未测 / 测试中 / 成功 / 失败）；改字段 → 自动回「未测」；
* 第 4 步：模型清单一屏（模型/状态/未命中/命中/输出）+ 行内「设置三价 / 停止共享」；
  「按照推荐价格（全部）」；删旧「保存本页三价 / 编辑三价（弹窗）/ 填入建议价」；
* 新动作：``token_plan.apply_suggested_all`` / ``token_plan.stop_share`` /
  ``token_plan.remove_upstream`` / ``token_plan.goto_step_4`` / ``token_plan.test_connectivity_inline``。
"""
from __future__ import annotations

import pytest

from djb_node import bids as bids_mod
from djb_node import facts
from djb_node.desktop.app import demo_snapshot
from djb_node.desktop import views as vw
from djb_node.desktop.controller import DesktopController
from djb_node.desktop.datasource import FakeDataSource, Snapshot


class _Store:
    def __init__(self) -> None:
        self.kv: dict[str, object] = {}

    def get_kv(self, key, default=None):
        return self.kv.get(key, default)

    def set_kv(self, key, value):
        self.kv[key] = value


def _snapshot(*, step: int = 4, bound: bool = True, **over):
    base = demo_snapshot()
    sections = dict(base.sections)
    plan = dict(sections["token_plan"])
    plan.update({
        "ui_v2": True, "step": step, "step_explicit": True, "confirm_open": False,
        "upstreams": [{"id": "up_1", "access_type": "A1", "state": "verified",
                       "enabled": True, "model_count": 2, "verified_models": 1,
                       "max_qps": 1.0, "last_probe_at": "2026-12-18T10:00:00Z"}],
        "models": [
            {"model": "claude-opus-5", "upstream_id": "up_1", "canonical": "claude-opus-5",
             "enabled": True, "announceable": True},
            {"model": "gpt-5.2", "upstream_id": "up_1", "canonical": "gpt-5.2",
             "enabled": True, "announceable": True},
        ],
        "bids": {"rows": {"claude-opus-5": {"min_price": "2"}},
                 "vectors": {"claude-opus-5": {"price_in_cache_miss": "0.5",
                                               "price_in_cache_hit": "0.15",
                                               "price_out": "2"}},
                 "cloud": {"state": "ok", "models": [{
                     "model": "gpt-5.2", "input_minor_per_million": 150,
                     "output_minor_per_million": 600}]},
                 "report_blocker": "", "preview": {"models": []}},
        "protocol": facts.DEFAULT_UPSTREAM_PROTOCOL,
        "base_url": "https://api.example.com/v1", "secret_seen": "已保存",
        "auto_report": {"enabled": False, "text": "未开启"},
    })
    plan.update(over)
    sections["token_plan"] = plan
    access = dict(sections.get("access") or {})
    access["binding"] = {"state": "bound" if bound else "unbound"}
    access["config"] = {"node_id": "node-7c31"}
    sections["access"] = access
    return Snapshot(sections)


# ───────────────────────────────────────────────── 顶部 tab + 每屏标题
def test_step_tabs_live_at_the_top_and_highlight_the_current_step():
    view = vw.build_view("token_plan", _snapshot(step=2))
    assert [step.label for step in view.steps] == [
        "① 绑定电脑", "② 连接模型服务", "③ 展示全部模型", "④ 逐模型设置价格", "⑤ 开始共享"]
    assert [step.active for step in view.steps] == [False, True, False, False, False]
    assert [step.action for step in view.steps] == ["token_plan.step_" + str(i)
                                                    for i in range(1, 6)]
    assert view.heading == "第 2 步 · 连接模型服务"
    text = view.plain_text()
    assert "步骤：" in text and "▶ ② 连接模型服务" in text
    assert "## 第 2 步 · 连接模型服务" in text
    # 底部「步骤导航」按钮组不再出现在动作栏里（tab 就是导航）
    keys = {action.key for action in view.actions}
    assert not {"token_plan.step_1", "token_plan.step_2", "token_plan.step_3",
                "token_plan.step_4", "token_plan.step_5"} & keys
    assert "wizard_step" not in {field.key for field in view.fields}
    # 「显示全部」仍在（更多操作）
    assert "token_plan.step_all" in keys


def test_step2_keeps_only_the_two_actions_and_a_set_of_more_operations():
    view = vw.build_view("token_plan", _snapshot(step=2))
    core = [a for a in view.actions if a.group == "当前步骤"]
    assert [a.key for a in core] == ["token_plan.test_connectivity", "token_plan.discover"]
    assert core[0].primary is True and core[1].primary is False
    more = {a.key for a in view.actions if a.group == "更多操作"}
    assert "token_plan.enable_relay" in more and "token_plan.refresh" in more
    assert "token_plan.remove_upstream" in more                # 删除模型服务（危险动作）
    # 行内「测试联通性」不占按钮栏位（挂密钥字段的 inline_action 上）
    assert "token_plan.test_connectivity_inline" not in {a.key for a in view.actions}


# ───────────────────────────────────────────────── 第 2 步：行内测试联通性
def test_secret_field_carries_the_inline_connectivity_button_with_four_states():
    idle = vw.build_view("token_plan", _snapshot(step=2, connectivity={"state": "idle"}))
    secret = next(f for f in idle.fields if f.key == "upstream_secret")
    assert secret.inline_action is not None
    assert secret.inline_action.key == "token_plan.test_connectivity_inline"
    assert secret.inline_action.label == "测试联通性" and secret.inline_action.enabled

    running = vw.build_view("token_plan", _snapshot(step=2, connectivity={"state": "running"}))
    inline = next(f for f in running.fields if f.key == "upstream_secret").inline_action
    assert inline.label == "正在测试…" and inline.enabled is False and inline.reason

    ok = vw.build_view("token_plan", _snapshot(step=2, connectivity={"state": "ok"}))
    assert next(f for f in ok.fields
                if f.key == "upstream_secret").inline_action.label == "重新测试"

    fail = vw.build_view("token_plan", _snapshot(step=2, connectivity={"state": "fail"}))
    assert next(f for f in fail.fields
                if f.key == "upstream_secret").inline_action.label == "重试"


def test_editing_a_field_makes_the_old_connectivity_result_stale():
    controller = DesktopController(FakeDataSource({"token_plan": {"ui_v2": True}}))
    controller.drafts.update({"protocol": "openai-chat", "base_url": "https://a.example/v1",
                              "upstream_secret": "sk-first"})
    controller.connectivity = {"state": "ok", "text": "联通正常：读到 3 个模型",
                               "next": "", "at": "2026-12-19T02:00:00Z",
                               "fingerprint": controller._connectivity_fingerprint(
                                   "openai-chat", "https://a.example/v1", "sk-first")}
    assert controller.connectivity_state()["state"] == "ok"
    controller.set_draft("upstream_secret", "sk-second")      # 改密钥
    state = controller.connectivity_state()
    assert state["state"] == "idle" and "字段改过了" in state["text"]


class _DiscoverSource(FakeDataSource):
    """能探活的最小数据源（``connectivity_via`` 通道打桩用）。"""

    def discover_upstream_models(self, base_url, protocol, secret):
        return {"models": ["m1"], "total": 1, "mapped": 0}


def test_inline_button_delegates_to_the_same_connectivity_handler():
    controller = DesktopController(_DiscoverSource({"token_plan": {"ui_v2": True}}))
    seen: list[dict] = []
    controller.connectivity_via = lambda payload: seen.append(dict(payload)) or True
    controller.drafts.update({"protocol": "openai-chat",
                              "base_url": "https://a.example/v1",
                              "upstream_secret": "sk-1"})
    result = controller.action("token_plan.test_connectivity_inline")
    assert result.effect == "connectivity"
    assert seen and seen[0]["base_url"] == "https://a.example/v1"
    assert seen[0]["fingerprint"] == controller._connectivity_fingerprint(
        "openai-chat", "https://a.example/v1", "sk-1")


# ───────────────────────────────────────────────── 第 4 步：模型清单一屏
def test_step4_is_a_single_model_list_with_row_actions_and_gray_suggestions():
    view = vw.build_view("token_plan", _snapshot(step=4))
    assert view.table.columns == ("模型", "状态", "未命中", "命中", "输出")
    rows = {row.key: row for row in view.table.rows}
    assert set(rows) == {"claude-opus-5", "gpt-5.2"}
    priced = rows["claude-opus-5"]
    assert "已设价" in priced.cells[1]
    assert priced.cells[2:5] == ("0.5", "0.15", "2")
    assert [a.key for a in priced.actions] == ["token_plan.open_price_drawer",
                                                "token_plan.stop_share"]
    assert [a.label for a in priced.actions] == ["设置三价", "停止共享"]
    unpriced = rows["gpt-5.2"]
    assert unpriced.cells[1] == "未设价" and unpriced.tone == "muted"
    assert unpriced.cells[2] == "建议 1.5" and unpriced.cells[4] == "建议 6"
    assert [a.key for a in unpriced.actions] == ["token_plan.open_price_drawer"]
    text = view.plain_text()
    assert "灰字 = 云端建议价" in text
    # 旧三颗页面级按钮已删
    keys = {a.key for a in view.actions}
    assert "token_plan.save_price" not in keys
    assert "token_plan.open_price_drawer" not in keys
    assert "token_plan.apply_suggested_price" not in keys


def test_step4_primary_action_is_apply_suggested_all():
    view = vw.build_view("token_plan", _snapshot(step=4))
    core = [a for a in view.actions if a.group == "当前步骤"]
    assert [a.key for a in core] == ["token_plan.apply_suggested_all",
                                     "token_plan.preview_report"]
    assert core[0].primary is True


def test_step4_gray_suggestion_never_becomes_a_zero_price():
    view = vw.build_view("token_plan", _snapshot(step=4, bids={
        "rows": {}, "cloud": {"state": "pending"}, "report_blocker": "",
        "preview": {"models": []}}))
    row = next(r for r in view.table.rows if r.key == "gpt-5.2")
    assert row.cells[2] == "—" and row.cells[4] == "—"


# ───────────────────────────────────────────────── 控制器动作
class _Source(FakeDataSource):
    """最小数据源：底价账本走内存 store（``bids_store`` 是返回值不是方法）。"""

    def __init__(self, store, **kw):
        super().__init__({}, source="test")
        self._store = store

    def bids_store(self):
        return self._store


def _controller(store=None, *, snapshot=None):
    store = store or _Store()
    source = _Source(store)
    controller = DesktopController(source)
    controller._snapshot = snapshot or _snapshot()
    calls: list[tuple[str, ...]] = []
    controller.cli = lambda argv, **kw: calls.append(tuple(argv)) or {}
    controller._calls = calls                                   # noqa: SLF001 - 测试用
    return controller


def test_apply_suggested_all_needs_confirmation_and_writes_the_local_book():
    store = _Store()
    controller = _controller(store)
    asked: list[str] = []
    cancelled = controller.action("token_plan.apply_suggested_all",
                                  confirm=lambda text: asked.append(text) or False)
    assert cancelled.ok is False and cancelled.effect == "cancelled"
    assert store.kv.get(bids_mod.BIDS_KV_KEY) is None
    done = controller.action("token_plan.apply_suggested_all", confirm=lambda _t: True)
    assert done.ok and "已按云端建议价写入 1 个模型" in done.message
    assert "15%" in asked[0]                        # 平台服务费 15%，不是 20%
    vectors = bids_mod.BidBook(store).vector_prices()
    assert vectors["gpt-5.2"] == {"price_in_cache_miss": "1.5",
                                  "price_in_cache_hit": "0.15", "price_out": "6"}
    # 已有价的模型不被覆盖（没有建议价的那一行不在 wanted 里）
    assert "claude-opus-5" not in vectors or vectors["claude-opus-5"]["price_out"] == "2"


def test_apply_suggested_all_refuses_when_cloud_suggestions_are_absent():
    controller = _controller(snapshot=_snapshot(bids={
        "rows": {}, "cloud": {"state": "pending"}, "report_blocker": "",
        "preview": {"models": []}}))
    result = controller.action("token_plan.apply_suggested_all", confirm=lambda _t: True)
    assert result.ok is False and "建议价暂缺" in result.message


def test_stop_share_removes_only_that_models_local_price_after_confirmation():
    store = _Store()
    controller = _controller(store)
    controller.selected["token_plan"] = "claude-opus-5"
    asked: list[str] = []
    cancelled = controller.action("token_plan.stop_share",
                                  confirm=lambda text: asked.append(text) or False)
    assert cancelled.ok is False and cancelled.effect == "cancelled"
    assert ("bid", "remove", "--model", "claude-opus-5", "--json") not in controller._calls
    assert "停止共享「claude-opus-5」" in asked[0] and "TTL" in asked[0]
    done = controller.action("token_plan.stop_share", confirm=lambda _t: True)
    assert done.ok and "已停止共享「claude-opus-5」" in done.message
    assert ("bid", "remove", "--model", "claude-opus-5", "--json") in controller._calls


def test_stop_share_without_a_selected_row_is_refused():
    controller = _controller()
    result = controller.action("token_plan.stop_share", confirm=lambda _t: True)
    assert result.ok is False and "选中一行" in result.message


def test_remove_upstream_confirms_then_calls_upstream_remove():
    controller = _controller()
    asked: list[str] = []
    cancelled = controller.action("token_plan.remove_upstream",
                                  confirm=lambda text: asked.append(text) or False)
    assert cancelled.ok is False and cancelled.effect == "cancelled"
    assert controller._calls == []
    assert "删除模型服务「up_1」" in asked[0] and "密钥" in asked[0]
    done = controller.action("token_plan.remove_upstream", confirm=lambda _t: True)
    assert done.ok and "已删除模型服务「up_1」" in done.message
    assert ("upstream", "remove", "--id", "up_1", "--yes") in controller._calls


def test_remove_upstream_refuses_when_multiple_upstreams_and_none_selected():
    controller = _controller(snapshot=_snapshot(upstreams=[
        {"id": "up_1", "access_type": "A1", "state": "verified", "enabled": True},
        {"id": "up_2", "access_type": "A1", "state": "verified", "enabled": True}]))
    result = controller.action("token_plan.remove_upstream", confirm=lambda _t: True)
    assert result.ok is False and "先选中" in result.message


def test_goto_step_4_moves_the_wizard_to_the_model_list():
    controller = DesktopController(FakeDataSource({}))
    result = controller.action("token_plan.goto_step_4")
    assert result.ok and "第 4 步" in result.message
    assert controller.token_plan_step == 4 and controller.token_plan_step_explicit is True
