# SPDX-License-Identifier: Apache-2.0
"""0.6.3 防呆回归：导航文字点击、重画状态保持、确认框 Enter 语义、引导按钮委托。

这些是 audit 在真机/截图里抓到的 P1，原测试只验「控件存在」所以全绿。这里全部用
真实 Tk 控件与事件，跑在 Xvfb 下（无 DISPLAY 时自动 skip）。
"""
from __future__ import annotations

import os
import tkinter as tk
from tkinter import ttk
from typing import Any

import pytest

from djb_node.desktop import app as app_mod
from djb_node.desktop.controller import DesktopController
from djb_node.desktop.datasource import FakeDataSource
from djb_node.desktop.views import Action

pytest.importorskip("tkinter")


@pytest.fixture()
def studio(tmp_path):
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        pytest.skip("交互回归需要真窗口（Xvfb 下 DISPLAY=:93 复跑）")
    source = FakeDataSource(dict(app_mod.demo_snapshot().sections), source="test")
    controller = DesktopController(source, drafts={})
    root = tk.Tk()
    root.geometry("1200x800")
    root.focus_force()
    application = app_mod.DesktopApp(controller, root=root, prefs_home=tmp_path)
    application._controller.save_path = lambda: str(tmp_path / "state.json")  # noqa: SLF001
    root.update()
    yield application, controller, root
    application.stop()


def _labels(widget: Any) -> list[Any]:
    return [child for child in widget.winfo_children() if isinstance(child, tk.Label)]


# ─────────────────────────────── CL-P1-01：点分组标题的**文字**也要折叠
def test_nav_group_text_label_toggles_section(studio):
    application, _controller, root = studio
    key = next(iter(application._nav_section_chevrons))
    head = application._nav_section_headers[key]
    labels = _labels(head)
    assert len(labels) >= 2, "分组头应有箭头 + 文字两块"
    text_label = labels[-1]                       # 最后一个 = 中文组名，不是箭头
    assert text_label is not application._nav_section_chevrons[key]
    application._set_nav_collapsed(key, False, persist=False)   # noqa: SLF001 - 归零
    root.update()
    assert key not in application._collapsed_sections

    text_label.event_generate("<Button-1>", x=2, y=2)
    root.update()
    assert key in application._collapsed_sections
    assert application._nav_section_bodies[key].winfo_ismapped() == 0

    text_label.focus_set()
    root.update()
    text_label.event_generate("<Return>")
    root.update()
    assert key not in application._collapsed_sections
    assert application._nav_section_bodies[key].winfo_ismapped() == 1


def test_nav_chevron_is_clickable_without_hover(studio):
    application, _controller, root = studio
    key = next(iter(application._nav_section_chevrons))
    application._set_nav_collapsed(key, False, persist=False)   # noqa: SLF001
    root.update()
    chevron = application._nav_section_chevrons[key]
    chevron.event_generate("<Button-1>", x=2, y=2)   # 刻意不发 <Enter>
    root.update()
    assert key in application._collapsed_sections


# ─────────────────────────────── CL-P1-05：同页重画保住选中行 / 焦点 / 滚动
def test_same_view_rerender_keeps_tree_selection_and_controller_row(studio):
    application, controller, root = studio
    application.show_view("tasks")
    root.update()
    row = application._tree.get_children()[0]
    application._tree.selection_set(row)
    controller.select_row("tasks", row)

    application._render(controller.current())      # noqa: SLF001 - 模拟自动刷新
    root.update()
    assert application._tree.selection() == (row,)
    assert controller.selected.get("tasks") == row


def test_missing_selected_row_clears_controller_selection(studio, monkeypatch):
    """CL-P1-05 最危险分支：行没了，controller 不许还留着旧行给动作层用。"""
    application, controller, root = studio
    application.show_view("receipts")
    root.update()
    row = application._tree.get_children()[0]
    application._tree.selection_set(row)
    controller.select_row("receipts", row)
    state = application._capture_interaction_state()   # noqa: SLF001
    assert state["selection"] == (row,)

    monkeypatch.setattr(application._tree, "get_children", lambda: ())
    application._restore_interaction_state(state, application._last_view)  # noqa: SLF001
    assert controller.selected.get("receipts") in (None, "")


def test_same_view_rerender_keeps_focus_and_cursor(studio):
    application, controller, root = studio
    application.show_view("account")
    root.update()
    entry = application._entries["usdt_address"]
    entry.focus_set()
    entry.insert(0, "0xabc")
    entry.icursor(2)
    root.update()
    assert root.focus_get() is entry

    application._render(controller.current())      # noqa: SLF001
    root.update()
    restored = application._entries["usdt_address"]
    assert root.focus_get() is restored
    assert restored.index("insert") == 2


def test_same_view_rerender_keeps_scroll_position(studio):
    application, controller, root = studio
    application.show_view("token_plan")
    root.update()
    application._canvas.yview_moveto(0.5)          # noqa: SLF001
    root.update()
    before = application._canvas.yview()[0]        # noqa: SLF001
    assert before > 0.1, "测试页必须先真的可滚动"

    application._render(controller.current())      # noqa: SLF001
    root.update()
    assert application._canvas.yview()[0] == pytest.approx(before, abs=0.02)  # noqa: SLF001


def test_receipts_scroll_survives_detail_drawer_reflow(studio):
    """raw/16 的真实形态：选中行后重画，详情抽屉让内容先缩后涨，滚动不能被钳到底。"""
    application, controller, root = studio
    application.show_view("receipts")
    root.update()
    row = application._tree.get_children()[0]
    application._tree.selection_set(row)
    controller.select_row("receipts", row)
    root.update()
    application._canvas.yview_moveto(0.5)          # noqa: SLF001
    root.update()
    before = application._canvas.yview()[0]        # noqa: SLF001
    assert before > 0.1

    application._render(application._last_view, force=True)   # noqa: SLF001
    root.update()
    assert application._canvas.yview()[0] == pytest.approx(before, abs=0.005)  # noqa: SLF001


# ─────────────────────────── CL-P1-06：确认框 Enter 只跟焦点，不跟 Toplevel
def _drive_confirm(application, root, button_text: str) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    def run() -> None:
        tops = [w for w in root.winfo_children() if isinstance(w, tk.Toplevel)]
        assert tops, "确认框没有出现"
        top = tops[-1]
        seen["toplevel_return"] = top.bind("<Return>")
        buttons = []

        def walk(widget: Any) -> None:
            for child in widget.winfo_children():
                if isinstance(child, ttk.Button):
                    buttons.append(child)
                walk(child)

        walk(top)
        target = [b for b in buttons if button_text in str(b.cget("text"))][0]
        target.focus_set()
        root.update()
        target.event_generate("<Return>")

    root.after(120, run)
    seen["result"] = application._confirm("测试：确认执行本机动作？")
    return seen


def test_enter_on_cancel_does_not_execute(studio):
    application, _controller, root = studio
    seen = _drive_confirm(application, root, "取消")
    assert seen["toplevel_return"] == "", "Toplevel 级 <Return> 又回来了（会盖过焦点）"
    assert seen["result"] is False


def test_enter_on_ok_executes(studio):
    application, _controller, root = studio
    seen = _drive_confirm(application, root, "确认执行")
    assert seen["toplevel_return"] == ""
    assert seen["result"] is True


# ─────────────────────────────── CL-P2-03：引导卡按钮走统一动作渲染
def test_onboarding_buttons_go_through_render_action(studio, monkeypatch):
    application, controller, _root = studio

    class _Panel:
        title = "欢迎"
        body = "引导正文"
        actions = (Action("onboarding.next", "下一步"),
                   Action("onboarding.skip", "跳过这一步", enabled=False,
                          reason="引导开关关闭"))

    monkeypatch.setattr(controller, "onboarding_panel", lambda: _Panel())
    application._render_onboarding(application._body)   # noqa: SLF001
    for key in ("onboarding.next", "onboarding.skip"):
        assert key in application._action_buttons, "引导按钮没走 _render_action：" + key
    skipped = application._action_buttons["onboarding.skip"]
    assert skipped._enabled is False                  # noqa: SLF001
    assert skipped.disabled_reason == "引导开关关闭"


# ─────────────────────────────── CL-P2-04：日志目录打不开也要把路径留下
def test_open_dir_on_non_windows_keeps_the_path_visible(studio, tmp_path, monkeypatch):
    application, _controller, _root = studio
    monkeypatch.setattr(app_mod.os, "name", "posix")
    seen: list[str] = []
    monkeypatch.setattr(application, "_toast",
                        lambda message, ok=True: seen.append(str(message)), raising=True)
    application._open_dir(str(tmp_path))                # noqa: SLF001
    assert str(tmp_path) in seen[-1]
    assert "不自动打开" in seen[-1]

    application._open_dir("")                            # noqa: SLF001
    assert "路径未知" in seen[-1]
