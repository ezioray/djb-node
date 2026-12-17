# SPDX-License-Identifier: Apache-2.0
"""REL-20261218-RM-088（0.7.6）：Token Plan 五步向导 UI 更新 + 本对话热修。

覆盖：
1. R3-F1 ``_host_of`` 无 scheme 裸串 → 固定占位（绝不回显成 hostname）；
2. R4-F1 worker 在 ``run_connectivity`` 之外抛错 → connectivity 落 fail（不粘「进行中」）；
3. ``account.bind_device`` 先判 ``_binding_key_invalid()`` → ``recover_binding()``；
4. ``_device_result`` 成功（approved + bound_node_id）→ 解除手动步骤锁（回推荐步）；
5. 五步向导：第 2 步 = 协议/请求地址/密钥（无价格输入）+ ① 测试联通 → ② 保存链接
   （未测通置灰 + reason「先测试联通」）；第 3 步展示全部模型；第 4 步逐模型三价；
   推荐步：测通未保存留第 2 步、已存模型未设价去第 3 步。
"""
from __future__ import annotations

from djb_node.desktop import views as vw
from djb_node.desktop.app import DesktopApp
from djb_node.desktop.controller import DesktopController
from djb_node.desktop.datasource import FakeDataSource
from tests.test_tokenplan_ui_v2_20261211 import _snapshot


def _core(view):
    return [a for a in view.actions if a.group == "当前步骤"]


# ─────────────────────────────────────────────── 1. R3-F1：无 scheme 裸串
def test_host_of_bare_string_is_placeholder_not_hostname():
    from djb_node.desktop.controller import _host_of

    heard = _host_of("sk-SECRET-123")
    assert heard == "（地址格式无法识别）"
    assert "sk-secret" not in heard.lower()
    # 有 scheme 的正常地址照旧
    assert _host_of("https://api.example.com/v1") == "api.example.com"


# ─────────────────────────────────────────────── 2. R4-F1：worker 外抛错
class _MiniApp:
    """只给 ``_apply_connectivity`` 用到的那几个属性（不建 Tk）。"""

    def __init__(self, controller: DesktopController) -> None:
        self._controller = controller
        self._connectivity_payload = {"base_url": "https://api.example.com/v1"}
        self._force_next_render = False
        self.toasts: list[tuple[str, bool]] = []

    def _toast(self, message: str, ok: bool = False) -> None:
        self.toasts.append((message, ok))

    def _render(self, view: object, force: bool = False) -> None:  # noqa: ARG002
        return None

    def _update_status(self) -> None:
        return None


def test_apply_connectivity_error_marks_failed_not_stuck_running():
    controller = DesktopController(FakeDataSource({
        "account": {"profile": {}, "security": {}, "note": ""},
        "access": {"binding": {"state": "unbound"}},
    }))
    controller.connectivity = {"state": "running", "text": "进行中：正在连接 api.example.com …",
                               "next": "", "at": "", "target": "api.example.com"}
    fake = _MiniApp(controller)
    DesktopApp._apply_connectivity(fake, None, RuntimeError("boom"))
    state = controller.connectivity_state()
    assert state["state"] == "fail"
    assert "联通测试中断" in state["text"]
    assert "① 测试联通" in state["next"]
    assert controller.message == state["text"]
    assert fake.toasts and fake.toasts[-1][1] is False


# ─────────────────────────────────────────────── 3. 设备码绑定先判密钥失效
def test_bind_device_recovers_invalid_key_before_starting_flow():
    calls: list[list[str]] = []
    controller = DesktopController(
        FakeDataSource({
            "account": {"profile": {}, "security": {"key_state": "revoked"}, "note": ""},
            "status": {"state": "paused", "reason": "credential_invalid"},
            "access": {"binding": {"state": "unbound"}},
        }),
        cli=lambda argv: calls.append(list(argv)) or {"ok": True})
    result = controller.action("account.bind_device")
    assert calls == [["auth", "--recover"]], "必须先 auth --recover，而不是拿旧钥发起设备码"
    assert result.ok is True
    assert controller.binding_recovery == ""


# ─────────────────────────────────────────────── 4. 设备码成功 → 回推荐步
def test_device_result_approved_resumes_token_plan_auto():
    from djb_node import device_flow as df

    controller = DesktopController(FakeDataSource({
        "account": {"profile": {}, "security": {}, "note": ""},
        "access": {"binding": {"state": "unbound"}},
    }))
    controller.token_plan_step = 4
    controller.token_plan_step_explicit = True
    controller.token_plan_show_all = True

    flow = df.DeviceFlow(state="approved", device_code="dc")
    flow.bound_node_id = "n_1"
    flow.user_code = "U1"
    result = controller._device_result(flow)  # noqa: SLF001 - 与既有测试同口径
    assert result.ok is True
    assert controller.token_plan_step_explicit is False
    assert controller.token_plan_step == 0
    assert controller.token_plan_show_all is False


# ─────────────────────────────────────────────── 5. 五步向导 UI
def test_step2_has_no_price_input_and_ordered_test_then_save():
    view = vw._token_plan(_snapshot(step=2, step_explicit=True))
    keys = [f.key for f in view.fields]
    assert "min_price" not in keys
    assert "price_out" not in keys
    assert "connectivity_state" in keys
    core = _core(view)
    assert [a.key for a in core] == ["token_plan.test_connectivity",
                                     "token_plan.discover"]
    assert core[0].primary is True and core[1].primary is False
    assert core[0].label == "① 测试联通"
    assert core[1].label == "② 保存链接"
    # 还没测通（idle）→ ② 保存链接置灰 + reason
    assert core[1].enabled is False
    assert "先测试联通" in core[1].reason


def test_step2_save_link_enabled_after_connectivity_ok():
    view = vw._token_plan(_snapshot(step=2, step_explicit=True,
                                    connectivity={"state": "ok", "text": "联通正常"}))
    core = _core(view)
    discover = next(a for a in core if a.key == "token_plan.discover")
    assert discover.enabled is True
    assert discover.reason == ""


def test_step3_models_table_primary_is_price_drawer():
    view = vw._token_plan(_snapshot(step=3, step_explicit=True))
    assert "min_price" not in [f.key for f in view.fields]
    core = _core(view)
    assert core[0].key == "token_plan.open_price_drawer"


def test_wizard_step_names_are_owner_final():
    view = vw._token_plan(_snapshot(step=2, step_explicit=True))
    step_field = next(f for f in view.fields if f.key == "wizard_step")
    assert step_field.value == "第 2 / 5 步 · 连接模型服务"
    labels = {a.key: a.label for a in view.actions}
    assert labels["token_plan.step_3"] == "③ 展示全部模型"
    assert labels["token_plan.step_4"] == "④ 逐模型设置价格"


def test_recommend_step_stays_on_step2_until_save_link():
    rec = vw._recommend_token_plan_step
    assert rec(retired=False, bound=True, has_upstream=False, connectivity_ok=True,
               row_count=0, priced=0) == 2
    assert rec(retired=False, bound=True, has_upstream=True, connectivity_ok=True,
               row_count=3, priced=0) == 3
    assert rec(retired=False, bound=True, has_upstream=True, connectivity_ok=True,
               row_count=3, priced=1) == 4
    assert rec(retired=False, bound=True, has_upstream=True, connectivity_ok=True,
               row_count=3, priced=3) == 5
