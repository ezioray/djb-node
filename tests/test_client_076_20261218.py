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
    # 0.7.8 / #4：第 4 步改「模型清单一屏」+ 行内「设置三价」；第 3 步的主操作是去第 4 步
    view = vw._token_plan(_snapshot(step=3, step_explicit=True))
    assert "min_price" not in [f.key for f in view.fields]
    core = _core(view)
    assert core[0].key == "token_plan.goto_step_4"
    step4 = vw._token_plan(_snapshot(step=4, step_explicit=True))
    assert "price_out" not in [f.key for f in step4.fields]
    assert all(row.actions and row.actions[0].key == "token_plan.open_price_drawer"
               for row in step4.table.rows) or not step4.table.rows


def test_wizard_step_names_are_owner_final():
    # 0.7.8 / #4：步骤名改由顶部 tab + 每屏标题承载（「第 N 步 · 标题」取代 wizard_step 字段）
    view = vw._token_plan(_snapshot(step=2, step_explicit=True))
    assert view.heading == "第 2 步 · 连接模型服务"
    assert [step.label for step in view.steps] == [
        "① 绑定电脑", "② 连接模型服务", "③ 展示全部模型", "④ 逐模型设置价格", "⑤ 开始共享"]
    assert [step.action for step in view.steps] == [
        "token_plan.step_" + str(index) for index in range(1, 6)]
    assert [step.active for step in view.steps] == [False, True, False, False, False]
    assert view.table is not None and "wizard_step" not in [f.key for f in view.fields]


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


# ───────────────────────────────────── 6. 2026-12-18 真机：恢复失败态不叠字/不炸版
def test_recovery_failure_with_cli_message_does_not_double_prefix():
    """CLI「自动恢复失败：…；下一步：…」不得与本页模板叠字（0.7.6 真机）。"""
    from djb_node.desktop.datasource import ProviderError

    def cli(argv):
        raise ProviderError("自动恢复失败：这台电脑的节点身份在云端存在冲突；"
                            "下一步：重试一次，或到网页端解绑后重新绑定")

    controller = DesktopController(FakeDataSource({
        "account": {"profile": {}, "security": {}, "note": ""},
        "access": {"binding": {"state": "unbound"}},
    }), cli=cli)
    result = controller.action("account.bind_recover")
    assert result.ok is False
    assert result.message == ("自动恢复失败：这台电脑的节点身份在云端存在冲突；"
                              "点此重试 / 到网页端解绑后重新绑定")
    assert result.message.count("自动恢复失败") == 1
    assert "下一步" not in result.message
    assert controller.binding_recovery_reason == "这台电脑的节点身份在云端存在冲突"


def test_recovery_failed_blocked_actions_use_short_reason_only():
    """同一条长 reason 不许在 3 个置灰入口旁各渲一列（真机炸版）。"""
    controller = DesktopController(FakeDataSource({
        "account": {"profile": {}, "security": {"node_id": "n_1"}, "note": ""},
        "access": {"binding": {"state": "unbound"}},
    }))
    controller.binding_recovery = "failed"
    controller.binding_recovery_reason = "这台电脑的节点身份在云端存在冲突"
    view = controller.show("account")
    assert view.plain_text().count("自动恢复失败") == 1
    for key in ("account.bind", "account.logout"):
        act = next(a for a in view.actions if a.key == key)
        assert act.enabled is False
        assert "自动恢复失败" not in act.reason
        assert "节点密钥待恢复" in act.reason


# ───────────────────────────────────── 7. 2026-12-18 真机：桌面进程日志落盘
def test_setup_desktop_logging_writes_desktop_start_and_action_events(tmp_path):
    """桌面进程从未调 setup_logging → desktop.* 全丢（djb.log 只有 daemon 的）。"""
    import logging

    from djb_node.desktop.app import _setup_desktop_logging
    from djb_node.logging_setup import LOGGER_NAME, event

    logger = logging.getLogger(LOGGER_NAME)
    old_handlers = list(logger.handlers)
    old_level = logger.level
    try:
        home = tmp_path / "home"
        _setup_desktop_logging(str(home), False, "overview")
        event("desktop.action.start", action="refresh")
        text = (home / "logs" / "djb.log").read_text(encoding="utf-8")
        assert "desktop.start" in text
        assert "desktop.action.start" in text
    finally:
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            try:
                handler.close()
            except Exception:                     # noqa: BLE001
                pass
        for handler in old_handlers:
            logger.addHandler(handler)
        logger.setLevel(old_level)


def test_setup_desktop_logging_demo_does_not_touch_the_real_log(tmp_path):
    from djb_node.desktop.app import _setup_desktop_logging

    home = tmp_path / "demo-home"
    _setup_desktop_logging(str(home), True, "overview")
    assert not (home / "logs" / "djb.log").exists()


# ───────────────────────────────────── 8. 2026-12-18 真机：检查更新完成后状态条不回退
def test_update_check_result_updates_controller_message_so_status_line_is_not_stale():
    """worker 结束只写 last_update、不改 message → 120 s 后状态条回退成「正在检查更新…」。"""
    from djb_node.desktop.controller import DesktopController
    from djb_node.desktop.datasource import FakeDataSource

    class _Manager:
        def check(self):
            return {"state": "no_source", "current_version": "0.7.6"}

        def apply(self):
            return {"installed": False, "state": "no_source", "message": "没有更新清单"}

    controller = DesktopController(FakeDataSource({"status": {"state": "online"}}),
                                   cli=None, update_factory=lambda: _Manager())
    controller.update_via = lambda kind: True             # 有异步通道：先回「正在检查…」
    pending = controller.action("update.check")
    assert "正在检查更新" in pending.message
    assert controller.message == pending.message

    action = controller.run_update_check()                # worker 线程跑完
    assert controller.message == action.message
    assert "暂无更新源" in controller.message
    assert "正在检查更新" not in controller.message
    assert "正在检查更新" not in controller.status_line()

    applied = controller.run_update_apply()
    assert controller.message == applied.message
    assert "未安装：" in controller.message


# ───────────────────────────── 9. 2026-12-18 真机：Agent 接入空态用占位，不把「未设置」当值
def test_agent_empty_url_fields_use_placeholder_not_value():
    """空地址原来预填「未设置」当字段值 → 点「保存上行地址」被 validate_url 拒（F-05 真机）。"""
    from djb_node.desktop.datasource import Snapshot

    empty = Snapshot({"agent": {"upstream": {"openai": "", "anthropic": ""},
                                "downlink": {"url": "", "token": "—"}, "note": ""}})
    fields = {field.key: field for field in vw.build_view("agent", empty).fields}
    for key in ("openai_base_url", "anthropic_base_url"):
        assert fields[key].value == ""
        assert fields[key].placeholder == "未设置"
    assert "未设置" not in fields["openai_base_url"].value

    filled = Snapshot({"agent": {"upstream": {"openai": "https://api.openai.com/v1",
                                              "anthropic": ""},
                                 "downlink": {}, "note": ""}})
    fields2 = {field.key: field for field in vw.build_view("agent", filled).fields}
    assert fields2["openai_base_url"].value == "https://api.openai.com/v1"
    assert fields2["anthropic_base_url"].value == ""
