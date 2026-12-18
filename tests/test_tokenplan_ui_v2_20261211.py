# SPDX-License-Identifier: Apache-2.0
"""TOKENPLAN v1：五步导航、1 主 1 次、独立确认页、两个客户端回滚开关。"""
from __future__ import annotations

from djb_node import bids as bids_mod
from djb_node import facts
from djb_node.desktop import datasource as ds
from djb_node.desktop import views as vw
from djb_node.desktop.app import demo_snapshot


class _Store:
    def __init__(self) -> None:
        self.kv: dict[str, object] = {}

    def get_kv(self, key, default=None):
        return self.kv.get(key, default)

    def set_kv(self, key, value):
        self.kv[key] = value


def _snapshot(*, bound=True, **over):
    base = demo_snapshot()
    sections = dict(base.sections)
    plan = dict(sections["token_plan"])
    plan.update({"ui_v2": True, "step": 0, "step_explicit": False,
                 "confirm_open": False})
    plan.update(over)
    sections["token_plan"] = plan
    access = dict(sections.get("access") or {})
    access["binding"] = {"state": "bound" if bound else "unbound"}
    access["config"] = {"node_id": "node-7c31"}
    sections["access"] = access
    return ds.Snapshot(sections)


def _core(view):
    return [a for a in view.actions if a.group == "当前步骤"]


def test_flags_are_registered_with_three_fields_and_default_state():
    # 0.7.6（REL-20261218-RM-088）：ui_v2 默认开（owner 2026-12-18 01:33 授权，
    # 已登记 tests/feature_flag_policy.py DEFAULT_ON_APPROVED）；price_vector 仍默认关。
    from tests.feature_flag_policy import DEFAULT_ON_APPROVED

    ui = facts.FEATURE_FLAGS[facts.TOKENPLAN_UI_FLAG]
    assert ui["default"] is True and facts.TOKENPLAN_UI_FLAG in DEFAULT_ON_APPROVED
    vector = facts.FEATURE_FLAGS[facts.PRICE_VECTOR_FLAG]
    assert vector["default"] is False
    for name in (facts.TOKENPLAN_UI_FLAG, facts.PRICE_VECTOR_FLAG):
        meta = facts.FEATURE_FLAGS[name]
        assert meta["owner"] and meta["expire_at"] and meta["rollback_rule"]


def test_ui_v2_off_keeps_legacy_single_page():
    view = vw._token_plan(_snapshot(ui_v2=False))
    assert [f.value for f in view.fields if f.key == "wizard_step"] == ["全部步骤"]
    assert not _core(view)
    assert view.steps == () and view.heading == ""      # 旧单页没有顶部 tab/标题


def test_ui_v2_default_step_is_binding_when_not_bound():
    view = vw._token_plan(_snapshot(bound=False))
    # 0.7.8 / #4：每屏标题「第 N 步 · 标题」+ 顶部 tab（取代 wizard_step 字段与底部步骤按钮）
    assert view.heading == "第 1 步 · 绑定电脑"
    assert [step.active for step in view.steps] == [True, False, False, False, False]
    core = _core(view)
    assert len(core) == 2
    assert [a.primary for a in core] == [True, False]
    assert core[0].key == "token_plan.bind_node"


def test_ui_v2_each_step_has_exactly_one_primary_and_one_secondary():
    expected = {
        1: "token_plan.bind_node",
        2: "token_plan.test_connectivity",
        3: "token_plan.goto_step_4",
        4: "token_plan.apply_suggested_all",
        5: "token_plan.report",
    }
    for step, primary in expected.items():
        view = vw._token_plan(_snapshot(step=step, step_explicit=True))
        core = _core(view)
        assert len(core) == 2, (step, [(a.key, a.group) for a in view.actions])
        assert [a.primary for a in core] == [True, False]
        assert core[0].key == primary
        assert core[1].primary is False


def test_confirm_page_has_only_two_buttons_and_lists_checks():
    view = vw._token_plan(_snapshot(step=5, step_explicit=True, confirm_open=True))
    assert view.title == "确认开始共享"
    assert [a.label for a in view.actions] == ["返回修改", "确认开始共享"]
    assert view.actions[1].primary is True
    assert any("共享前检查" in note for note in view.notes)


def test_price_vector_off_omits_vectors_from_report_payload():
    store = _Store()
    book = bids_mod.BidBook(store)
    book.set_prices("qwen2.5-7b-instruct", "0.35", "0.05", "1.20")
    assert "price_vectors" in book.report_payload()
    assert "price_vectors" not in book.report_payload(include_vectors=False)
