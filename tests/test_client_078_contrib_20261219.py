# SPDX-License-Identifier: Apache-2.0
"""0.7.8 / #5（CHG-20261219-02 §17.5 / 图 05）：贡献显示页（Token Plan 第 6 屏）。

覆盖：
* 7 态状态机（starting / sharing / paused / stopped / expired / gated / offline）：
  每态一句人话 + 一个「下一步」按钮；置灰必须带原因；
* 4 张卡（今日 Tokens / 今日收益 / 共享模型 / 最近调用）+ 状态条（模型数 · 报价 TTL · 已持续）；
* 实时调用清单：本机 receipts 最近 20 条，新的在上面；空态一句人话；
* 共享概况（报价提交 / 到期 / 持续共享开关）+ 底部说明条；
* 动作：contrib.pause / resume / stop（要确认）/ extend / auto / retry / restart / show；
* 上报成功 → 写 ``token_plan.contrib`` → 落第 6 屏（默认步 = 6，不再回推荐步）；
* 费率写真实的 ``facts.service_fee_percent``（15%），**不许写 20%**；
* 「今日 Tokens」从本机 receipts 当日行汇总（不改 receipts 字段/契约/账本）。
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

import pytest

from djb_node import facts
from djb_node import quotes as quotes_mod
from djb_node.desktop import views as vw
from djb_node.desktop.app import demo_snapshot
from djb_node.desktop.controller import DesktopController
from djb_node.desktop.datasource import FakeDataSource, Snapshot


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _snap(*, contrib=None, status=None, receipts_rows=None, announceable=True,
          auto_on=False, bids=None, models=None, step=6, step_explicit=True,
          confirm_open=False, **over):
    base = demo_snapshot()
    sections = dict(base.sections)
    plan = dict(sections["token_plan"])
    plan.update({
        "ui_v2": True, "step": step, "step_explicit": step_explicit,
        "confirm_open": confirm_open,
        "models": models if models is not None else [
            {"model": "claude-sonnet-4", "upstream_id": "up_1",
             "canonical": "claude-sonnet-4", "enabled": True,
             "announceable": announceable},
            {"model": "gpt-5.2", "upstream_id": "up_1",
             "canonical": "gpt-5.2", "enabled": True, "announceable": announceable},
        ],
        "bids": bids if bids is not None else {
            "rows": {"claude-sonnet-4": {"min_price": "1.2"}},
            "vectors": {"claude-sonnet-4": {"price_in_cache_miss": "0.5",
                                            "price_in_cache_hit": "0.15",
                                            "price_out": "2"}},
            "cloud": {"state": "ok", "models": []},
            "report_blocker": "", "preview": {"models": []}},
        "auto_report": {"enabled": auto_on,
                        "text": "已开启持续共享" if auto_on else "未开启持续共享"},
        "report": {"state": "idle", "text": "", "at": ""},
        "protocol": facts.DEFAULT_UPSTREAM_PROTOCOL,
        "base_url": "https://api.example.com/v1", "secret_seen": "已保存",
    })
    if contrib is not None:
        plan["contrib"] = dict(contrib)
    plan.update(over)
    sections["token_plan"] = plan
    if status is not None:
        sections["status"] = dict(status)
    if receipts_rows is not None:
        receipts = dict(sections.get("receipts") or {})
        receipts["rows"] = list(receipts_rows)
        sections["receipts"] = receipts
    return Snapshot(sections)


def _now() -> float:
    return time.time()


def _contrib(**over):
    now = _now()
    value = {"started_at": now - 192, "published_at": now - 192,
             "expires_at": now + 108, "ttl_s": 120,
             "models": ["claude-sonnet-4", "gpt-5.2"],
             "auto": False, "paused": False, "stopped": False}
    value.update(over)
    return value


def _view(**kw):
    return vw.build_view("token_plan", _snap(**kw))


def _by_key(view):
    return {action.key: action for action in view.actions}


# ───────────────────────────────────────────────── 1. 7 态：一句话 + 下一个按钮
@pytest.mark.parametrize("expected, kwargs", [
    ("starting", {"report": {"state": "running", "text": "正在上报 2 个模型…"}}),
    ("sharing", {}),
    ("paused", {"paused": True}),
    ("stopped", {"stopped": True}),
    ("expired", {"expires_at": _now() - 5}),
    ("gated", {"announceable": False}),
    ("offline", {"status": {"state": "stopped", "accepting": False}}),
])
def test_seven_states_each_have_a_sentence_and_a_next_step(expected, kwargs):
    contrib = _contrib(**{k: v for k, v in kwargs.items()
                          if k in ("paused", "stopped", "expires_at")})
    extra = {k: v for k, v in kwargs.items() if k not in contrib}
    if "status" in extra:
        view = _view(contrib=contrib, status=extra["status"])
    else:
        view = _view(contrib=contrib, **extra)
    assert view.heading == "第 6 步 · 贡献显示"
    state_card = view.cards[0]
    labels = {"starting": "上报中", "sharing": "正在共享", "paused": "已暂停",
              "stopped": "已停止", "expired": "已到期", "gated": "门控中",
              "offline": "离线"}
    assert state_card.value == labels[expected]
    # 每态一句人话（notes 第一条）+ 一个 primary「下一步」按钮（starting 自动进入下一态）
    assert view.notes and len(view.notes[0]) > 8
    primary = [a for a in view.actions if a.primary]
    if expected == "starting":
        assert primary == []
    else:
        assert len(primary) == 1, [a.key for a in primary]
        assert primary[0].enabled, primary[0].reason


def test_every_disabled_contrib_action_carries_a_reason():
    for kwargs in (
        {"report": {"state": "running", "text": "正在上报…"}},
        {},
        {"paused": True},
        {"stopped": True},
        {"expires_at": _now() - 5},
        {"announceable": False},
    ):
        contrib = _contrib(**{k: v for k, v in kwargs.items()
                              if k in ("paused", "stopped", "expires_at")})
        extra = {k: v for k, v in kwargs.items() if k not in contrib}
        view = _view(contrib=contrib, **extra)
        for action in view.actions:
            if not action.enabled:
                assert action.reason.strip(), action.key


def test_next_step_buttons_per_state():
    assert _by_key(_view(contrib=_contrib(paused=True)))["token_plan.contrib.resume"].primary
    assert _by_key(_view(contrib=_contrib(stopped=True)))[
        "token_plan.contrib.restart"].primary
    assert _by_key(_view(contrib=_contrib(expires_at=_now() - 5)))[
        "token_plan.contrib.restart"].primary
    gated = _by_key(_view(contrib=_contrib(), announceable=False))
    assert gated["token_plan.contrib.goto_probe"].nav == "models"
    offline = _by_key(_view(contrib=_contrib(),
                            status={"state": "stopped", "accepting": False}))
    assert offline["token_plan.contrib.retry"].primary


# ───────────────────────────────────────────────── 2. 默认落第 6 屏
def test_contrib_is_the_default_step_once_sharing_started():
    view = _view(contrib=_contrib(), step=0, step_explicit=False)
    assert view.heading == "第 6 步 · 贡献显示"
    assert [tab.active for tab in view.steps] == [False, False, False, False, False, True]
    assert view.steps[-1].label == "⑥ 贡献显示"
    assert view.steps[-1].action == "token_plan.contrib.show"


def test_confirm_page_still_wins_over_contrib():
    view = _view(contrib=_contrib(), step=6, step_explicit=True, confirm_open=True)
    assert view.title == "确认开始共享"


def test_no_contrib_keeps_the_old_wizard_default():
    view = _view(step=0, step_explicit=False)
    assert view.title != "贡献显示"
    assert all(tab.action != "token_plan.contrib.show" for tab in view.steps)


# ───────────────────────────────────────────────── 3. 4 张卡 + 状态条
def test_cards_show_today_tokens_earnings_models_and_last_call():
    now = datetime.now().astimezone()
    rows = [
        {"receipt_id": "rcpt-1", "created_at": _iso(now - timedelta(seconds=12)),
         "tokens": 1024, "state": "accepted", "model": "claude-sonnet-4"},
        {"receipt_id": "rcpt-2", "created_at": _iso(now - timedelta(minutes=30)),
         "tokens": 3200, "state": "accepted", "model": "gpt-5.2"},
    ]
    view = _view(contrib=_contrib(), receipts_rows=rows)
    cards = {card.title: card for card in view.cards}
    assert cards["共享状态"].value == "正在共享"
    assert "2 个模型" in cards["共享状态"].meta
    assert "报价 TTL" in cards["共享状态"].meta and "已持续" in cards["共享状态"].meta
    assert cards["今日 Tokens"].value == "4224"
    assert "近 1 小时 +4224" in cards["今日 Tokens"].meta
    assert cards["今日收益"].value == "6.12 USDT"
    assert "15%" in cards["今日收益"].meta and "20%" not in cards["今日收益"].meta
    assert cards["共享模型"].value == "1 / 2"          # 只有 claude-sonnet-4 设了价
    assert "1 个未设价" in cards["共享模型"].meta
    assert cards["最近调用"].value == "12 秒前"
    assert "claude-sonnet-4" in cards["最近调用"].meta and "1024 tok" in cards["最近调用"].meta


def test_fee_percent_is_never_hardcoded_to_twenty():
    view = _view(contrib=_contrib())
    text = view.plain_text()
    assert "20%" not in text
    assert format(facts.service_fee_percent(facts.SERVICE_FEE_BPS), "g") + "%" in text


def test_empty_receipts_do_not_pretend_zero_calls():
    view = _view(contrib=_contrib(), receipts_rows=[])
    cards = {card.title: card for card in view.cards}
    assert cards["最近调用"].value == "—"
    assert cards["今日 Tokens"].value == "0"
    assert "还没调用" in view.table.empty


# ── 1b. 状态边界（rev-node 复核 P2）
def test_zero_models_lands_on_gated_not_sharing():
    """没有模型（可公告 = 0）→ 门控中；不许写「正在共享」。"""
    view = _view(contrib=_contrib(), models=[])
    assert view.cards[0].value == "门控中"
    assert "正在共享" not in view.notes[0]
    assert "还没有模型" in view.notes[0]
    assert _by_key(view)["token_plan.contrib.goto_probe"].label == "去看探针"


def test_paused_status_always_lands_on_paused_even_when_auto_paused():
    """status 说 paused（自动暂停、reason 不是 user_paused）也归「已暂停」，不落离线。"""
    view = _view(contrib=_contrib(),
                 status={"state": "paused", "accepting": False, "reason": "thermal"})
    assert view.cards[0].value == "已暂停"
    assert "thermal" in view.notes[0]
    assert "已暂停接单（thermal）" in view.notes[0]


def test_settled_flag_needs_a_positive_amount():
    def _meta(settled):
        sections = dict(_snap(contrib=_contrib()).sections)
        earnings = dict(sections.get("earnings") or {})
        earnings["settled"] = settled
        sections["earnings"] = earnings
        view = vw.build_view("token_plan", Snapshot(sections))
        return {card.title: card for card in view.cards}["今日收益"].meta

    assert "已结算" in _meta("4.32")
    assert "以结算页为准" in _meta("0.00")
    assert "已结算" not in _meta("0.00")
    assert "以结算页为准" in _meta("0")
    assert "以结算页为准" in _meta("not-a-number")


def test_receipt_time_column_accepts_issued_at():
    now = datetime.now().astimezone()
    rows = [{"receipt_id": "rcpt-ia", "issued_at": _iso(now - timedelta(seconds=30)),
             "tokens": 100, "state": "accepted", "model": "claude-sonnet-4"}]
    view = _view(contrib=_contrib(), receipts_rows=rows)
    assert view.table.rows[0].key == "rcpt-ia"
    assert view.table.rows[0].cells[0] != "—"        # 时间列读 issued_at，不是「—」


# ───────────────────────────────────────────────── 4. 实时调用清单
def test_receipt_table_lists_latest_twenty_newest_first():
    now = datetime.now().astimezone()
    rows = [{"receipt_id": "rcpt-" + str(i),
             "created_at": _iso(now - timedelta(seconds=i)),
             "tokens": 100 + i, "state": "accepted", "model": "claude-sonnet-4",
             "amount": str(i) + ".5"}
            for i in range(25)]
    view = _view(contrib=_contrib(), receipts_rows=rows)
    table = view.table
    assert table.columns == ("时间", "模型", "Tokens", "状态", "金额")
    assert table.title == "实时调用清单"
    assert len(table.rows) == 20
    assert table.rows[0].key == "rcpt-0" and table.rows[-1].key == "rcpt-19"
    assert table.rows[0].cells[1] == "claude-sonnet-4"
    assert table.rows[0].cells[4] == "0.5"
    assert "✓" in table.rows[0].cells[3]


# ───────────────────────────────────────────────── 5. 共享概况 + 底部说明
def test_notes_explain_share_summary_and_honest_stop():
    view = _view(contrib=_contrib(), auto_on=True)
    text = view.plain_text()
    assert "共享概况：报价提交" in text and "到期" in text
    assert "TTL 剩" in text
    assert "持续共享（自动续期）：开" in text and "关闭后到期自动撤下" in text
    assert "暂停只停接新任务，不停服务" in text
    assert "停止共享" in text and "不续期" in text
    # 「停止共享 = 撤回报价」不能撒谎：契约没有立即撤回接口，说明写「到期自动撤下」
    assert "到期自动撤下" in text


def test_notes_say_pause_stop_flags_are_session_only():
    """rev-node 复核 P2：本地「已暂停 / 已停止」标记只在本次会话内，不谎称永久记住。"""
    view = _view(contrib=_contrib())
    assert "本次会话内" in view.plain_text()
    assert "重启客户端后按本机服务的实际状态重判" in view.plain_text()


def test_auto_toggle_label_reflects_current_state():
    on = _by_key(_view(contrib=_contrib(), auto_on=True))
    assert on["token_plan.contrib.auto"].label == "关闭持续共享"
    off = _by_key(_view(contrib=_contrib(), auto_on=False))
    assert off["token_plan.contrib.auto"].label == "开启持续共享"


# ───────────────────────────────────────────────── 6. 控制器：动作
class _Store:
    def __init__(self) -> None:
        self.kv: dict[str, object] = {}

    def get_kv(self, key, default=None):
        return self.kv.get(key, default)

    def set_kv(self, key, value):
        self.kv[key] = value


class _Source(FakeDataSource):
    def __init__(self, store, home, **kw):
        super().__init__({}, source="test")
        self._store = store
        self._home = str(home)

    def bids_store(self):
        return self._store


class _Outcome:
    def __init__(self, message: str, verified: bool = True, state: dict | None = None):
        self.message = message
        self.verified = verified
        self.state = state or {}


class _Control:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def control(self, action: str, confirm):
        self.calls.append((action, confirm("确认？")))
        return _Outcome("已" + ("暂停" if action == "pause" else "恢复") + "接单")


def _controller(tmp_path, *, snapshot=None, control=None, contrib=True):
    store = _Store()
    source = _Source(store, tmp_path)
    controller = DesktopController(source)
    controller._snapshot = snapshot or _snap(contrib=_contrib())
    controller.token_plan_contrib = _contrib() if contrib else None
    controller.cli = lambda argv, **kw: {}
    controller.control = control
    return controller


def test_pause_and_resume_go_through_the_control_channel(tmp_path):
    control = _Control()
    controller = _controller(tmp_path, control=control)
    paused = controller.action("token_plan.contrib.pause", confirm=lambda _m: True)
    assert paused.ok and control.calls[-1] == ("pause", True)
    assert controller.token_plan_contrib["paused"] is True
    resumed = controller.action("token_plan.contrib.resume", confirm=lambda _m: True)
    assert resumed.ok and control.calls[-1] == ("resume", True)
    assert controller.token_plan_contrib["paused"] is False


def test_stop_asks_for_confirmation_and_is_honest_about_ttl(tmp_path):
    control = _Control()
    controller = _controller(tmp_path, control=control)
    asked: list[str] = []
    cancelled = controller.action("token_plan.contrib.stop",
                                  confirm=lambda text: asked.append(text) or False)
    assert cancelled.ok is False and cancelled.effect == "cancelled"
    assert "停止共享" in asked[0] and "到期" in asked[0]
    assert control.calls == []
    done = controller.action("token_plan.contrib.stop", confirm=lambda _t: True)
    assert done.ok and "已停止共享" in done.message
    assert control.calls[-1][0] == "pause"
    assert controller.token_plan_contrib["stopped"] is True
    assert "到期" in done.message


def test_restart_goes_back_to_step_five_without_resending(tmp_path):
    controller = _controller(tmp_path)
    controller.token_plan_contrib["stopped"] = True
    result = controller.action("token_plan.contrib.restart")
    assert result.ok and "不会自动重发" in result.message
    assert controller.token_plan_step == 5 and controller.token_plan_step_explicit is True
    assert controller.token_plan_confirm is True
    assert controller.bid_report is None or controller.bid_report.get("state") != "running"


def test_contrib_show_requires_an_active_share(tmp_path):
    controller = _controller(tmp_path, snapshot=_snap(), contrib=False)
    result = controller.action("token_plan.contrib.show")
    assert result.ok is False and "还没开始共享" in result.message
    controller.token_plan_contrib = _contrib()
    assert controller.action("token_plan.contrib.show").ok
    assert controller.token_plan_step == 6


def test_contrib_auto_toggle_writes_the_same_local_flag(tmp_path):
    controller = _controller(tmp_path)
    result = controller.action("token_plan.contrib.auto")
    assert result.ok
    assert controller.token_plan_contrib["auto"] is True
    # 同一份本机 flag（与第 5 步 enable/disable_auto_report 同源）
    assert controller.auto_report_state().get("enabled") is True
    back = controller.action("token_plan.contrib.auto")
    assert back.ok and controller.auto_report_state().get("enabled") is False


def test_contrib_retry_just_refreshes_status(tmp_path):
    controller = _controller(tmp_path)
    result = controller.action("token_plan.contrib.retry")
    assert result.effect == "refresh" and result.ok
    assert "重新读取" in result.message


# ───────────────────────────────────────────────── 7. 上报成功 → 第 6 屏
class _Row:
    def __init__(self, model: str) -> None:
        self.model = model


class _Plan:
    def __init__(self) -> None:
        self.rows = [_Row("claude-sonnet-4"), _Row("gpt-5.2")]
        self.ttl_s = 120


class _PublishResult:
    ok = True
    total = 2
    created = 2
    reused = 0
    failed = 0
    errors: list = []
    expires_at = "2026-12-19T03:00:00Z"
    fee_mode = ""
    fee_bps = None


def test_successful_report_records_contrib_and_lands_on_step_six(tmp_path, monkeypatch):
    from djb_node.secure import CredentialStore

    monkeypatch.setattr(CredentialStore, "require_client_key", lambda self: "key")
    monkeypatch.setattr(CredentialStore, "node_id", lambda self: "node-1")
    monkeypatch.setattr(quotes_mod, "publish", lambda *a, **k: _PublishResult())
    monkeypatch.setattr(quotes_mod, "remember_fee_snapshot", lambda *a, **k: None)

    controller = _controller(tmp_path, snapshot=_snap(step=5, step_explicit=True),
                             contrib=False)
    controller.view = "token_plan"
    outcome = controller.run_bid_report(_Plan())
    assert outcome.ok
    contrib = controller.token_plan_contrib
    assert contrib and contrib["models"] == ["claude-sonnet-4", "gpt-5.2"]
    assert contrib["ttl_s"] == 120 and contrib["stopped"] is False
    assert contrib["expires_at"] > contrib["started_at"]
    assert controller.token_plan_step == 6
    assert controller.token_plan_step_explicit is True
    # 视图层立刻落到第 6 屏
    view = controller.current()
    assert view.heading == "第 6 步 · 贡献显示"


def test_confirm_share_uses_the_real_confirm_once(tmp_path):
    control = _Control()
    controller = _controller(tmp_path, control=control)
    asked: list[str] = []
    # 确认页已打开 → 点「确认开始共享」：只弹一次确认；取消 = 零上报
    before_snapshot = controller.snapshot
    assert before_snapshot is not None
    result = controller.action("token_plan.confirm_share",
                               confirm=lambda text: asked.append(text) or False)
    assert result.ok is False
    assert controller.bid_report is None or controller.bid_report.get("state") != "running"
    # 弹窗只来自 _bid_report_confirm_text，不出现第二次询问
    if asked:
        assert "条报价" in asked[0] or "还没有" in asked[0]
