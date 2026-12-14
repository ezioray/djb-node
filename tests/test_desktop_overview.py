# SPDX-License-Identifier: Apache-2.0
"""总览页三块投影（V5 hero / 贡献节奏 / 三卡 / 右栏）——纯函数，无 Tk。

CR-20261214-CLIENT-073 P2：总览主卡换成「共享 Token Plan」，四指标 = 今日 tokens /
今日收益 / 在途 / 上游模型；三卡 = 共享状态 / 今日收益 / 最近回执；右栏 = 共享状态 +
接入进度 + 自动暂停。数字全部来自既有 Snapshot，缺数据只能是「—」，不补 0、不抄设计稿。
"""
from __future__ import annotations

import copy

import pytest

from djb_node.desktop import datasource as ds
from djb_node.desktop import views as vw
from djb_node.desktop.app import demo_snapshot


def overview(snapshot=None):
    return vw.build_view("overview", snapshot if snapshot is not None else demo_snapshot())


def patched(**sections):
    """在演示快照上按数据域覆写（其余保持真实形状）。"""
    snapshot = demo_snapshot()
    data = dict(snapshot.sections)
    for name, value in sections.items():
        data[name] = value
    return ds.Snapshot(data, fetched_at=snapshot.fetched_at, source=snapshot.source)


def unavailable_snapshot():
    return ds.Snapshot({name: ds.Unavailable("测试：未接线") for name in ds.SECTIONS})


def receipts(*rows):
    return {"rows": list(rows), "total": len(rows)}


def hero_metrics(view):
    return {metric.label: metric for metric in view.hero.metrics}


def rail_rows(card):
    return {label: (value, tone) for label, value, tone in card.rows}


# ───────────────────────────────────────────────────────────── V5 主卡
def test_hero_is_share_token_plan_with_the_four_mapped_metrics():
    hero = overview().hero
    assert hero.kicker == "SHARE / TOKEN PLAN"
    assert hero.title == "共享 Token Plan"
    assert hero.chip == "已绑定 2 个上游" and hero.chip_tone == "mint"
    assert hero.gauge is None                                  # V5 没有 GPU 仪表环
    assert "凭据只在本机，平台不接触" in hero.body
    assert "A1 直填 Key · A2 本机 Agent" in hero.body
    assert [metric.label for metric in hero.metrics] == [
        "今日共享", "今日收益", "在途任务", "上游 / 模型"]
    by_label = hero_metrics(overview())
    # 数字原样来自 Snapshot：41,892 / 6.12 / 1 / 2 上游 4 模型（不抄设计稿的 /5）
    assert (by_label["今日共享"].value, by_label["今日共享"].unit) == ("41,892", "tokens")
    assert (by_label["今日收益"].value, by_label["今日收益"].unit) == ("6.12", "USDT")
    assert (by_label["在途任务"].value, by_label["在途任务"].unit) == ("1", "个")
    assert by_label["上游 / 模型"].value == "2 / 4"


def test_hero_metrics_follow_snapshot_values_not_hardcoded_design_numbers():
    plan = copy.deepcopy(demo_snapshot().sections["token_plan"])
    plan["usage"] = [{"name": "daily", "limit": 200000, "used": 1234}]
    plan["upstreams"] = [{"id": "up_1", "access_type": "A1", "model_count": 7,
                          "state": "verified"}]
    earnings = {"today": "1.50", "currency": "USDT"}
    tasks = {"rows": [
        {"id": "t1", "state": "running"},
        {"id": "t2", "state": "queued"},
        {"id": "t3", "state": "done"},
    ]}
    view = overview(patched(token_plan=plan, earnings=earnings, tasks=tasks))
    by_label = hero_metrics(view)
    assert by_label["今日共享"].value == "1,234"
    assert by_label["今日收益"].value == "1.50"
    assert by_label["在途任务"].value == "2"
    assert by_label["上游 / 模型"].value == "1 / 7"
    assert view.hero.chip == "已绑定 1 个上游"
    assert "41,892" not in view.plain_text() and "6.12" not in view.plain_text()


def test_hero_metrics_never_turn_missing_values_into_zero():
    view = overview(unavailable_snapshot())
    by_label = hero_metrics(view)
    for label in ("今日共享", "今日收益", "在途任务", "上游 / 模型"):
        assert by_label[label].value == "—", label
        assert by_label[label].unit == ""
    assert "0" not in (by_label["今日共享"].value, by_label["今日收益"].value,
                       by_label["在途任务"].value, by_label["上游 / 模型"].value)


def test_hero_today_tokens_requires_daily_usage_and_never_zeroes_missing():
    plan = copy.deepcopy(demo_snapshot().sections["token_plan"])
    plan["usage"] = []
    assert hero_metrics(overview(patched(token_plan=plan)))["今日共享"].value == "—"
    plan["usage"] = [{"name": "weekly", "limit": 10, "used": 99}]
    assert hero_metrics(overview(patched(token_plan=plan)))["今日共享"].value == "—"
    plan["usage"] = [{"name": "daily", "limit": 10, "used": 0}]
    assert hero_metrics(overview(patched(token_plan=plan)))["今日共享"].value == "0"


def test_hero_today_earnings_uses_earnings_then_status_without_recomputing():
    earnings = dict(demo_snapshot().sections["earnings"])
    earnings.pop("today", None)
    status = dict(demo_snapshot().sections["status"])
    status["today_earnings"] = "2.50"
    metric = hero_metrics(overview(patched(earnings=earnings, status=status)))["今日收益"]
    assert (metric.value, metric.unit) == ("2.50", "USDT")
    earnings["today"] = "0.10"
    metric = hero_metrics(overview(patched(earnings=earnings, status=status)))["今日收益"]
    assert metric.value == "0.10"                              # earnings.today 优先


def test_hero_inflight_counts_running_rows_with_status_fallback():
    tasks = {"rows": [{"id": "1", "state": "running"}, {"id": "2", "state": "queued"},
                      {"id": "3", "state": "done"}, {"id": "4", "inflight": True}]}
    assert hero_metrics(overview(patched(tasks=tasks)))["在途任务"].value == "3"
    status = dict(demo_snapshot().sections["status"])
    status["state"] = "offline"
    status.pop("inflight", None)
    metric = hero_metrics(overview(patched(tasks=ds.Unavailable("测试：未接线"),
                                           status=status)))["在途任务"]
    assert metric.value == "—"
    status["inflight"] = [{"id": "a"}, {"id": "b"}]
    status["tasks_unavailable"] = True
    # tasks 整域缺失时退回 status.inflight 条数
    metric = hero_metrics(overview(patched(tasks=ds.Unavailable("测试：未接线"),
                                           status=status)))["在途任务"]
    assert metric.value == "2"


def test_hero_upstreams_count_and_model_sum_are_honest_about_missing_fields():
    plan = copy.deepcopy(demo_snapshot().sections["token_plan"])
    plan["upstreams"] = []
    view = overview(patched(token_plan=plan))
    assert hero_metrics(view)["上游 / 模型"].value == "0 / 0"
    assert view.hero.chip == "待申报" and view.hero.chip_tone == "amber"
    plan["upstreams"] = [{"id": "a", "model_count": 2}, {"id": "b"}]
    metric = hero_metrics(overview(patched(token_plan=plan)))["上游 / 模型"]
    assert metric.value == "2 / —"                            # 不拿残缺求和冒充总数


def test_hero_bound_actions_are_page_jumps_to_share_config_and_receipts():
    hero = overview().hero
    assert [(action.label, action.nav, action.primary) for action in hero.actions] == [
        ("继续配置共享", "token_plan", True), ("查看收据", "receipts", False)]
    assert all(action.key == "" for action in hero.actions)   # 不带动作 key，纯跳页
    assert hero.hint.startswith("凭据不上屏、不上传")


def test_hero_unbound_has_one_primary_bind_cta_and_no_parallel_agent_button():
    access = copy.deepcopy(demo_snapshot().sections["access"])
    access["binding"] = {"state": "unbound", "bound": False, "node_id": ""}
    view = overview(patched(access=access))
    hero = view.hero
    assert hero.title == "还没有共享任何 Token Plan"
    assert hero.chip == "未绑定" and hero.chip_tone == "amber"
    primaries = [action for action in hero.actions if action.primary]
    assert len(primaries) == 1
    assert (primaries[0].label, primaries[0].nav, primaries[0].key) == (
        "绑定 Token Plan", "account", "")
    assert len(hero.actions) == 1                              # 空态只推一件事
    assert "A2" in hero.hint and "Agent 接入" in hero.hint    # Agent 只做文字链
    assert "正在接单" not in view.plain_text()
    assert rail_rows(view.rail[0])["接单"][0] == "— 未在接单"
    assert rail_rows(view.rail[0])["绑定"][0] == "— 未绑定 Token Plan"


def test_hero_unknown_binding_never_pretends_to_be_bound_or_unbound():
    hero = overview(unavailable_snapshot()).hero
    assert hero.title == "共享状态暂不可用"
    assert hero.chip == "状态未知" and hero.chip_tone == "muted"
    assert [action.label for action in hero.actions] == ["绑定 Token Plan"]
    assert "登录后再看" in hero.hint


def test_unknown_binding_with_online_status_never_claims_accepting():
    """access 不可用（绑定未知）时，即使 daemon 报 online 也不能说「运行中」。"""
    status = dict(demo_snapshot().sections["status"])
    status["state"] = "online"
    yield_state = {"mode": "auto", "accepting": True}
    view = overview(patched(access=ds.Unavailable("测试：access 未接线"), status=status,
                            **{"yield": yield_state}))
    shared = view.cards[0]
    assert shared.value == "未知" and shared.tone == "muted"
    assert "接单 — 未在接单" in shared.meta
    rows = rail_rows(view.rail[0])
    assert rows["绑定"] == ("— 未知", "muted")
    assert rows["接单"] == ("— 未在接单", "muted")
    text = view.plain_text()
    assert "运行中" not in text


def test_hero_runtime_is_unavailable_rather_than_invented():
    """本机数据源还没有 uptime 字段：运行时长只能是「—」，不许编一个（也不画在首屏）。"""
    assert overview().hero.runtime == "—"
    assert "连续运行：—" not in overview().plain_text()


def test_hero_runtime_uses_uptime_only_when_the_field_exists():
    status = dict(demo_snapshot().sections["status"])
    status["uptime_s"] = 3725
    view = overview(patched(status=status))
    assert view.hero.runtime == "01:02:05"
    assert "连续运行：01:02:05" in view.plain_text()


def test_pause_and_resume_actions_moved_out_of_overview_but_stay_on_yield_page():
    """V5 hero 不再放暂停/恢复；它们仍在「暂停接单」页，语义（自动暂停不可手动恢复）不变。"""
    assert "yield.pause" not in {action.key for action in overview().hero.actions}
    status = copy.deepcopy(demo_snapshot().sections["status"])
    status.update({"state": "paused", "reason": "yield_paused",
                   "reason_label": "检测到你在用这台机器，已自动让路"})
    yield_state = copy.deepcopy(demo_snapshot().sections["yield"])
    yield_state.update({"state": "paused", "reason": "yield_paused",
                        "reason_label": "检测到你在用这台机器，已自动让路"})
    page = vw.build_view("yield", patched(status=status, **{"yield": yield_state}))
    actions = {action.key: action for action in page.actions if action.key}
    assert "yield.pause" in actions and "yield.resume" in actions
    assert actions["yield.resume"].enabled is False
    assert "自动暂停" in actions["yield.resume"].reason
    assert actions["yield.pause"].enabled is False             # 已经暂停，不能再暂停
    running = vw.build_view("yield", demo_snapshot())
    running_actions = {action.key: action for action in running.actions if action.key}
    assert running_actions["yield.pause"].enabled is True
    assert running_actions["yield.resume"].enabled is False
    assert running_actions["yield.resume"].reason


# ───────────────────────────────────────────────────────────── 贡献节奏
def test_chart_has_one_bucket_per_hour_of_the_last_day():
    chart = overview().chart
    assert len(chart.values) == vw.CHART_HOURS == 24
    assert all(0.0 <= value <= 1.0 for value in chart.values)
    assert max(chart.values) == pytest.approx(1.0)            # 最高的那根永远满格
    assert len(chart.labels) == 5
    assert chart.labels[-1] == "现在"                          # 末端是「现在」，不是重复的刻度


def test_chart_window_is_anchored_on_fetched_at_not_wall_clock():
    """演示快照的 fetched_at 是 2026-11-01T12:00+0800：桶按那一刻算，跑测试的时间无关。"""
    chart = overview().chart
    assert "04:00" in chart.peak                               # 12,288 tokens 的峰值桶
    assert chart.peak.startswith("峰值 12,288 tokens")


def test_chart_sums_tokens_in_the_same_hour():
    rows = ({"receipt_id": "a", "created_at": "2026-11-01T02:10:00Z", "tokens": 100},
            {"receipt_id": "b", "created_at": "2026-11-01T02:50:00Z", "tokens": 200})
    chart = overview(patched(receipts=receipts(*rows))).chart
    assert chart.empty == ""
    assert sum(1 for value in chart.values if value > 0) == 1  # 同一小时只有一根柱
    assert "合计 300 tokens" in chart.foot


def test_chart_ignores_receipts_outside_the_window():
    rows = ({"receipt_id": "a", "created_at": "2026-10-01T02:00:00Z", "tokens": 999999},
            {"receipt_id": "b", "created_at": "2026-11-01T02:00:00Z", "tokens": 100})
    chart = overview(patched(receipts=receipts(*rows))).chart
    assert "999,999" not in chart.foot
    assert "1 张收据" in chart.foot


def test_chart_says_unavailable_without_receipts():
    chart = overview(patched(receipts=receipts())).chart
    assert chart.values == ()
    assert chart.empty == "暂不可用（当前没有收据时间戳）"
    assert "暂不可用" in overview(patched(receipts=receipts())).plain_text()


def test_chart_says_unavailable_when_timestamps_are_unreadable():
    rows = ({"receipt_id": "a", "created_at": "不是时间", "tokens": 100},)
    chart = overview(patched(receipts=receipts(*rows))).chart
    assert chart.values == ()
    assert chart.empty                                       # 解析不了就不画柱，也不猜时间


def test_chart_is_unavailable_when_the_receipts_section_is_down():
    chart = overview(unavailable_snapshot()).chart
    assert chart.values == () and chart.empty


# ─────────────────────────────────────────────────────────── V5 三卡
def test_cards_map_binding_earnings_and_the_newest_three_receipts():
    cards = overview().cards
    assert [card.title for card in cards] == ["共享状态", "今日收益", "最近回执"]
    shared, today, recent = cards
    assert shared.value == "已绑定" and shared.tone == "mint"
    assert "接单 ✓ 运行中" in shared.meta and "收款地址 已设置" in shared.meta
    assert today.value == "6.12 USDT" and today.tone == "mint"
    assert "今日共享 41,892 tokens" in today.meta and "收据 23 张" in today.meta
    assert recent.value == "23 张"
    lines = recent.meta.splitlines()
    assert len(lines) == 3                                    # 只放最近 3 条
    assert lines[0].startswith("rcpt-77a2")                   # 最新在前
    assert lines[1].startswith("rcpt-77a1")
    assert lines[2].startswith("rcpt-77a0")


def test_cards_show_dash_instead_of_fake_zero_when_sections_are_unavailable():
    cards = overview(unavailable_snapshot()).cards
    shared, today, recent = cards
    assert shared.value == "未知" and shared.tone == "muted"
    assert today.value == "—" and today.tone == "muted"
    assert "今日共享 —" in today.meta and "收据 —" in today.meta
    assert recent.value == "—" and recent.meta == "—"


def test_cards_handle_an_unbound_empty_node_without_inventing_numbers():
    plan = {"upstreams": [], "limits": {}, "usage": [], "node": {"node_id": "n1", "bound": False}}
    access = {"config": {"node_id": "n1", "usdt_address": "0xabc", "price_mode": "auto"},
              "binding": {"state": "unbound"}}
    status = dict(demo_snapshot().sections["status"])
    status.pop("today_earnings", None)
    view = overview(patched(token_plan=plan, access=access, receipts=receipts(),
                            earnings={"today": None}, tasks={"rows": []}, status=status))
    shared, today, recent = view.cards
    assert shared.value == "未绑定" and shared.tone == "amber"
    assert "— 未在接单" in shared.meta
    assert today.value == "—" and "今日共享 —" in today.meta
    assert recent.value == "0 张" and recent.meta == "完成后自动生成"


def test_malformed_limits_gpu_memory_and_receipt_rows_do_not_crash_or_lie():
    """畸形快照：非法上限/显存不抛 TypeError；非 Mapping 收据行不计入张数。"""
    plan = copy.deepcopy(demo_snapshot().sections["token_plan"])
    plan["limits"]["daily_tokens"] = "不是数字"
    gpu = copy.deepcopy(demo_snapshot().sections["gpu"])
    gpu["devices"][0]["memory_used_mb"] = "bad"
    rows = {"rows": [{"receipt_id": "r1", "state": "accepted"}, "garbage-row"]}
    view = overview(patched(token_plan=plan, gpu=gpu, receipts=rows))
    assert view.cards[2].value == "1 张"
    assert rail_rows(view.rail[2])["每日 tokens 上限"] == ("—", "default")
    resource = rail_rows(view.rail[0])["资源"][0]
    assert "显存 —" in resource and "—/— GB" not in resource


# ─────────────────────────────────────────────────────────── 右栏三张卡
def test_rail_has_shared_status_setup_and_throttle():
    rail = overview().rail
    assert [card.kind for card in rail] == ["throttle", "setup", "throttle"]
    assert [card.kicker for card in rail] == ["共享状态", "接入进度", "自动暂停"]
    assert all(card.kicker and card.title for card in rail)


def test_shared_status_card_maps_yield_binding_address_and_verification():
    rows = rail_rows(overview().rail[0])
    assert rows["接单"] == ("✓ 运行中", "mint")
    assert rows["绑定"] == ("✓ 已绑定", "mint")
    assert rows["收款地址"] == ("已设置", "mint")
    # 演示收据没有本机副本：云端「已受理」不等于本机校验通过
    assert rows["今日验证"] == ("0 / 23 通过", "muted")
    assert "GPU 62%" in rows["资源"][0]
    assert "显存 9.6/12 GB" in rows["资源"][0]


def test_shared_status_card_keeps_resource_row_without_fake_zeros_when_gpu_missing():
    gpu = copy.deepcopy(demo_snapshot().sections["gpu"])
    gpu["devices"][0].pop("utilization_pct")
    gpu["devices"][0].pop("memory_used_mb")
    rows = rail_rows(overview(patched(gpu=gpu)).rail[0])
    assert "GPU —" in rows["资源"][0] and "显存 —" in rows["资源"][0]
    assert "0%" not in rows["资源"][0]


def test_shared_status_card_when_unbound_or_unavailable():
    access = copy.deepcopy(demo_snapshot().sections["access"])
    access["binding"] = {"state": "unbound", "bound": False}
    rows = rail_rows(overview(patched(access=access)).rail[0])
    assert rows["绑定"] == ("— 未绑定 Token Plan", "amber")
    assert rows["接单"] == ("— 未在接单", "muted")
    rows = rail_rows(overview(unavailable_snapshot()).rail[0])
    assert rows["绑定"] == ("— 未知", "muted")
    assert rows["收款地址"] == ("—", "muted")
    assert rows["今日验证"] == ("—", "muted")
    assert "0" not in rows["今日验证"][0]


def test_shared_status_verification_requires_receipts_and_never_fakes_percent():
    rows = receipts({"receipt_id": "a", "state": "accepted", "local_check": "match"},
                    {"receipt_id": "b", "state": "running", "local_check": "no_local"})
    assert rail_rows(overview(patched(receipts=rows)).rail[0])["今日验证"][0] == "1 / 2 通过"
    accepted_only = receipts({"receipt_id": "a", "state": "accepted"},
                             {"receipt_id": "b", "state": "verified"})
    assert rail_rows(overview(patched(receipts=accepted_only)).rail[0])["今日验证"] == (
        "0 / 2 通过", "muted")
    assert rail_rows(overview(patched(receipts=receipts())).rail[0])["今日验证"][0] == "—"
    down = rail_rows(overview(patched(receipts=ds.Unavailable("测试：未接线"))).rail[0])
    assert down["今日验证"][0] == "—"


def test_setup_card_is_read_only_and_hands_writing_to_the_two_real_pages():
    """RC14 E：右栏只做摘要；写入分给**唯一**入口——绑定/收款 → account，价格/凭证 → access。"""
    setup = overview().rail[1]
    assert setup.fields
    assert not any(field.editable for field in setup.fields)  # 同一个配置文件不许两处可写
    assert setup.fields[0].secret is True                     # 凭证只露掩码
    assert [action.nav for action in setup.actions] == ["account", "access"]
    assert setup.note == "3 / 3" and setup.badge == "接入完成"
    # 摘要里不许再出现「可填的收款地址」键（那是第二个入口）
    assert [field.key for field in setup.fields][-1] == "usdt_state"


def test_setup_card_counts_steps_from_the_real_config():
    access = {"config": {"node_secret": "x", "price_mode": "auto"},
              "binding": {"state": "bound"}}
    setup = overview(patched(access=access)).rail[1]
    assert setup.note == "2 / 3"
    assert setup.badge == "待完成" and setup.badge_tone == "amber"


def test_throttle_card_shows_limits_and_the_yield_mode():
    throttle = overview().rail[2]
    rows = dict((label, value) for label, value, _tone in throttle.rows)
    assert rows["并发上限"] == "4 路"
    assert rows["每日 tokens 上限"] == "200,000"
    # 2026-11-24 R2.1 文案/交互变更：「让路模式」→「暂停方式」、「自动让路」→「自动暂停接单」
    assert rows["暂停方式"] == vw.YIELD_MODE_SUMMARY["balanced"]
    assert throttle.toggle == ("自动暂停接单", True)


def test_throttle_card_says_off_when_the_yield_daemon_is_stopped():
    yield_state = dict(demo_snapshot().sections["yield"])
    yield_state["yield_enabled"] = False
    throttle = overview(patched(**{"yield": yield_state})).rail[2]
    # 2026-11-24 R2.1 文案/交互变更：开关标签改成「自动暂停接单」
    assert throttle.toggle == ("自动暂停接单", False)
    assert throttle.badge == "已关闭" and throttle.badge_tone == "muted"


# ───────────────────────────────────────────────────── 证据（plain_text）
def test_plain_text_carries_the_whole_overview_so_screenshots_are_not_the_only_evidence():
    view = overview()
    text = view.plain_text()
    for needle in (view.hero.kicker, view.hero.title, view.hero.chip,
                   view.hero.metrics[0].label, view.hero.metrics[0].value,
                   view.cards[0].title, view.cards[1].title, view.cards[2].title,
                   view.chart.title, view.chart.peak,
                   view.rail[0].title, view.rail[1].title, view.rail[2].title,
                   "自动暂停接单：开"):
        assert needle in text, needle
    assert "SHARE / TOKEN PLAN" in text


def test_overview_only_builds_the_dashboard_for_the_overview_view():
    for key in ("bench", "receipts", "logs"):
        view = vw.build_view(key, demo_snapshot())
        assert view.hero is None and view.chart is None and view.rail == ()


def test_overview_table_lists_the_newest_receipts_first():
    """「最近收据」= 最新几条在前（只改展示顺序，字段与口径不变）。"""
    rows = overview().table.rows
    stamps = [row.cells[1] for row in rows]
    assert 0 < len(stamps) <= 5
    assert stamps == sorted(stamps, reverse=True)


def test_overview_table_keeps_unparsed_receipts_in_original_order_after_timed():
    """解析不了时间的条目保持原相对顺序排最后，不能被 reverse=True 倒过来。"""
    rows = receipts(
        {"receipt_id": "bad-a", "state": "accepted", "created_at": "not-a-time"},
        {"receipt_id": "old", "state": "accepted", "created_at": "2026-12-14T08:00:00Z"},
        {"receipt_id": "bad-b", "state": "accepted", "created_at": ""},
        {"receipt_id": "new", "state": "accepted", "created_at": "2026-12-14T10:00:00Z"},
        {"receipt_id": "mid", "state": "accepted", "created_at": "2026-12-14T09:00:00Z"},
    )
    view = overview(patched(receipts=rows))
    assert [row.cells[0] for row in view.table.rows] == [
        "new", "mid", "old", "bad-a", "bad-b"]


def test_overview_table_accepts_tuple_receipt_rows():
    row = {"receipt_id": "only", "state": "accepted",
           "created_at": "2026-12-14T10:00:00Z"}
    rows = dict(receipts(row))
    rows["rows"] = tuple(rows.get("rows") or ())
    view = overview(patched(receipts=rows))
    assert [r.cells[0] for r in view.table.rows] == ["only"]


def test_overview_table_keeps_cloud_descending_receipts_newest_first():
    """云端按受理时间倒序返回；不能再 reversed() 成最旧在前。"""
    rows = receipts(
        {"receipt_id": "new", "state": "accepted", "created_at": "2026-12-14T10:00:00Z"},
        {"receipt_id": "mid", "state": "accepted", "created_at": "2026-12-14T09:00:00Z"},
        {"receipt_id": "old", "state": "accepted", "created_at": "2026-12-14T08:00:00Z"},
    )
    view = overview(patched(receipts=rows))
    assert [row.cells[0] for row in view.table.rows] == ["new", "mid", "old"]
    assert view.cards[2].meta.splitlines()[0].startswith("new · ")


def test_recorded_receipts_read_as_in_flight_not_unknown():
    """``recorded``（服务端已记录、尚未校验）不许显示成「未知状态」。"""
    rows = ({"receipt_id": "a", "state": "recorded", "state_text": "已记录",
             "created_at": "2026-11-01T02:00:00Z", "tokens": 10},)
    row = overview(patched(receipts=receipts(*rows))).table.rows[0]
    assert row.cells[3].startswith(vw.MARK_WAIT)
    assert "未知" not in row.cells[3]


def test_overview_does_not_promise_tier_effects_this_version_does_not_have():
    """复核 M7 残留（owner a′）：总览页也不许出现档位假承诺。

    同一个常量 ``YIELD_MODE_SUMMARY`` 之前还写着「只要接单就满载 / 工作时段实时算力 /
    只在我不使用电脑时工作」；总览是首屏，留着等于把假承诺搬到客户第一眼。
    """
    text = overview().plain_text()
    for phrase in ("满载", "实时算力", "不使用电脑时"):
        assert phrase not in text, phrase
    assert "本版仅记录档位偏好" in text
