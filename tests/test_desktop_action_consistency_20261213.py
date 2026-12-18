# SPDX-License-Identifier: Apache-2.0
"""审计 2026-12-13 P2-1 / P2-4：可达性与「可点 ⇒ 真能做」的口径统一。

P2-1（侧栏「复制」只有鼠标可达）
================================
侧栏节点号旁边那颗「复制」是裸 ``tk.Label`` + ``<Button-1>``：Tab 到不了、读屏读不到、
键盘用户复制不了完整节点 ID（排障时运维最常要的就是这个串）。

P2-4（可点但必然空操作）
========================
``yield.apply_mode`` / ``receipts.verify`` 的 ``enabled`` 与「表格里选中了一行」无关：
- ``yield`` 的 ``rows`` 来自常量表，``enabled=bool(rows)`` **永远为真**；
- ``receipts`` 有行就为真，但没选中时点下去只能提示「先在表格里选中…」。
同时 ``earnings.export`` / ``logs.copy`` 可点却挂着一句「没有可导出的记录 / 没有日志行」，
屏幕上自相矛盾。口径统一为：``enabled=False`` 才带 ``reason``，``enabled=True`` 必为空；
选中态变化时按钮**就地**变可用（不整页重画，免得键盘连续选行时焦点/滚动抖）。
"""
from __future__ import annotations

from typing import Any

import pytest

from djb_node.desktop import app as app_mod
from djb_node.desktop import views as views_mod
from djb_node.desktop.controller import DesktopController
from djb_node.desktop.datasource import FakeDataSource, Snapshot as DataSnapshot
from tests import tk_support


def _build(key: str, snapshot: Any) -> views_mod.View:
    return views_mod.build_view(key, snapshot)


def _all_views() -> list[views_mod.View]:
    views = [_build(key, app_mod.demo_snapshot()) for key in views_mod.VIEW_KEYS]
    for device_on in (False, True):
        for step in (1, 2, 3):
            panel = views_mod.onboarding_panel(step, bound=True, upstream_count=1,
                                               device_on=device_on)
            views.append(views_mod.View(key="onboarding", title="首跑引导",
                                        actions=panel.actions))
    # 全空快照：所有数据域都不可用 —— 这是「可点但必然空操作」最容易复发的场景
    empty = DataSnapshot(sections={})
    views.extend(_build(key, empty) for key in views_mod.VIEW_KEYS)
    return views


# ── P2-4：口径统一（纯投影层，无窗口）
def test_enabled_actions_never_carry_a_disabled_reason() -> None:
    offenders = [(view.key, action.key, action.reason)
                 for view in _all_views()
                 for action in view.actions
                 if action.enabled and action.reason]
    assert offenders == [], "可点的动作却挂着「做不了」的理由（审计 P2-4 的自相矛盾）：" + repr(
        offenders)


def test_disabled_actions_always_say_why() -> None:
    silent = [(view.key, action.key)
              for view in _all_views()
              for action in view.actions
              if not action.enabled and not action.reason]
    assert silent == [], "置灰却不说原因 = 客户只看到一颗点不动的按钮：" + repr(silent)


def test_selection_dependent_actions_are_greyed_without_a_selection() -> None:
    snapshot = app_mod.demo_snapshot()
    for view_key, action_key, hint in (("receipts", "receipts.verify", "选中一条收据"),):
        action = next(item for item in _build(view_key, snapshot).actions
                      if item.key == action_key)
        assert action.enabled is False, action_key + " 没选中行时不该可点"
        assert hint in action.reason, action_key + " 的置灰理由要说清「先选行」"
    # #10（0.7.8）：档位改成三张卡「点即切」——不再有「先选行才可点」的全局按钮；
    # 每一行自己的行内动作（切到全速/均衡/省心）必须始终可点（点了才确认）。
    yield_view = _build("yield", snapshot)
    assert "yield.apply_mode" not in {item.key for item in yield_view.actions}
    row_actions = [action for row in yield_view.table.rows for action in row.actions]
    assert row_actions and all(action.key == "yield.tier" and action.enabled
                               for action in row_actions)


def test_with_a_selection_injected_they_become_clickable() -> None:
    import dataclasses

    snapshot = app_mod.demo_snapshot()
    sections = dict(snapshot.sections)
    sections["yield"] = {**dict(sections.get("yield") or {}), "selected": "均衡"}
    sections["receipts"] = {**dict(sections.get("receipts") or {}), "selected": "r_1"}
    patched = dataclasses.replace(snapshot, sections=sections)

    for view_key, action_key in (("receipts", "receipts.verify"),):
        action = next(item for item in _build(view_key, patched).actions
                      if item.key == action_key)
        assert action.enabled is True, action_key + " 选中之后必须可点"
        assert action.reason == ""


def test_copy_and_export_do_not_complain_when_they_can_run() -> None:
    snapshot = app_mod.demo_snapshot()
    for view_key, action_key in (("earnings", "earnings.export"), ("logs", "logs.copy")):
        action = next(item for item in _build(view_key, snapshot).actions
                      if item.key == action_key)
        if action.enabled:
            assert action.reason == "", action_key + " 可点却挂着理由"


# ── P2-4 / P2-1：真窗口
class _Env:
    def __init__(self, tmp_path: Any) -> None:
        source = FakeDataSource(dict(app_mod.demo_snapshot().sections), source="test")
        self.controller = DesktopController(source, drafts={})
        self.controller.ask_code = lambda: None
        self.root = tk_support.new_root()
        self.root.geometry("1200x800")
        self.app = app_mod.DesktopApp(self.controller, root=self.root, prefs_home=tmp_path)
        self.toasts: list[tuple[str, bool]] = []
        self.app._toast = (                                    # noqa: SLF001
            lambda message, ok=True: self.toasts.append((str(message), bool(ok))))
        self.app._confirm = lambda _message: False      # noqa: SLF001
        self.app._request_refresh_async = lambda keys=None: None   # noqa: SLF001

    def close(self) -> None:
        for step in (self.app.stop, self.root.destroy):
            try:
                step()
            except Exception:                  # pragma: no cover - 已随上一步销毁
                pass


@pytest.fixture()
def env(tmp_path: Any):
    ok, why = tk_support.desktop_available()
    if not ok:
        pytest.skip("需要真窗口（Xvfb 下 DISPLAY=:99 复跑）：" + why)
    built = _Env(tmp_path)
    try:
        yield built
    finally:
        built.close()


def test_sidebar_copy_is_keyboard_reachable_and_named(env: _Env) -> None:
    widget = env.app._ident_copy                              # noqa: SLF001
    assert int(widget.cget("takefocus") or 0) == 1, "Tab 到不了这颗「复制」"
    assert widget.bind("<Return>"), "回车不触发 = 键盘用户复制不了"
    assert widget.bind("<space>"), "空格不触发 = 键盘用户复制不了"
    assert getattr(widget, env.app.A11Y_NAME_ATTR, "") == "复制完整节点 ID"
    assert int(widget.cget("highlightthickness")) >= 1, "聚焦时看不见焦点环 = 还是不可达"


def test_sidebar_copy_shortcut_really_copies_the_full_node_id(env: _Env) -> None:
    app = env.app
    app._ident_full = "n_0123456789abcdef"                     # noqa: SLF001
    copied: list[str] = []
    app.copy_text = lambda text: (copied.append(str(text)) or True)   # type: ignore[method-assign]

    widget = app._ident_copy                                   # noqa: SLF001
    widget.focus_set()
    env.root.update()
    widget.event_generate("<Return>")
    env.root.update()
    widget.event_generate("<space>")
    env.root.update()

    assert copied == ["n_0123456789abcdef", "n_0123456789abcdef"]
    assert all("已复制完整节点 ID" in text for text, ok in env.toasts if ok)


def test_tab_order_reaches_sidebar_copy_and_group_toggles(env: _Env) -> None:
    app = env.app
    order = app._tab_order()                                   # noqa: SLF001
    assert app._ident_copy in order                             # noqa: SLF001
    for key in app._nav_section_chevrons:                       # noqa: SLF001
        assert app._nav_section_chevrons[key] in order           # noqa: SLF001
    assert app._nav_buttons["overview"] in order                # noqa: SLF001


def test_narrow_tab_order_uses_visible_combo_not_hidden_sidebar(env: _Env) -> None:
    app = env.app
    env.root.minsize(1, 1)
    env.root.geometry("700x800")
    env.root.update()
    app._apply_layout(700)                                      # noqa: SLF001
    env.root.update()
    order = app._tab_order()                                   # noqa: SLF001
    assert app._nav_combo in order                              # noqa: SLF001
    assert all(item not in order for item in app._nav_buttons.values())  # noqa: SLF001


def test_selecting_a_row_makes_the_action_clickable_without_a_full_repaint(env: _Env) -> None:
    app, controller, root = env.app, env.controller, env.root
    app.show_view("receipts")
    root.update()

    button = app._action_buttons["receipts.verify"]             # noqa: SLF001
    reason_label = app._action_reason_labels["receipts.verify"]  # noqa: SLF001
    assert button._enabled is False, "没选行就亮着 = 审计说的「可点但必然空操作」"
    assert bool(reason_label.winfo_ismapped()) is True
    title_before = app._last_view.title                         # noqa: SLF001

    rows = app._tree.get_children()                             # noqa: SLF001
    assert rows, "demo 快照应该有收据行"
    app._tree.selection_set(rows[0])                            # noqa: SLF001
    app._on_row_select()                                        # noqa: SLF001
    root.update()

    assert button._enabled is True, "选中一条收据之后按钮必须立刻可点"
    assert bool(reason_label.winfo_ismapped()) is False, "可点了就把「先选行」那句收起来"
    assert app._last_view.title == title_before, "只该就地改按钮，不该整页重画"   # noqa: SLF001
    assert controller.selected.get("receipts"), "选中态要落到控制器（视图层不持有选中态）"

    app._tree.selection_remove(rows[0])                         # noqa: SLF001
    app._on_row_select()                                        # noqa: SLF001
    root.update()

    assert button._enabled is False, "取消选中要回到置灰"
    assert bool(reason_label.winfo_ismapped()) is True, "置灰时那句理由要回来"
    assert not controller.selected.get("receipts")


def test_yield_tiers_are_click_to_switch_cards(env: _Env) -> None:
    """#10：档位是「点即切」的卡片（click_activate + 行内 yield.tier），不再是先选行再点按钮。"""
    app, root = env.app, env.root
    app.show_view("yield")
    root.update()
    table = app._table                                         # noqa: SLF001
    assert table.activate == "yield.tier" and table.click_activate is True
    assert [row.key for row in table.rows] == ["full", "balanced", "saver"]
    assert all(row.actions and row.actions[0].key == "yield.tier" for row in table.rows)
