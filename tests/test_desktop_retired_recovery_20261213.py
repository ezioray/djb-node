# SPDX-License-Identifier: Apache-2.0
"""审计 2026-12-13 P1-3 / P1-4：清退后的恢复入口不许自锁，死文案不许指向不存在的按钮。

P1-3（自锁）
============
``stop()`` 按既有语义把 ``reason`` 清成 ``None``（"停了"不是暂停原因）。于是
``retired`` / ``account_frozen`` 这类**云端终态**在进程退出后就丢了：客户再打开客户端，
「接入配置」页只剩「节点进程未运行」，``access.reset_node``（重新注册这台机器）永远置灰
—— 既看不到真因，也点不动唯一的恢复入口。

修法（只加不改）：``Snapshot.last_reason`` 记住**停机时的那个结论**，只在 ``state ==
"stopped"`` 且原因属于 :data:`djb_node.state.TERMINAL_REASONS` 时回退展示。
``djb status --json`` 增 ``last_reason`` / ``last_reason_label`` / ``last_next_step``
三个字段，既有字段的值一个没动；``reason`` / ``is_accepting()`` 语义保持原样。

P1-4（死文案）
==============
两级排障文案都让客户「点「启动节点」」，可全仓 grep 只有文案、**没有**这颗按钮
（桌面启动早已自动 ``bootstrap.start_daemon``）。改成两条真能走的路。
"""
from __future__ import annotations

from typing import Any

import pytest

from djb_node import cli as cli_module
from djb_node import facts
from djb_node.desktop import views as views_mod
from djb_node.desktop.access import AccessConfig
from djb_node.desktop.datasource import LocalDataSource
from djb_node.state import NEXT_STEP, TERMINAL_REASONS, Snapshot, StateMachine
from djb_node.util import utcnow


def _machine(state: str = "starting", reason: str | None = None) -> StateMachine:
    return StateMachine(Snapshot(state=state, reason=reason, since=utcnow()))


# ── P1-3：终态原因跨 stop 存活
def test_terminal_reasons_are_exactly_the_cloud_verdicts() -> None:
    """登记表要窄：只有「进程停了也不会自愈」的云端结论才算终态。"""
    assert TERMINAL_REASONS == ("retired", "account_frozen")
    for reason in TERMINAL_REASONS:
        assert reason in facts.PAUSE_REASONS, "终态原因必须是状态机认得的原因"
        assert NEXT_STEP.get(reason), "终态必须带下一步（否则恢复入口没指引）"


def test_stop_keeps_last_reason_but_still_clears_reason() -> None:
    machine = _machine()
    machine.start()
    machine.pause("retired")
    machine.stop()

    snapshot = machine.snapshot
    assert snapshot.state == "stopped"
    assert snapshot.reason is None, "既有语义：停机后 reason 必须还是 None（旧读方靠它判「没在跑」）"
    assert snapshot.last_reason == "retired", "终态被停机清掉 = 恢复入口自锁（P1-3）"
    assert snapshot.is_accepting() is False
    # 既有映射没动（stopped → unbound），last_reason 不许改这里的行为
    assert snapshot.runtime_state() == "unbound"


def test_last_reason_survives_a_restart_roundtrip() -> None:
    machine = _machine()
    machine.start()
    machine.pause("retired")
    machine.stop()
    raw = machine.snapshot.to_dict()
    assert raw["last_reason"] == "retired"

    revived = Snapshot.from_dict(raw)
    assert revived.last_reason == "retired" and revived.reason is None
    assert revived.to_dict() == raw, "to_dict/from_dict 往返不许丢字段"


def test_new_conclusion_clears_the_old_terminal_reason() -> None:
    """重新开始接单 = 有了新结论，旧的「已清退」不许再冒充当前状态。"""
    machine = _machine()
    machine.start()
    machine.pause("retired")
    machine.stop()
    machine.restore(Snapshot(state="stopped", since=utcnow(), last_reason="retired"))
    assert machine.snapshot.last_reason == "retired", "restore 读回不许把 last_reason 丢掉"
    machine.start()
    assert machine.snapshot.last_reason is None


def test_restore_keeps_last_reason_when_it_normalizes_a_bogus_reason() -> None:
    machine = _machine()
    bogus = Snapshot(state="paused", reason="bogus",   # type: ignore[arg-type]
                    last_reason="retired")
    machine.restore(bogus)
    assert machine.snapshot.reason is None, "非法原因照旧被清掉（既有语义）"
    assert machine.snapshot.last_reason == "retired"


def test_stop_without_a_conclusion_records_nothing() -> None:
    machine = _machine()
    machine.start()
    machine.stop()
    assert machine.snapshot.last_reason is None


def test_pause_reason_is_still_reported_while_running() -> None:
    """运行中的终态（daemon 还在跑、已被清退）走原来的 reason 通路，不许被 last_reason 顶掉。"""
    machine = _machine()
    machine.start()
    machine.pause("retired")
    assert machine.snapshot.reason == "retired"
    assert machine.snapshot.last_reason is None


# ── P1-3：status --json 透出 last_reason（只加字段）
def _offline_payload(tmp_path: Any, machine: StateMachine) -> dict[str, Any]:
    from djb_node.config import Paths, save_config
    from djb_node.store import Store

    paths = Paths(str(tmp_path / "home"))
    paths.prepare()
    save_config(paths, cli_module.ClientConfig())
    store = Store.create(paths.db_file, version=facts.CLIENT_VERSION)
    store.set_kv("daemon_state", machine.snapshot.to_dict())
    try:
        return cli_module._offline_status(paths, store)
    finally:
        close = getattr(store, "close", None)
        if callable(close):
            close()


def test_status_json_carries_the_terminal_reason_and_its_next_step(tmp_path: Any) -> None:
    machine = _machine()
    machine.start()
    machine.pause("retired")
    machine.stop()
    payload = _offline_payload(tmp_path, machine)

    assert payload["state"] == "stopped"            # 既有字段不变
    assert payload["reason"] is None                # 既有字段不变
    assert payload["last_reason"] == "retired"      # 新增：终态透出
    assert payload["last_reason_label"] == "已清退"
    assert "重新注册" in payload["last_next_step"]
    assert "重新注册" in payload["next_step"], "停机态的下一步要给恢复入口，不是「再启动一次」"


def test_status_json_does_not_carry_a_non_terminal_reason(tmp_path: Any) -> None:
    machine = _machine()
    machine.start()
    machine.pause("user_paused")
    machine.stop()
    payload = _offline_payload(tmp_path, machine)

    assert payload["last_reason"] is None, "用户暂停这类原因不属于终态，停机后不该再挂出来"
    assert payload["next_step"] == "djb start 启动 daemon"


# ── P1-3：桌面诊断只在终态回退
def _diag(info: dict[str, Any]) -> dict[str, Any]:
    source = LocalDataSource(home="/tmp/djb-node-fix-no-such-home", boot={})
    return source._daemon_diag(info)                # noqa: SLF001 - 这一层就是被测单元


def test_daemon_diag_restores_a_terminal_reason_after_stop() -> None:
    diag = _diag({"daemon_running": False, "state": "stopped", "reason": None,
                  "reason_label": "daemon 未运行", "last_reason": "retired",
                  "last_reason_label": "已清退", "next_step": "djb start 启动 daemon"})
    assert diag["running"] is False
    assert diag["reason_code"] == "retired", "界面按 reason_code 分支，这里一空恢复入口就置灰"
    assert "已清退" in diag["reason"]
    assert "重新注册" in diag["next_step"]


def test_daemon_diag_ignores_non_terminal_carried_reasons() -> None:
    diag = _diag({"daemon_running": False, "state": "stopped", "reason": None,
                  "reason_label": "daemon 未运行", "last_reason": "user_paused"})
    assert diag["reason_code"] == ""
    assert "已清退" not in diag["reason"]


def test_daemon_diag_prefers_the_live_reason_over_the_carried_one() -> None:
    diag = _diag({"daemon_running": True, "state": "paused", "reason": "account_frozen",
                  "reason_label": "账户已冻结", "last_reason": "retired"})
    assert diag["reason_code"] == "account_frozen", "在跑就以当前结论为准"


# ── P1-3：恢复入口真的可点
def _access_view(daemon: dict[str, Any]) -> views_mod.View:
    import dataclasses

    from djb_node.desktop.app import demo_snapshot

    snapshot = demo_snapshot()
    sections = dict(snapshot.sections)
    sections["access"] = {**dict(sections.get("access") or {}), "daemon": dict(daemon)}
    return views_mod.build_view("access", dataclasses.replace(snapshot, sections=sections))


def _action(view: views_mod.View, key: str) -> views_mod.Action:
    return next(action for action in view.actions if action.key == key)


def test_reset_node_is_clickable_after_a_stopped_retired() -> None:
    """审计原症状：清退 + 停机 ⇒「重新注册这台机器」永远置灰，客户无路可走。"""
    diag = _diag({"daemon_running": False, "state": "stopped", "reason": None,
                  "reason_label": "daemon 未运行", "last_reason": "retired",
                  "last_reason_label": "已清退"})
    action = _action(_access_view(diag), "access.reset_node")
    assert action.enabled is True
    assert action.reason == ""


def test_reset_node_stays_greyed_for_a_plain_stop() -> None:
    diag = _diag({"daemon_running": False, "state": "stopped", "reason": None,
                  "reason_label": "daemon 未运行"})
    action = _action(_access_view(diag), "access.reset_node")
    assert action.enabled is False
    assert "节点进程未运行" in action.reason


# ── P1-4：文案不再指向不存在的「启动节点」
@pytest.mark.parametrize("running", [False])
def test_access_reset_reason_does_not_point_at_a_missing_button(running: bool) -> None:
    diag = _diag({"daemon_running": running, "state": "stopped", "reason": None,
                  "reason_label": "daemon 未运行"})
    reason = _action(_access_view(diag), "access.reset_node").reason
    assert "节点进程未运行" in reason, "既有测试按这句做前缀断言，不许改没"
    # 审计 P1-4：旧文案是「先启动节点（…）」——界面里根本没有这颗按钮
    assert "先启动节点" not in reason
    assert "「启动节点」" not in reason
    assert "djb start" in reason or "自动启动节点" in reason


def test_node_id_next_step_does_not_point_at_a_missing_button(tmp_path: Any) -> None:
    source = LocalDataSource(home=tmp_path / "home", boot={})
    levels = source._node_id_diag(AccessConfig(), {}, "")     # noqa: SLF001 - 被测单元
    cred = next(level for level in levels if level["level"].startswith("本机凭据"))
    assert cred["ok"] is False
    assert "点「启动节点」" not in cred["next_step"], "审计 P1-4：这颗按钮不存在"
    assert ("djb start" in cred["next_step"]
            or "自动启动节点" in cred["next_step"]), "总要给一条真能走的路"
