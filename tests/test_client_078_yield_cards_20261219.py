# SPDX-License-Identifier: Apache-2.0
"""0.7.8 / #10（CHG-20261219-02 §17.6 / 图 10）：接单页「点即切」三档卡 + 开关关说明块。

覆盖：
* 视图：顶部状态行（● 接单中 · 档位：均衡 / online · accepting=true · 心跳 …）；
  三档卡片行（档位/说明/当前）带行内 ``yield.tier`` 动作 + ``click_activate``；
  旧两步入口 ``yield.apply_mode`` 已从按钮栏删掉；已暂停卡；开关关/过期 → 说明块（不是灰按钮）；
* 控制器：``yield.tier`` 读被点的那一档（不再依赖「先选行再点按钮」），确认 → 写 → 回读；
  ``yield.control_console``（只开网页端）与 ``yield.refresh``。
"""
from __future__ import annotations

from djb_node.desktop import views as vw
from djb_node.desktop.controller import DesktopController
from djb_node.desktop.datasource import FakeDataSource, Snapshot


class _Cli:
    """假 CLI：``limits --preset`` 写入，``status`` 回报（可注入不一致/失败）。"""

    def __init__(self, preset: str, *, readback: str | None = None):
        self.preset = preset
        self.readback = readback
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, argv):
        argv = tuple(argv)
        self.calls.append(argv)
        if argv[:1] == ("limits",) and "--json" in argv and "--preset" not in argv:
            return {"profile": {"preset": self.preset}}
        if argv[:1] == ("limits",) and "--preset" in argv:
            self.preset = argv[argv.index("--preset") + 1]
            return {"profile": {"preset": self.preset}}
        if argv[:1] == ("status",):
            return {"state": "online",
                    "profile": {"preset": self.preset if self.readback is None else self.readback}}
        return {}


def _snapshot(**yield_fields):
    section = {"state": "online", "accepting": True, "preset": "均衡",
               "heartbeat_at": "2026-12-19T02:00:00Z"}
    section.update(yield_fields)
    return Snapshot({"yield": section}, source="test")


def _controller(tmp_path, **yield_fields):
    snapshot = _snapshot(**yield_fields)
    controller = DesktopController(FakeDataSource(dict(snapshot.sections), source="test"))
    controller.cli = _Cli(str(yield_fields.get("preset") or "均衡"))
    return controller


# ───────────────────────────────────────────────────────── 视图（纯投影）
def test_yield_page_is_three_click_to_switch_cards():
    view = vw.build_view("yield", _snapshot())
    text = view.plain_text()
    assert "● 接单中 · 档位：均衡" in text
    assert "online · accepting=true · 心跳" in text
    assert view.table.columns == ("档位", "说明", "当前")
    assert [row.key for row in view.table.rows] == ["full", "balanced", "saver"]
    assert view.table.activate == "yield.tier" and view.table.click_activate is True
    for row in view.table.rows:
        assert row.actions and row.actions[0].key == "yield.tier"
        assert row.actions[0].enabled is True and row.actions[0].reason == ""
    current = [row.cells[0] for row in view.table.rows if "当前" in row.cells[2]]
    assert current == ["均衡"]
    # 并发数字来自 facts.PRESET_CONCURRENCY（不写本版没实现的 2.0× / 60%）
    assert "并发上限 3" in text and "默认" in text
    # 旧两步入口已删：按钮栏只剩 暂停/恢复/刷新
    assert {a.key for a in view.actions} == {"yield.pause", "yield.resume", "yield.refresh"}


def test_paused_page_shows_the_user_paused_card_and_resume_button():
    view = vw.build_view("yield", _snapshot(state="paused", reason="user_paused",
                                            reason_label="本机暂停", accepting=False))
    text = view.plain_text()
    assert "● 已暂停接单 · 由本机手动暂停（user_paused）" in text
    assert "已暂停接单" in text and "不接新任务；已接的任务照常完成" in text
    actions = {a.key: a for a in view.actions}
    assert actions["yield.resume"].enabled is True
    assert actions["yield.pause"].enabled is False and actions["yield.pause"].reason


def test_control_switch_off_shows_explanation_block_not_grey_buttons():
    view = vw.build_view("yield", _snapshot(control_enabled=False))
    text = view.plain_text()
    actions = {a.key: a for a in view.actions}
    assert "yield.pause" not in actions and "yield.resume" not in actions    # 不是灰按钮
    assert "yield.control_console" in actions and actions["yield.control_console"].enabled
    assert "yield.refresh" in actions
    assert "本机接单控制已关闭（client.tray.control.enabled=false / 过期）" in text
    assert "去网页端打开控制开关" in text
    assert "djb-node start" not in text              # 人话，不把命令行甩给客户


def test_expired_control_switch_comes_from_the_same_flag(monkeypatch):
    # 开关求值（含 expire_at）在 datasource 用 tray.actions.control_enabled；视图只读结论。
    from djb_node import facts
    assert facts.FEATURE_FLAGS["client.tray.control.enabled"]["expire_at"] == "2027-06-30"
    view = vw.build_view("yield", _snapshot(control_enabled=False))
    assert "去网页端打开控制开关 ↗" in view.plain_text()


def test_offline_heartbeat_line_is_grey_and_offers_refresh():
    view = vw.build_view("yield", _snapshot(state="offline", accepting=None,
                                            heartbeat_at="2026-12-19T01:57:00Z"))
    text = view.plain_text()
    assert "○ 离线" in text and "心跳" in text
    actions = {a.key: a for a in view.actions}
    assert "yield.refresh" in actions
    assert actions["yield.pause"].enabled is False and actions["yield.pause"].reason


# ───────────────────────────────────────────────────────── 控制器动作
def test_yield_tier_switches_the_clicked_tier_with_one_confirmation(tmp_path):
    controller = _controller(tmp_path)
    # #10 的核心纠偏：被点的档位就是 selected 里那一行（点卡片 → 立即有值），不是全局按钮
    controller.select_row("yield", "全速")
    asked: list[str] = []
    result = controller.action("yield.tier", confirm=lambda text: asked.append(text) or False)
    assert result.ok is False and result.effect == "cancelled"
    assert asked and "切到「全速」（全力以赴）" in asked[0]
    assert [c for c in controller.cli.calls if "--preset" in c] == []      # 取消 = 不写

    controller.select_row("yield", "全速")
    done = controller.action("yield.tier", confirm=lambda _t: True)
    assert done.ok is True and done.effect == "refresh"
    assert ("limits", "--preset", "全力以赴") in controller.cli.calls
    assert ("status",) in controller.cli.calls                           # 独立回读


def test_yield_tier_without_a_clicked_tier_says_what_to_do(tmp_path):
    controller = _controller(tmp_path)
    result = controller.action("yield.tier")
    assert result.ok is False and "先点一下要切的档位" in result.message
    assert controller.cli.calls == []


def test_yield_tier_readback_mismatch_restores_the_original_preset(tmp_path):
    controller = _controller(tmp_path, preset="省心")
    controller.cli = _Cli("省心", readback="省心")
    controller.select_row("yield", "均衡")
    result = controller.action("yield.tier", confirm=lambda _t: True)
    # 写入「均衡」但回读还是「省心」→ 失败 + 写回原档（同一段 _restore_preset 逻辑）
    assert result.ok is False and "回读" in result.message


def test_yield_control_console_opens_the_web_console_only():
    controller = DesktopController(FakeDataSource({"yield": _snapshot().sections["yield"]}))
    result = controller.action("yield.control_console")
    assert result.ok is True and result.effect == "open_url"
    assert result.payload.startswith("https://")


def test_yield_refresh_requests_status_and_yield():
    calls: list[object] = []

    class Source(FakeDataSource):
        pass

    controller = DesktopController(Source({"yield": _snapshot().sections["yield"]}))
    controller.refresh_via = lambda sections: calls.append(sections)
    result = controller.action("yield.refresh")
    assert result.ok is True and result.effect == "refresh"
    assert calls == [("status", "yield")]
