# SPDX-License-Identifier: Apache-2.0
"""CL-P1-03（0.6.3）：43 个唯一 Action key 的**点击 smoke**。

旧门禁只验「按钮高度 / 文案 / Action.reason 非空」，所以 CL-P1-01（标题文字死区）
和 CL-P1-02（置灰静默）都能全绿通过。这条测试做三件事：

1. 从 ``views.py`` 静态收集全部 ``Action`` key（当前 43 个），断言每个都有 controller
   handler——防止「按钮画出来但没接线」；
2. 对 demo 快照渲染出的每个动作，用**真实按钮的 press/release 事件**点击（不先发
   ``<Enter>``，顺带钉住 CL-P1-04），断言客户能看到至少一种反馈：状态条 / 打开链接或
   目录 / 收款 worker / 字段红字 / 视图切换 / 动作消息；
3. 置灰动作**不得执行 handler**，但必须播报 ``reason``（CL-P1-02）。

不在 demo 快照里的动作（引导、更新、绑定）用产品自己的 ``onboarding_panel()`` 与
更新状态变体补齐；仍缺的少数由本文件显式列出，键集合与静态清单必须相等（产品新增
Action 时这里会红，提醒补覆盖）。
"""
from __future__ import annotations

import ast
import os
import re
from pathlib import Path
from typing import Any, Iterable

import pytest

from djb_node.desktop import app as app_mod
from djb_node.desktop import views as views_mod
from djb_node.desktop.controller import DesktopController
from djb_node.desktop.datasource import FakeDataSource
from djb_node.desktop.views import Action, Snapshot, build_view, build_views

pytest.importorskip("tkinter")

#: 审计口径的 ``Action(...)`` 调用点唯一 key（DEV-HO-20261201-01 附录 A.6 / raw/10）。
EXPECTED_ACTION_CALL_KEYS = 43
#: 再加上走 ``copy_action()`` 统一组件的 6 个复制动作（access/account×3/bench/logs），实际可点动作 49 个。
EXPECTED_TOTAL_KEYS = 49

#: demo 快照 + onboarding_panel + update 变体都覆盖不到的键（账户绑定/恢复/引导入口）。
#: 这类动作的可见性依赖运行时状态（绑定失败、引导开关），仍必须被点击 smoke 覆盖。
_EXTRA_ACTIONS = (
    Action("account.bind_device", "在浏览器确认绑定"),
    Action("account.bind_device_cancel", "停止等待"),
    Action("account.bind_recover", "点此重试"),
    Action("account.open_web", "打开网页端"),
    Action("account.recover_open_web", "到网页端解绑后重新绑定"),
    Action("account.rerun_onboarding", "重新运行首次引导"),
    Action("account.copy_short_code", "复制绑定短码"),
    Action("account.copy_verify_url", "复制验证链接"),
)


class _Recorder:
    """收集所有「客户看得见」的反馈，供断言使用。"""

    def __init__(self) -> None:
        self.toasts: list[tuple[str, bool]] = []
        self.opens: list[str] = []
        self.effects: list[str] = []
        self.results: list[tuple[str, Any]] = []
        self.field_errors: list[dict[str, str]] = []

    def clear(self) -> None:
        self.toasts.clear()
        self.opens.clear()
        self.effects.clear()
        self.results.clear()
        self.field_errors.clear()

    def saw_feedback(self) -> bool:
        if self.toasts or self.opens or self.effects or self.field_errors:
            return True
        return any(str(getattr(result, "message", "") or "").strip()
                   for _key, result in self.results)


def _literal_keys(*constructors: str) -> list[str]:
    tree = ast.parse(Path("djb_node/desktop/views.py").read_text(encoding="utf-8"))
    keys: list[str] = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id in constructors and node.args):
            try:
                key = ast.literal_eval(node.args[0])
            except Exception:                        # noqa: BLE001 - 非字面量 key 由别处保证
                continue
            if key:
                keys.append(str(key))
    return sorted(set(keys))


def _action_call_keys() -> list[str]:
    """审计口径：只数 ``Action(...)`` 调用点（43）。"""
    return _literal_keys("Action")


def _static_action_keys() -> list[str]:
    """实际可点动作：``Action(...)`` + ``copy_action(...)``（46）。"""
    return _literal_keys("Action", "copy_action")


def _all_demo_actions() -> list[Action]:
    actions: list[Action] = []
    for view in build_views(app_mod.demo_snapshot()).values():
        actions.extend(view.actions)
    return actions


def _onboarding_actions() -> list[Action]:
    actions: list[Action] = []
    for step in (1, 2, 3, 4):
        actions.extend(views_mod.onboarding_panel(step, bound=True, upstream_count=1).actions)
    return actions


def _update_actions() -> list[Action]:
    actions: list[Action] = []
    base = dict(app_mod.demo_snapshot().sections)
    for state in ("no_artifact", "eligible"):
        sections = dict(base)
        sections["account"] = dict(sections.get("account") or {})
        sections["account"]["update"] = {
            "current_version": "0.6.2", "channel": "stable", "verify_state": state,
            "checked_at": "2026-12-01T18:00", "bucket": 10, "note": "",
        }
        actions.extend(build_view("account", Snapshot(sections=sections)).actions)
    return actions


def _unique(actions: Iterable[Action]) -> dict[str, Action]:
    return {action.key: action for action in actions}


def _make_app(tmp_path: Any) -> tuple[app_mod.DesktopApp, DesktopController, _Recorder]:
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        pytest.skip("点击 smoke 需要真窗口（Xvfb 下 DISPLAY=:93 复跑）")
    import tkinter as tk
    source = FakeDataSource(dict(app_mod.demo_snapshot().sections), source="test")
    controller = DesktopController(source, drafts={})
    controller.ask_code = lambda: None                # 绑定码输入框：smoke 里直接取消
    root = tk.Tk()
    root.geometry("1200x800")
    application = app_mod.DesktopApp(controller, root=root, prefs_home=tmp_path)
    application._controller.save_path = lambda: str(tmp_path / "state.json")  # noqa: SLF001
    recorder = _Recorder()

    def toast(message: str, *, ok: bool = True) -> None:
        recorder.toasts.append((str(message), bool(ok)))
        application._status.configure(text=("✓ " if ok else "! ") + str(message))  # noqa: SLF001

    application._confirm = lambda _message: False       # noqa: SLF001 - 危险动作一律取消
    application._toast = toast                          # noqa: SLF001
    application._open_url = lambda url: recorder.opens.append("url:" + str(url))  # noqa: SLF001
    application._open_dir = lambda path: recorder.opens.append("dir:" + str(path))  # noqa: SLF001
    application._start_payout_submit = lambda *_a, **_k: recorder.effects.append("payout")  # noqa: SLF001
    application._start_bid_report = lambda *_a, **_k: recorder.effects.append("bid")  # noqa: SLF001
    application._apply_update = lambda *_a, **_k: recorder.effects.append("update")  # noqa: SLF001
    application._apply_probe = lambda *_a, **_k: recorder.effects.append("probe")  # noqa: SLF001
    application._apply_connectivity = lambda *_a, **_k: recorder.effects.append("conn")  # noqa: SLF001

    original_action = controller.action

    def action(key: str, *, confirm=None):             # noqa: ANN001 - 与产品签名一致
        result = original_action(key, confirm=confirm or (lambda _m: False))
        recorder.results.append((key, result))
        return result

    controller.action = action                          # type: ignore[method-assign]
    application._set_field_errors = (                   # noqa: SLF001
        lambda errors: recorder.field_errors.append(dict(errors or {})))
    return application, controller, recorder


def _click(application: app_mod.DesktopApp, action: Action) -> Any:
    """把 Action 画成产品按钮，再用 press/release 点击（刻意不发 <Enter>）。"""
    import tkinter as tk
    frame = tk.Frame(application._content)             # noqa: SLF001
    frame.pack()
    application._render_action(frame, action)          # noqa: SLF001
    button = application._action_buttons.get(action.key)  # noqa: SLF001
    assert button is not None, "动作没有画出按钮：" + action.key
    button._on_press()                                  # noqa: SLF001 - 模拟真实鼠标
    button._on_release()                                # noqa: SLF001
    frame.destroy()
    return button


def test_static_action_keys_have_handlers():
    assert len(_action_call_keys()) == EXPECTED_ACTION_CALL_KEYS, (
        "Action(...) 调用点数量变了：新增/删除动作时请同步 click smoke 覆盖")
    keys = _static_action_keys()
    assert len(keys) == EXPECTED_TOTAL_KEYS, (
        "实际动作 key 数量变了（" + str(len(keys)) + "）：请同步 click smoke 覆盖")
    source = Path("djb_node/desktop/controller.py").read_text(encoding="utf-8")
    handlers = set(re.findall(r"def (_act_[A-Za-z0-9_]+)\(", source))
    missing = [key for key in keys
               if "_act_" + key.replace(".", "_") not in handlers]
    assert missing == [], "这些动作没有 controller handler：" + repr(missing)


def test_every_action_key_is_clicked_and_never_silent(tmp_path):
    application, _controller, recorder = _make_app(tmp_path)
    try:
        catalog = _unique([*_all_demo_actions(), *_onboarding_actions(),
                           *_update_actions(), *_EXTRA_ACTIONS])
        expected = set(_static_action_keys())
        assert set(catalog) == expected, (
            "click smoke 覆盖的键与 views.py 静态清单不一致；缺="
            + repr(sorted(expected - set(catalog))) + " 多=" + repr(sorted(set(catalog) - expected)))
        for key in sorted(catalog):
            action = catalog[key]
            recorder.clear()
            _click(application, action)
            if not action.enabled:
                assert recorder.results == [], "置灰动作执行了 handler：" + key
                assert recorder.toasts, "置灰动作点击后没有任何播报：" + key
                message = recorder.toasts[-1][0]
                assert message.strip(), "置灰播报是空串：" + key
                continue
            assert recorder.saw_feedback(), "点击后既无状态变化也无提示：" + key
    finally:
        application.stop()


def test_disabled_click_reports_reason_and_does_not_run(tmp_path):
    """CL-P1-02 的最小单测：同一个 Action 置灰时只播报、不执行。"""
    application, _controller, recorder = _make_app(tmp_path)
    try:
        action = Action("yield.resume", "恢复让路", enabled=False,
                        reason="当前不是暂停状态")
        _click(application, action)
        assert recorder.results == []
        assert recorder.toasts and "当前不是暂停状态" in recorder.toasts[-1][0]
    finally:
        application.stop()


def test_busy_and_disabled_clicks_are_never_silent():
    """CL-P1-02 的两个分支：忙态提示“进行中”，置灰点击播报 reason。"""
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except Exception:                              # pragma: no cover - 无显示
        pytest.skip("没有可用的 Tk 显示")
    from djb_node.desktop import ui_kit as ui_kit_mod

    messages: list[str] = []
    try:
        button = ui_kit_mod.Button(root, "提交", lambda: None,
                                   on_disabled=messages.append)
        button._busy = True                       # noqa: SLF001 - 直接钉住忙态分支
        button._on_click()                        # noqa: SLF001
        assert "正在处理" in messages[-1]

        button._busy = False                      # noqa: SLF001
        button.set_enabled(False, reason="先填 USDT 收款地址")
        button._on_press()                        # noqa: SLF001
        button._on_release()                      # noqa: SLF001
        assert messages[-1] == "先填 USDT 收款地址"
    finally:
        root.destroy()
