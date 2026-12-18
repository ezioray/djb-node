# SPDX-License-Identifier: Apache-2.0
"""CL-P1-03（0.6.3）：44 个唯一 Action key 的**点击 smoke**。

旧门禁只验「按钮高度 / 文案 / Action.reason 非空」，所以 CL-P1-01（标题文字死区）
和 CL-P1-02（置灰静默）都能全绿通过。这条测试做三件事：

1. 从 ``views.py`` 静态收集全部 ``Action`` key（当前 44 个，含 ``copy_action`` 共 50 个），
   断言每个都有 controller handler——防止「按钮画出来但没接线」；反向也要成立：controller
   里的 ``_act_*`` handler 必须有入口，没入口的少数必须在 ``_DEAD_HANDLER_KEYS`` 登记；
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
import time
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
#: 0.7.1 = 0.6.9 的 44 个 + 0.7.0 token plan 五步向导的 11 个（confirm/step/auto_report 等）。
#: 0.7.8：+ ``token_plan.step_1..5`` / ``open_price_drawer`` / ``stop_share`` /
#: ``test_connectivity_inline`` / ``yield.tier`` / ``yield.control_console`` 等（#4/#10）。
EXPECTED_ACTION_CALL_KEYS = 72
#: ``Action(...)`` + ``copy_action(...)`` 全部可点动作 key（含 6 个复制动作：
#: access/account×3/bench/logs）。0.7.8：+1 ``agent.copy_prompt``（A2 提示词回流，
#: CR-20261208）；+1 ``receipts.refresh``（#9）；其余见上 = 78。
EXPECTED_TOTAL_KEYS = 78

#: 有 controller handler、但 views 里**没有动作入口**的键（审计 2026-12-13 P3）。
#: 选择「登记 + 说明」而不是删除：前三条都是**旧入口键**，删掉会让既有自动化与回归用例
#: （``tests/test_desktop_payout.py`` 8 处按 ``access.submit_payout`` 驱动、
#: ``tests/test_desktop_views.py`` 按 ``token_plan.open_access`` 断言 goto 语义）
#: 变成 KeyError —— 动作键在客户端是「只加不改」的内部面。
_HANDLERS_WITHOUT_ACTION_ENTRY = {
    "access.submit_payout":
        "收款提交旧键；实现仍被 account.submit_payout 复用，旧测试/脚本按它驱动",
    "account.enable_2fa":
        "F48 起界面只留「去控制台开启 2FA」；这条是说明式兜底，正常路径点不到",
    "token_plan.open_access":
        "旧二合一入口（已拆成 add_upstream + bind_node）；保留 stub 让旧调用拿到可读 goto 结论",
    "refresh":
        "顶栏「刷新」/F5 直接走 app.refresh()（异步 worker）；这条是等价的动作入口，"
        "供脚本与取证按 key 驱动，故保留",
    "token_plan.confirm_open":
        "v2 向导把「打开确认页」改成 controller 状态（token_plan_confirm），界面不再有独立按钮；"
        "保留 handler 供旧脚本按 key 驱动",
    "token_plan.step":
        "v2 向导的步骤入口是 token_plan.step_1..step_5；这条是旧脚本的「按 key 传步骤」入口，"
        "点界面走不到",
    "yield.apply_mode":
        "0.7.8 / #10 起档位是三张「点即切」的卡（yield.tier）；旧两步入口保留 handler 让旧脚本"
        "与 test_desktop_views 的 yield.apply_mode 用例继续能驱动，点界面走不到",
    "token_plan.save_price":
        "0.7.8 / #4 起第 4 步没有「保存本页三价」按钮：三价在行内弹窗（_open_price_drawer）里"
        "保存时由 app 直接调这条 handler；点界面走不到按钮位",
    "token_plan.apply_suggested_price":
        "0.7.8 / #4 起「填入建议价」按钮删除；弹窗里的「按照推荐价格」仍调这条 handler",
}

#: demo 快照 + onboarding_panel + update 变体都覆盖不到的键（账户绑定/恢复/引导入口）。
#: 这类动作的可见性依赖运行时状态（绑定失败、引导开关），仍必须被点击 smoke 覆盖。
_EXTRA_ACTIONS = (
    Action("account.bind_device", "在浏览器确认绑定"),
    Action("account.bind_device_cancel", "停止等待"),
    Action("account.bind_recover", "点此重试"),
    Action("account.open_web", "打开网页端"),
    Action("account.recover_open_web", "到网页端解绑后重新绑定"),
    Action("account.rerun_onboarding", "重新运行首次引导"),
    Action("account.copy_short_code", "复制绑定码"),
    Action("account.copy_verify_url", "复制验证链接"),
    # 清退态才出现的入口（demo 快照不是清退态）：nav="access"，点下去换页
    Action("token_plan.goto_access_reset", "去接入配置重新注册（清退恢复）", nav="access"),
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
    """实际可点动作：``Action(...)`` + ``copy_action(...)``（50）。"""
    return _literal_keys("Action", "copy_action")


def _nav_action_keys() -> set[str]:
    """带 ``nav=`` 的动作键：渲染层直接 ``show_view``，**不需要** controller handler。

    审计 P3 里 ``token_plan.goto_access_reset`` 就是这一类——它点了确实换页，
    只是不经过动作层（``djb_node/desktop/app.py::_render_action`` 的 nav 分支）。
    """
    tree = ast.parse(Path("djb_node/desktop/views.py").read_text(encoding="utf-8"))
    keys: set[str] = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id in ("Action", "copy_action")):
            continue
        nav = next((kw.value for kw in node.keywords if kw.arg == "nav"), None)
        if nav is None:
            continue
        try:
            target = ast.literal_eval(nav)
        except Exception:                            # noqa: BLE001 - 非字面量 nav
            continue
        if not target:
            continue
        try:
            key = str(ast.literal_eval(node.args[0]))
        except Exception:                            # noqa: BLE001 - 空 key（纯跳转卡片）
            continue
        if key:
            keys.add(key)
    return keys


def _entry_keys() -> set[str]:
    """动作层的**全部入口键**：不止 ``Action(...)``。

    另外三类入口在视图里是"控件 + 键字符串"，按字面量收集：
      * ``Table(activate="…")``（双击一行 = 一次动作）
      * ``Toggle(action="…")`` / ``Filter(action="…")``（开关键 / 下拉筛选）
      * ``app.py`` 里 ``_on_action("…")``（横幅「重新登录」、Esc 跳过引导…）
    """
    views_src = Path("djb_node/desktop/views.py").read_text(encoding="utf-8")
    app_src = Path("djb_node/desktop/app.py").read_text(encoding="utf-8")
    keys = set(_static_action_keys())
    keys |= set(re.findall(r'\baction="([A-Za-z0-9_.]+)"', views_src))
    keys |= set(re.findall(r'\bactivate="([A-Za-z0-9_.]+)"', views_src))
    keys |= set(re.findall(r'_on_action\(\s*"([A-Za-z0-9_.]+)"', app_src))
    return keys


def _view_actions(view: Any) -> list[Action]:
    """一个视图里**所有**可点动作：动作条 + 行级动作 + 字段行内按钮 + 步骤 tab。

    0.7.8（#4/#10）起动作入口不只在动作条上：
      * ``Row.actions`` —— 第 4 步模型行「设置三价 / 停止共享」、档位卡「切到 全速」；
      * ``Field.inline_action`` —— 第 2 步密钥行内「测试联通性」；
      * ``StepTab.action`` —— 顶部步骤条「① 绑定电脑 … ⑤ 开始共享」（字符串键，包成 Action 点）。
    """
    actions: list[Action] = list(view.actions)
    for table in ((view.table,) + tuple(view.tables)):
        if table is None:
            continue
        for row in table.rows:
            actions.extend(row.actions)
    for field in view.fields:
        if field.inline_action is not None:
            actions.append(field.inline_action)
    static_keys = set(_static_action_keys())
    for step in view.steps:
        # 只收 Action(...) 字面量清单里的 tab 键（① … ⑤）；「⑥ 贡献显示」是 #5 的动态入口，
        # 不在静态 Action 清单里（由 ``_contrib_actions`` 的 7 态动作覆盖第 6 屏）。
        if step.action and step.action in static_keys:
            actions.append(Action(step.action, step.label))
    return actions


def _all_demo_actions() -> list[Action]:
    actions: list[Action] = []
    for view in build_views(app_mod.demo_snapshot()).values():
        actions.extend(_view_actions(view))
    return actions


def _yield_control_off_actions() -> list[Action]:
    """#10（0.7.8）：接单控制开关关/过期时才有的「去网页端打开控制开关 ↗」。

    demo 快照的开关是开的（看不到这个键）→ 补一份 ``control_enabled=False`` 的变体。
    """
    sections = dict(app_mod.demo_snapshot().sections)
    data = dict(sections.get("yield") or {})
    data["control_enabled"] = False
    sections["yield"] = data
    return _view_actions(build_view("yield", Snapshot(sections=sections)))


def _onboarding_actions() -> list[Action]:
    actions: list[Action] = []
    for step in (1, 2, 3, 4):
        actions.extend(views_mod.onboarding_panel(step, bound=True, upstream_count=1).actions)
    return actions


def _token_plan_state_actions() -> list[Action]:
    """token plan 只在特定状态出现的动作（0.7.0 五步向导）。

    * ``confirm_open``：独立确认页 → ``token_plan.confirm_back`` / ``confirm_share``；
    * ``auto_report.enabled``：持续共享开着 → ``token_plan.disable_auto_report``
      （关着时是 ``enable_auto_report``，demo 快照已覆盖）。
    """
    actions: list[Action] = []
    base = dict(app_mod.demo_snapshot().sections)
    for confirm, auto in ((True, False), (False, True)):
        sections = dict(base)
        plan = dict(sections.get("token_plan") or {})
        plan["ui_v2"] = True
        plan["confirm_open"] = confirm
        plan["step"] = 5                     # 第 5 步才有上报/持续共享动作
        plan["step_explicit"] = True
        plan["auto_report"] = {"enabled": auto,
                               "text": "已开启持续共享" if auto else "未开启持续共享"}
        sections["token_plan"] = plan
        actions.extend(_view_actions(build_view("token_plan", Snapshot(sections=sections))))
    # #4（0.7.8）：第 2 步密钥行内「测试联通性」、第 4 步模型行「设置三价 / 停止共享」
    # 只在这两屏出现（demo 快照没有 ui_v2 步骤，看不到）。
    for step in (2, 4):
        sections = dict(base)
        plan = dict(sections.get("token_plan") or {})
        plan.update({
            "ui_v2": True, "step": step, "step_explicit": True, "confirm_open": False,
            "models": [{"model": "claude-opus-5", "upstream_id": "up_1",
                        "canonical": "claude-opus-5", "enabled": True,
                        "announceable": True}],
            "bids": {"rows": {"claude-opus-5": {"min_price": "2.00"}},
                     "vectors": {"claude-opus-5": {"price_in_cache_miss": "2.00",
                                                   "price_in_cache_hit": "0.20",
                                                   "price_out": "8.00"}}},
        })
        sections["token_plan"] = plan
        actions.extend(_view_actions(build_view("token_plan", Snapshot(sections=sections))))
    return actions


def _contrib_actions() -> list[Action]:
    """#5（0.7.8）：第 6 屏「贡献显示」7 态的动作（demo 快照没有 contrib，单独造）。"""
    actions: list[Action] = []
    base = dict(app_mod.demo_snapshot().sections)
    now = time.time()
    for state in ("sharing", "starting", "paused", "stopped", "expired", "gated",
                  "offline"):
        sections = dict(base)
        plan = dict(sections.get("token_plan") or {})
        plan.update({
            "ui_v2": True, "step": 6, "step_explicit": True, "confirm_open": False,
            "models": [{"model": "claude-opus-5", "upstream_id": "up_1",
                        "canonical": "claude-opus-5", "enabled": True,
                        "announceable": state != "gated"}],
            "auto_report": {"enabled": state == "sharing", "text": "已开启持续共享"},
            "report": {"state": "running" if state == "starting" else "ok", "text": ""},
            "contrib": {
                "started_at": now - 192, "published_at": now - 192,
                "expires_at": (now - 30) if state == "expired" else now + 108,
                "ttl_s": 120, "models": ["claude-opus-5"],
                "auto": state == "sharing", "paused": state == "paused",
                "stopped": state == "stopped",
            },
        })
        sections["token_plan"] = plan
        if state == "offline":
            sections["status"] = {"state": "stopped", "accepting": False}
        actions.extend(_view_actions(build_view("token_plan", Snapshot(sections=sections))))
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

    # nav 动作（``token_plan.goto_access_reset``）点下去是**换页**、不进 controller：
    # 不记录换页就会被判成「点了没反应」（页面确实变了，只是变的地方不在状态条上）。
    original_show_view = application.show_view

    def show_view(key: str) -> None:                   # noqa: ANN001 - 与产品签名一致
        recorder.effects.append("view:" + str(key))
        original_show_view(key)

    application.show_view = show_view                  # type: ignore[method-assign]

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
    nav_only = _nav_action_keys()          # nav 动作走 show_view，不需要 handler
    missing = [key for key in keys
               if key not in nav_only
               and "_act_" + key.replace(".", "_") not in handlers]
    assert missing == [], "这些动作没有 controller handler：" + repr(missing)


def test_every_handler_has_an_entry_or_is_registered_dead():
    """反向断言（审计 2026-12-13 P3）：handler 不许「没人能点到」还说不出为什么。

    正向（views → handler）由 ``test_static_action_keys_have_handlers`` 守住；这里守反向：
    controller 里每个 ``_act_*`` 都必须有 views 入口，**或**在 ``_DEAD_HANDLER_KEYS``
    登记（旧入口键，保留是为了不破既有自动化）。两条都做不到 = 真死代码，这里红。
    """
    source = Path("djb_node/desktop/controller.py").read_text(encoding="utf-8")
    handlers = sorted(set(re.findall(r"def (_act_[A-Za-z0-9_]+)\(", source)))
    entry_keys = _entry_keys()
    reachable = {"_act_" + key.replace(".", "_") for key in entry_keys}
    registered = {"_act_" + key.replace(".", "_")
                  for key in _HANDLERS_WITHOUT_ACTION_ENTRY}
    unregistered = [name for name in handlers
                    if name not in reachable and name not in registered]
    assert unregistered == [], (
        "这些 handler 既没有入口、也没登记进 _HANDLERS_WITHOUT_ACTION_ENTRY（死代码）："
        + repr(unregistered))
    # 登记表不许腐烂：键一旦有了入口，就必须从登记表里删掉（否则登记表变成垃圾桶）
    stale = [key for key in _HANDLERS_WITHOUT_ACTION_ENTRY if key in entry_keys]
    assert stale == [], "这些键已经有入口了，请从登记表删除：" + repr(stale)


def test_every_action_key_is_clicked_and_never_silent(tmp_path):
    application, _controller, recorder = _make_app(tmp_path)
    try:
        catalog = _unique([*_all_demo_actions(), *_onboarding_actions(),
                           *_token_plan_state_actions(), *_contrib_actions(),
                           *_yield_control_off_actions(), *_update_actions(),
                           *_EXTRA_ACTIONS])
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
