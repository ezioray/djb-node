# SPDX-License-Identifier: Apache-2.0
"""审计 2026-12-13 P1-1 / P1-2：重新登录的「成功」定义，与首跑引导第 2 步的按钮口径。

P1-1（真窗口复现）
==================
横幅「重新登录」→ 设备码路径**刚派发**就播报「已重新登录，已回到「…」」并清空
``_return_view``；可浏览器里还没点确认，横幅原样挂着（= 客户被通知了一次没发生的成功）。
根因：``_on_action`` 把 ``account.bind_device``（异步派发，``effect="refresh"``，ok=True）
和 ``account.bind``（同步换密钥，ok=True 才是真绑上）并列当登录成功。
修法：派发不算成功；设备流程的**完成态**回调 ``_apply_device`` 才是唯一出口。

P1-2（首跑引导第 2 步）
======================
旧实现固定挂 ``account.bind``（弹「粘贴绑定码」输入框）却写「在浏览器确认绑定」——
既不打开浏览器，设备码开关关着时客户手里也没有任何码，等于卡死。
修法：与账户页同一口径（``views.account`` 里 ``device_on and can_bind`` 那一段），
按设备码开关选键与文案，且一页仍只有一个主按钮。
"""
from __future__ import annotations

from typing import Any

import pytest

from djb_node.desktop import app as app_mod
from djb_node.desktop import views as views_mod
from djb_node.desktop.controller import ActionResult, DesktopController
from djb_node.desktop.datasource import FakeDataSource
from tests import tk_support


class _Toasts:
    def __init__(self) -> None:
        self.items: list[tuple[str, bool]] = []

    def __call__(self, message: str, *, ok: bool = True) -> None:
        self.items.append((str(message), bool(ok)))

    def texts(self) -> list[str]:
        return [text for text, _ok in self.items]


class _Env:
    def __init__(self, tmp_path: Any) -> None:
        source = FakeDataSource(dict(app_mod.demo_snapshot().sections), source="test")
        self.controller = DesktopController(source, drafts={})
        self.controller.ask_code = lambda: None        # 绑定码输入框：测试里直接取消
        self.root = tk_support.new_root()
        self.root.geometry("1200x800")
        self.app = app_mod.DesktopApp(self.controller, root=self.root, prefs_home=tmp_path)
        self.toasts = _Toasts()
        self.refreshes: list[Any] = []
        # 状态条 / 异步刷新 / 弹窗全部换成记录器：断言只关心「说了什么」，不关心画到哪
        self.app._toast = self.toasts                          # noqa: SLF001
        self.app._open_url = lambda url: None                  # noqa: SLF001
        self.app._open_dir = lambda path: None                 # noqa: SLF001
        self.app._request_refresh_async = (                    # noqa: SLF001
            lambda keys=None: self.refreshes.append(keys))
        self.app._confirm = lambda _message: False             # noqa: SLF001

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


def _stub_action(env: _Env, result: ActionResult) -> None:
    """把 controller.action 换成「无论什么动作都返回这条结果」的替身。"""
    env.controller.action = (                              # type: ignore[method-assign]
        lambda key, *, confirm=None: result)


# ── P1-1：派发 ≠ 登录成功
def test_device_dispatch_does_not_report_a_successful_login(env: _Env) -> None:
    """派发设备码只该说「正在申请」，不许回原页、不许播报「已重新登录」。"""
    app = env.app
    app.show_view("receipts")
    app._return_view = "receipts"                          # noqa: SLF001 - 模拟横幅刚记下原页
    _stub_action(env, ActionResult("正在向云端申请设备码…（可以继续操作）",
                                   effect="refresh"))

    app._on_action("account.bind_device")                  # noqa: SLF001
    env.root.update()

    assert env.controller.view == "receipts", "派发阶段就把客户甩回原页 = 假装登录成功"
    assert app._return_view == "receipts", "原页被提前消费，完成态就无处可回"   # noqa: SLF001
    assert not [text for text in env.toasts.texts() if "已重新登录" in text], (
        "浏览器里还没点确认，就说「已重新登录」——审计 P1-1 的原始症状")


def test_device_completion_does_return_to_the_page(env: _Env) -> None:
    """完成态（``_apply_device``）才是回原页的出口——修完不许把这条路也堵掉。"""
    app = env.app
    app.show_view("account")
    app._return_view = "receipts"                          # noqa: SLF001

    app._apply_device(ActionResult("绑定完成", ok=True))    # noqa: SLF001
    env.root.update()

    assert env.controller.view == "receipts"
    assert app._return_view == ""                          # noqa: SLF001
    assert any("已重新登录" in text for text in env.toasts.texts())
    assert env.refreshes, "完成态要拉一次账户/总览/接入的数据（旧行为，不许回退）"


def test_sync_bind_code_success_still_returns_at_once(env: _Env) -> None:
    """``account.bind`` 是同步换密钥：ok=True 就是真绑上了，仍然立即回原页。"""
    app = env.app
    app.show_view("account")
    app._return_view = "receipts"                          # noqa: SLF001
    _stub_action(env, ActionResult("绑定成功", ok=True, effect="reload"))

    app._on_action("account.bind")                         # noqa: SLF001
    env.root.update()

    assert env.controller.view == "receipts"
    assert app._return_view == ""                          # noqa: SLF001


def test_bind_failure_keeps_the_page_and_the_note(env: _Env) -> None:
    """绑定没成功：留在原地，原页记着（下次成功还能回）。"""
    app = env.app
    app.show_view("account")
    app._return_view = "earnings"                          # noqa: SLF001
    _stub_action(env, ActionResult("绑定没成功：短码过期", ok=False))

    app._on_action("account.bind")                         # noqa: SLF001
    env.root.update()

    assert env.controller.view == "account"
    assert app._return_view == "earnings"                  # noqa: SLF001


# ── P1-2：引导第 2 步的按钮跟着设备码开关走
def _keys(panel: views_mod.OnboardingPanel) -> list[str]:
    return [action.key for action in panel.actions]


def test_onboarding_step_two_opens_the_browser_when_device_flow_is_on() -> None:
    panel = views_mod.onboarding_panel(2, bound=True, upstream_count=1, device_on=True)
    assert "account.bind_device" in _keys(panel)
    assert "account.bind" not in _keys(panel), "开关开着还让客户手输码 = 口径回到审计前"
    label = next(action.label for action in panel.actions if action.key == "account.bind_device")
    assert "浏览器" in label
    # 一页一个主按钮：第 2 步的主按钮仍是「下一步」
    primaries = [action.key for action in panel.actions if action.primary]
    assert primaries == ["onboarding.next"]


def test_onboarding_step_two_says_manual_code_when_device_flow_is_off() -> None:
    panel = views_mod.onboarding_panel(2, bound=True, upstream_count=1, device_on=False)
    keys = _keys(panel)
    assert "account.bind" in keys and "account.bind_device" not in keys
    label = next(action.label for action in panel.actions if action.key == "account.bind")
    assert "手输" in label, "走手输码这条路，按钮就得照实写（旧文案「在浏览器确认绑定」是假的）"
    assert [action.key for action in panel.actions if action.primary] == ["onboarding.next"]


def test_onboarding_other_steps_are_unchanged() -> None:
    for step in (1, 3):
        panel = views_mod.onboarding_panel(step, bound=True, upstream_count=1)
        assert "account.bind" not in _keys(panel)
        assert "account.bind_device" not in _keys(panel)


def test_controller_passes_the_device_switch_through() -> None:
    controller = DesktopController(FakeDataSource(dict(app_mod.demo_snapshot().sections)))
    controller.onboarding_step = 2                          # 固定在第 2 步，断言才确定
    controller.onboarding_visible = lambda: True            # type: ignore[method-assign]
    controller.device_flow_enabled = lambda: True           # type: ignore[method-assign]
    assert "account.bind_device" in _keys(controller.onboarding_panel())
    controller.device_flow_enabled = lambda: False          # type: ignore[method-assign]
    assert "account.bind" in _keys(controller.onboarding_panel())
    assert "account.bind_device" not in _keys(controller.onboarding_panel())
