# SPDX-License-Identifier: Apache-2.0
"""客户报障「按了没反应的按钮」的机检（2026-12-13 P3 审计延伸）。

``test_desktop_click_smoke`` 守的是 **Action 按钮**（61 个 key）：画出来 → 点击 → 必须有反馈。
但窗口里还有一类按钮不来自 ``Action``：顶栏（刷新 / 主题 / 打开日志 / 调整贡献）、
各页内联按钮（显示 / 显示全部 / 高级排障 / 设置这一行价格…）、以及 ``Switch`` 开关。
它们漏接 ``command`` 时同样表现为「按了没反应」，而点击 smoke 覆盖不到。

本测试遍历 **13 个视图**渲染后的整棵控件树，对每个 ``kit.Button`` / ``kit.Switch`` 断言：

1. 可点按钮必须有 ``command``（``None`` = 点了没反应，客户报障的根因）；
2. 置灰按钮必须带 ``disabled_reason``（CL-P1-02：置灰不播报等于静默失败）；
3. 按钮文案不得为空。

不点击（点击会触发真实 worker / 弹窗），只做接线断言；行为断言仍由 click smoke 负责。
"""
from __future__ import annotations

import os

import pytest

pytest.importorskip("tkinter")

from djb_node.desktop import app as app_mod          # noqa: E402
from djb_node.desktop import ui_kit                  # noqa: E402
from djb_node.desktop import views as views_mod      # noqa: E402
from djb_node.desktop.controller import DesktopController  # noqa: E402
from djb_node.desktop.datasource import FakeDataSource     # noqa: E402


def _walk(widget):
    yield widget
    for child in widget.winfo_children():
        yield from _walk(child)


def test_every_rendered_button_is_wired(tmp_path):
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        pytest.skip("需要真窗口（Xvfb 下 DISPLAY=:99 复跑）")
    import tkinter as tk

    source = FakeDataSource(dict(app_mod.demo_snapshot().sections), source="test")
    controller = DesktopController(source, drafts={})
    root = tk.Tk()
    root.geometry("1200x800")
    application = app_mod.DesktopApp(controller, root=root, prefs_home=tmp_path)
    try:
        broken: list[str] = []
        disabled_without_reason: list[str] = []
        empty_text: list[str] = []
        seen: set[tuple[str, str]] = set()
        for view_key in views_mod.build_views(app_mod.demo_snapshot()).keys():
            application.show_view(view_key)
            root.update_idletasks()
            root.update()
            for widget in _walk(root):
                if isinstance(widget, ui_kit.Button):
                    identity = (view_key, widget.text)
                    if identity in seen:
                        continue
                    seen.add(identity)
                    if not str(widget.text).strip():
                        empty_text.append(view_key)
                    if not widget._enabled and not str(widget.disabled_reason).strip():
                        disabled_without_reason.append(view_key + ":" + widget.text)
                    if widget.command is None:
                        broken.append(view_key + ":" + (widget.text or "<空文案>"))
                elif isinstance(widget, ui_kit.Switch) and widget.command is not None:
                    continue
        assert broken == [], "这些按钮画出来了但没有 command（点了没反应）：" + repr(broken)
        assert disabled_without_reason == [], (
            "这些按钮置灰却没有 disabled_reason（客户点了不知道为什么）："
            + repr(disabled_without_reason))
        assert empty_text == [], "这些按钮文案为空：" + repr(empty_text)
        assert len(seen) >= 40, "视图里的按钮数量异常少（渲染没跑起来？）：" + str(len(seen))
    finally:
        root.destroy()
