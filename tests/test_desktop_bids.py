# SPDX-License-Identifier: Apache-2.0
"""RC14 I/J：一 Key 多模型 + 逐模型底价（本地账本 / 预览 / 上报闸门 / 协议下拉）。

客户的原始投诉是三条，这里一条一条钉住：

1. **一个 Key 只能填一个上游**：协议二选一 + 单一请求链接（``base_url``），切换协议不改链接；
2. **同 Key 下 20 个模型只能给一个价**：按模型存底价，最小 ``0.01``（0 会被云端
   ``SKIP_ZERO_PRICE`` 静默丢掉）；
3. **不知道填的价有没有生效**：表里给「本机底价 / 生效来源」，云端没开通就说「待云端开通」。
"""
from __future__ import annotations

import pytest

from djb_node import bids as bids_mod
from djb_node import facts
from djb_node.desktop import controller as ctrl_mod
from djb_node.desktop import datasource as ds
from djb_node.desktop import views as vw


# ─────────────────────────────────────────────── 底价校验（钱不能用 float 猜）
@pytest.mark.parametrize("text,expected", [
    ("0.35", "0.35"), ("0.01", "0.01"), ("1", "1"), ("12.5", "12.5"),
    ("0.350", None),                                    # 三位小数：拒（不四舍五入）
])
def test_price_parsing_accepts_only_what_the_cloud_accepts(text, expected):
    if expected is None:
        with pytest.raises(ValueError):
            bids_mod.parse_price(text)
        return
    assert bids_mod.format_price(bids_mod.parse_price(text)) == expected


@pytest.mark.parametrize("text,fragment", [
    ("0", "0 等于白送"),
    ("0.00", "0 等于白送"),
    ("0.001", "最多两位小数"),
    ("abc", "只能是数字"),
    ("12345678", "整数最多 7 位"),
])
def test_bad_prices_are_refused_with_a_reason(text, fragment):
    with pytest.raises(ValueError) as info:
        bids_mod.parse_price(text)
    assert fragment in str(info.value)


def test_price_rejects_narrower_than_a_cent():
    """0.001 < 0.01：不能静默取整成 0（那就等于没设价）。"""
    with pytest.raises(ValueError):
        bids_mod.parse_price("0.001")


# ─────────────────────────────────────────────── 本地账本（kv，不含凭据）
class _Store:
    def __init__(self):
        self.kv = {}

    def get_kv(self, key, default=None):
        return self.kv.get(key, default)

    def set_kv(self, key, value):
        self.kv[key] = value


def test_bid_book_round_trips_and_keeps_strings():
    store = _Store()
    book = bids_mod.BidBook(store)
    assert book.set_price("gpt-4o-mini", "0.35") == "0.35"
    assert book.set_price("gpt-4o", "1") == "1"
    assert book.load() == {"gpt-4o-mini": {"min_price": "0.35"},
                           "gpt-4o": {"min_price": "1"}}
    # 存的是字符串：钱不经过 float
    assert isinstance(store.kv[bids_mod.BIDS_KV_KEY]["bids"]["gpt-4o"]["min_price"], str)


def test_empty_price_removes_the_row_instead_of_writing_zero():
    book = bids_mod.BidBook(_Store())
    book.set_price("m1", "0.2")
    assert book.set_price("m1", "") == ""
    assert book.load() == {}


def test_bid_book_ignores_corrupt_entries_instead_of_inventing_prices():
    store = _Store()
    store.set_kv(bids_mod.BIDS_KV_KEY,
                 {"version": 1, "bids": {"ok": {"min_price": "0.5"},
                                         "bad": {"min_price": "0"},
                                         "worse": "not-a-mapping"}})
    assert bids_mod.BidBook(store).load() == {"ok": {"min_price": "0.5"}}


def test_bid_book_without_store_refuses_to_pretend_it_saved():
    with pytest.raises(RuntimeError):
        bids_mod.BidBook(None).set_price("m1", "0.5")


# ─────────────────────────────────────────────── 预览与上报闸门
def test_preview_payload_matches_the_contract_shape():
    book = bids_mod.BidBook(_Store())
    book.set_price("gpt-4o-mini", "0.35")
    payload = book.report_payload(upstream_id="up_1")
    assert payload["models"] == [{"model": "gpt-4o-mini", "min_price": "0.35"}]
    assert payload["unit"] == "usd_per_mtok"
    assert payload["paths"] == list(facts.UPSTREAM_BID_REPORT_PATHS)
    assert "reason" not in payload


def test_empty_book_preview_says_why_it_is_empty():
    payload = bids_mod.BidBook(_Store()).report_payload()
    assert payload["models"] == [] and payload["reason"] == "no_bid"


def test_report_flag_is_registered_with_three_fields_and_still_off_by_default():
    """R8-F6：flag 只控制**自动续报**；默认值保持 False，不被一次性上报顺手改掉。"""
    spec = facts.FEATURE_FLAGS[facts.UPSTREAM_BID_FLAG]
    assert spec["default"] is False
    for field in facts.FLAG_REQUIRED_FIELDS:
        assert spec.get(field) not in (None, ""), field
    assert bids_mod.report_enabled({}) is False           # 自动续报：默认关
    assert bids_mod.report_blocker({}) == ""              # 一次性上报：不再看这个 flag
    assert "待云端" not in bids_mod.report_blocker({})


# ─────────────────────────────────────────────── 视图（三步同页）
def _plan_snapshot(*, bound: bool = True, **over) -> ds.Snapshot:
    sections = dict(ds.demo_snapshot().sections) if hasattr(ds, "demo_snapshot") else {}
    # R8-F6：一次性上报的预检会读绑定态（唯一判定源 binding_state）
    sections["access"] = {"binding": {"bound": bool(bound)}, "config": {}}
    sections["account"] = {"profile": {"node_id": "node-mock-1"}}
    plan = dict(sections.get("token_plan") or {})
    plan.update({
        "upstreams": [{"id": "up_1", "access_type": "B", "state": "verified",
                       "enabled": True, "model_count": 2, "verified_models": 1,
                       "max_qps": 1.0, "last_probe_at": "2026-11-14T10:00:00Z"}],
        "models": [
            {"model": "gpt-4o-mini", "upstream_id": "up_1", "canonical": "gpt-4o-mini",
             "enabled": True, "announceable": True},
            {"model": "internal-x", "upstream_id": "up_1", "canonical": None,
             "enabled": True, "announceable": False,
             "probe_error_class": "model_not_listed"},
        ],
        "bids": {"rows": {"gpt-4o-mini": {"min_price": "0.35"}},
                 "cloud": {"state": "pending", "text": "待云端开通"},
                 "report_blocker": "",
                 "preview": {"models": [{"model": "gpt-4o-mini", "min_price": "0.35"}]}},
        "report": {"state": "idle", "text": "", "at": ""},
        "protocol": facts.DEFAULT_UPSTREAM_PROTOCOL,
        "base_url": "", "secret_seen": "未保存", "discover_note": "",
        "limits": {}, "usage": [], "note": "",
    })
    plan.update(over)
    sections["token_plan"] = plan
    return ds.Snapshot(sections)


def test_token_plan_page_has_the_three_steps():
    view = vw.build_view("token_plan", _plan_snapshot())
    keys = {field.key for field in view.fields}
    assert {"protocol", "base_url", "upstream_secret", "min_price", "bid_cloud"} <= keys
    protocol = next(field for field in view.fields if field.key == "protocol")
    assert protocol.choices == facts.UPSTREAM_PROTOCOLS
    secret = next(field for field in view.fields if field.key == "upstream_secret")
    assert secret.secret and secret.can_reveal()          # G7 的显示按钮一起用上
    assert not secret.prefill                             # 密钥框永不预填
    actions = {action.key for action in view.actions}
    assert {"token_plan.discover", "token_plan.save_price",
            "token_plan.preview_report", "token_plan.report"} <= actions


def test_model_table_shows_local_price_and_source():
    text = vw.build_view("token_plan", _plan_snapshot()).plain_text()
    assert "gpt-4o-mini" in text and "0.35 元/百万" in text
    assert "本机底价" in text and "未映射" in text            # 未映射模型如实标出
    assert "待云端开通" in text                               # 云端没开通就说清楚


def test_report_action_is_disabled_and_says_why_when_the_node_is_unbound():
    """R8-F6：具体 blocker（未绑定），不再说「云端接口未开通」。"""
    view = vw.build_view("token_plan", _plan_snapshot(bound=False))
    report = next(action for action in view.actions if action.key == "token_plan.report")
    assert report.enabled is False and "绑定" in report.reason


def test_report_action_is_enabled_without_the_auto_report_flag():
    """一次性上报不看 client.upstream.bid_report.enabled（默认 False）。"""
    view = vw.build_view("token_plan", _plan_snapshot())
    report = next(action for action in view.actions if action.key == "token_plan.report")
    assert report.enabled is True and report.reason == ""


def test_save_and_preview_stay_clickable_so_a_click_is_never_silent():
    """CR-20261119-CLIENT-TOKENPLAN-NOOP F4：置灰按钮点了不播报 = 「点了没反应」。

    前提不满足时由**动作**回一句人话（下面两条单测验话术），界面不再靠置灰静音。
    """
    empty = _plan_snapshot(bids={"rows": {}, "cloud": {"state": "pending"},
                                 "report_blocker": "", "preview": {"models": []}})
    view = vw.build_view("token_plan", empty)
    for key in ("token_plan.save_price", "token_plan.preview_report"):
        action = next(item for item in view.actions if item.key == key)
        assert action.enabled is True
    # 0.7.6：按钮文案改为「② 保存链接」（旧「保存接入并读取模型」）
    assert next(item for item in view.actions
                if item.key == "token_plan.discover").label == "② 保存链接"


# ─────────────────────────────────────────────── 动作（本地保存 / 预览 / 上报）
class _Source:
    """最小数据源：只实现 token_plan 域与底价需要的两个口子。"""

    def __init__(self, store, *, discover=None):
        self._store = store
        self._discover = discover
        self.calls = 0

    def snapshot(self, sections=None):
        return _plan_snapshot()

    def bids_store(self):
        return self._store

    def discover_upstream_models(self, base_url, protocol, secret):
        self.calls += 1
        if self._discover is not None:
            return self._discover(base_url, protocol, secret)
        return {"base_url": base_url, "protocol": protocol, "models": [], "rejected": [],
                "error_class": None, "http_status": 200, "latency_ms": 12,
                "mapped": 0, "total": 0, "note": "上游返回 0 个模型"}


def _controller(source) -> ctrl_mod.DesktopController:
    return ctrl_mod.DesktopController(source)


def test_wizard_step_shows_only_that_step_and_keeps_navigation():
    """五步向导：点第 4 步只看三价；导航与主操作仍在，不把整页表格糊在客户脸上。"""
    snapshot = _plan_snapshot()
    plan = dict(snapshot.sections["token_plan"])
    plan["step"] = 4
    plan["step_explicit"] = True
    plan["ui_v2"] = True
    snapshot.sections["token_plan"] = plan
    view = vw.build_view("token_plan", snapshot)
    keys = {field.key for field in view.fields}
    assert keys == {"wizard_step", "min_price", "price_in_cache_miss",
                    "price_in_cache_hit", "price_out", "bid_cloud"}
    actions = {action.key: action for action in view.actions}
    assert "token_plan.save_price" in actions
    assert "token_plan.step_5" in actions and "token_plan.step_all" in actions
    assert [key for key, action in actions.items() if action.primary] == [
        "token_plan.save_price"]
    # RM-078：旧版单价格退到「高级」，主路径只留三价；按钮文案不再两个「保存」。
    min_price = next(field for field in view.fields if field.key == "min_price")
    assert min_price.advanced is True
    full_actions = {action.key: action for action in
                    vw.build_view("token_plan", _plan_snapshot()).actions}
    assert full_actions["token_plan.open_price_drawer"].label == "编辑三价（弹窗）"
    assert full_actions["token_plan.save_price"].label == "保存本页三价"
    assert full_actions["token_plan.apply_suggested_price"].label == "填入建议价"
    # ui_v2=off 必须还是完整页面：旧截图/旧测试不因向导抖动
    plain_snapshot = _plan_snapshot()
    plain_plan = dict(plain_snapshot.sections["token_plan"])
    plain_plan["ui_v2"] = False
    plain_snapshot.sections["token_plan"] = plain_plan
    plain = vw.build_view("token_plan", plain_snapshot)
    assert "protocol" in {field.key for field in plain.fields}
    assert "token_plan.discover" in {action.key for action in plain.actions}


def test_step4_prefills_the_selected_rows_saved_prices():
    """RM-077 B1：选中有价行时，第 4 步必须回显已存三价，不能只显示空框/灰色建议价。"""
    snapshot = _plan_snapshot()
    plan = dict(snapshot.sections["token_plan"])
    plan["step"] = 4
    plan["step_explicit"] = True
    plan["ui_v2"] = True
    plan["selected_model"] = "gpt-4o-mini"
    bids = dict(plan["bids"])
    bids["vectors"] = {"gpt-4o-mini": {"price_in_cache_miss": "2",
                                       "price_in_cache_hit": "0.2",
                                       "price_out": "8"}}
    plan["bids"] = bids
    snapshot.sections["token_plan"] = plan

    fields = {field.key: field for field in vw.build_view("token_plan", snapshot).fields}
    assert fields["price_in_cache_miss"].value == "2"
    assert fields["price_in_cache_hit"].value == "0.2"
    assert fields["price_out"].value == "8"
    assert all(fields[key].prefill for key in
               ("price_in_cache_miss", "price_in_cache_hit", "price_out"))


def test_step4_inputs_show_prefilled_prices_in_a_real_window(tmp_path):
    """B1 真窗口复核：prefill=True 必须让输入框真的显示 2/0.2/8，而不是灰色建议价。"""
    import os
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        pytest.skip("需要真窗口（Xvfb 下 DISPLAY=:99 复跑）")
    import tkinter as tk
    from djb_node.desktop.app import DesktopApp

    source = _Source(_Store())
    source._home = str(tmp_path)
    controller = _controller(source)
    controller.selected["token_plan"] = "gpt-4o-mini"
    snapshot = _plan_snapshot()
    plan = dict(snapshot.sections["token_plan"])
    plan.update({"step": 4, "step_explicit": True, "ui_v2": True,
                 "selected_model": "gpt-4o-mini"})
    bids = dict(plan["bids"])
    bids["vectors"] = {"gpt-4o-mini": {"price_in_cache_miss": "2",
                                       "price_in_cache_hit": "0.2",
                                       "price_out": "8"}}
    plan["bids"] = bids
    snapshot.sections["token_plan"] = plan
    controller._snapshot = snapshot

    root = tk.Tk()
    try:
        application = DesktopApp(controller, root=root, prefs_home=tmp_path)
        application.show_view("token_plan")
        assert application._vars["price_in_cache_miss"].get() == "2"
        assert application._vars["price_in_cache_hit"].get() == "0.2"
        assert application._vars["price_out"].get() == "8"
    finally:
        root.destroy()


def test_switching_rows_refreshes_price_inputs_and_does_not_write_row_a_into_row_b(tmp_path):
    """B2（P0）：切行后输入框必须变成新行的价；直接保存不能把上一行的价写进新行。"""
    import os
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        pytest.skip("需要真窗口（Xvfb 下 DISPLAY=:99 复跑）")
    import tkinter as tk
    from djb_node.desktop.app import DesktopApp

    source = _Source(_Store())
    source._home = str(tmp_path)
    book = bids_mod.BidBook(source._store)
    book.set_prices("gpt-4o-mini", "2", "0.2", "8")
    book.set_prices("gpt-4o", "4", "0.4", "16")
    controller = _controller(source)
    controller.selected["token_plan"] = "gpt-4o-mini"
    snapshot = _plan_snapshot()
    plan = dict(snapshot.sections["token_plan"])
    plan.update({"step": 4, "step_explicit": True, "ui_v2": True,
                 "selected_model": "gpt-4o-mini"})
    plan["models"] = list(plan["models"]) + [
        {"model": "gpt-4o", "upstream_id": "up_1", "canonical": "gpt-4o",
         "enabled": True, "announceable": True}]
    bids = dict(plan["bids"])
    bids["rows"] = {"gpt-4o-mini": {"min_price": "8"},
                    "gpt-4o": {"min_price": "16"}}
    bids["vectors"] = {
        "gpt-4o-mini": {"price_in_cache_miss": "2", "price_in_cache_hit": "0.2",
                        "price_out": "8"},
        "gpt-4o": {"price_in_cache_miss": "4", "price_in_cache_hit": "0.4",
                   "price_out": "16"},
    }
    plan["bids"] = bids
    snapshot.sections["token_plan"] = plan
    controller._snapshot = snapshot

    root = tk.Tk()
    try:
        application = DesktopApp(controller, root=root, prefs_home=tmp_path)
        application.show_view("token_plan")
        assert application._vars["price_in_cache_miss"].get() == "2"
        target = None
        for child in application._tree.get_children():
            if str(application._tree.item(child, "values")[0]) == "gpt-4o":
                target = child
                break
        assert target is not None
        application._tree.selection_set(target)
        application._on_row_select()

        assert application._vars["price_in_cache_miss"].get() == "4"
        assert application._vars["price_in_cache_hit"].get() == "0.4"
        assert application._vars["price_out"].get() == "16"
        application._confirm = lambda _message: True
        application._on_action("token_plan.save_price")
        loaded = bids_mod.BidBook(source._store).load_vectors()
        for model, expected in (
                ("gpt-4o-mini", {"price_in_cache_miss": "2",
                                 "price_in_cache_hit": "0.2", "price_out": "8"}),
                ("gpt-4o", {"price_in_cache_miss": "4",
                            "price_in_cache_hit": "0.4", "price_out": "16"})):
            assert {key: loaded[model].get(key) for key in expected} == expected
    finally:
        root.destroy()


def test_continuous_share_shows_real_flag_state_and_can_be_toggled(tmp_path, monkeypatch):
    """持续共享：视图只读 controller 注入的真状态；开关真的写本机 flag（默认关）。"""
    from djb_node.config import Paths, load_config

    # 0.7.6：ui_v2 默认 True 会按推荐步只显示第 2 步；本用例看整页字段 → 用回滚开关
    monkeypatch.setenv("DJB_FLAG_CLIENT_TOKENPLAN_UI_V2", "false")
    source = _Source(_Store())
    source._home = str(tmp_path)
    controller = _controller(source)
    view = controller.show("token_plan")
    field = next(item for item in view.fields if item.key == "auto_report")
    assert "未开启" in field.value
    enable = next(action for action in view.actions
                  if action.key == "token_plan.enable_auto_report")
    assert enable.enabled is True
    result = controller.action("token_plan.enable_auto_report")
    assert result.ok and "已开启持续共享" in result.message
    assert bids_mod.report_enabled(load_config(Paths(str(tmp_path)))) is True
    view2 = controller.show("token_plan")
    assert "已开启" in next(item for item in view2.fields
                            if item.key == "auto_report").value
    assert any(action.key == "token_plan.disable_auto_report" for action in view2.actions)
    result2 = controller.action("token_plan.disable_auto_report")
    assert result2.ok and "已关闭持续共享" in result2.message
    assert bids_mod.report_enabled(load_config(Paths(str(tmp_path)))) is False


def test_price_drawer_action_returns_the_selected_rows_three_prices():
    """第 3 步抽屉：动作只回当前行三价，不写盘；保存仍走 save_price 的校验。"""
    store = _Store()
    bids_mod.BidBook(store).set_prices("gpt-4o-mini", "0.30", "0.03", "1.20")
    controller = _controller(_Source(store))
    controller.selected["token_plan"] = "gpt-4o-mini"
    result = controller.action("token_plan.open_price_drawer")
    assert result.ok and result.effect == "price_drawer"
    assert result.payload == {"model": "gpt-4o-mini",
                              "price_in_cache_miss": "0.3",
                              "price_in_cache_hit": "0.03",
                              "price_out": "1.2"}
    empty = _controller(_Source(_Store())).action("token_plan.open_price_drawer")
    assert not empty.ok and "选一行" in empty.message


def test_save_price_writes_local_book_and_never_reports():
    store = _Store()
    controller = _controller(_Source(store))
    controller.show("token_plan")
    controller.selected["token_plan"] = "gpt-4o-mini"
    controller.set_draft("min_price", "0.42")
    result = controller.action("token_plan.save_price", confirm=lambda _m: True)
    assert result.ok and "0.42" in result.message and "未上报" in result.message
    assert bids_mod.BidBook(store).load()["gpt-4o-mini"]["min_price"] == "0.42"


def test_save_price_requires_a_selected_row():
    controller = _controller(_Source(_Store()))
    result = controller.action("token_plan.save_price", confirm=lambda _m: True)
    assert not result.ok and "选一行" in result.message


def test_zero_price_is_refused_before_it_reaches_the_cloud():
    store = _Store()
    controller = _controller(_Source(store))
    controller.selected["token_plan"] = "gpt-4o-mini"
    controller.set_draft("min_price", "0")
    result = controller.action("token_plan.save_price", confirm=lambda _m: True)
    assert not result.ok and "0.01" in result.message
    assert bids_mod.BidBook(store).load() == {}


def test_report_without_a_local_config_dir_refuses_to_send():
    """R8-F6：一次性上报会真发；没有本机配置目录时必须拒绝，绝不假成功。"""
    controller = _controller(_Source(_Store()))
    controller.selected["token_plan"] = "gpt-4o-mini"
    controller.set_draft("min_price", "0.5")
    controller.action("token_plan.save_price", confirm=lambda _m: True)
    result = controller.action("token_plan.report")
    assert not result.ok and "未发送" in result.message


def test_preview_lists_what_would_be_reported():
    controller = _controller(_Source(_Store()))
    controller.selected["token_plan"] = "gpt-4o-mini"
    controller.set_draft("min_price", "0.5")
    controller.action("token_plan.save_price", confirm=lambda _m: True)
    result = controller.action("token_plan.preview_report")
    assert result.ok and "gpt-4o-mini=0.5" in result.message
    assert result.payload["payload"]["models"] == [{"model": "gpt-4o-mini",
                                                    "min_price": "0.5"}]


def test_discover_runs_through_the_source_and_reports_counts():
    source = _Source(_Store(), discover=lambda base, proto, secret: {
        "base_url": base, "protocol": proto, "error_class": None, "http_status": 200,
        "latency_ms": 20, "mapped": 1,
        "models": [{"model": "gpt-4o-mini", "canonical": "gpt-4o-mini", "state": "mapped"}],
        "rejected": [], "total": 1, "note": "读到模型清单了"})
    controller = _controller(source)
    controller.set_draft("base_url", "https://api.example.com/v1")
    controller.set_draft("protocol", "openai-chat")
    result = controller.action("token_plan.discover")
    assert result.ok and "1 个模型" in result.message and "目录 1 个" in result.message
    assert source.calls == 1
    assert controller.last_discover["total"] == 1


class _Cli:
    """假本机命令通道：记录 argv / stdin（**密钥绝不出现在 argv 里**由下面的断言验）。"""

    def __init__(self, *, upstreams=(), add_payload=None, add_error=None):
        self._upstreams = [dict(item) for item in upstreams]
        self._add_payload = add_payload
        self._add_error = add_error
        self.calls: list[tuple[list[str], str | None]] = []

    def __call__(self, argv, stdin_text=None):
        words = list(argv)
        self.calls.append((words, stdin_text))
        if words[:2] == ["upstream", "list"]:
            return {"upstreams": [dict(item) for item in self._upstreams], "count": len(self._upstreams)}
        if words[:2] == ["upstream", "add"]:
            if self._add_error is not None:
                raise ctrl_mod.ProviderError(self._add_error)
            payload = dict(self._add_payload or {})
            record = {"id": "up_new01", "access_type": "A1",
                      "base_url": words[words.index("--base-url") + 1]}
            payload.setdefault("upstream", record)
            payload.setdefault("declare", {"declared": False, "reason": "daemon 未运行"})
            self._upstreams.append(record)
            return payload
        raise AssertionError("意外的本机命令：" + " ".join(words))


def _discovered_model_list():
    return lambda base, proto, secret: {
        "base_url": base, "protocol": proto, "error_class": None, "http_status": 200,
        "latency_ms": 20, "mapped": 2,
        "models": [{"model": "gpt-4o-mini", "canonical": "gpt-4o-mini", "state": "mapped"},
                   {"model": "deepseek-chat", "canonical": None, "state": "unmapped"}],
        "rejected": [], "total": 2, "note": ""}


def test_discover_saves_the_upstream_and_keeps_the_secret_out_of_argv():
    """F1：读完清单要真的落成一条 A1 上游；密钥只走 stdin。"""
    cli = _Cli()
    controller = ctrl_mod.DesktopController(_Source(_Store(), discover=_discovered_model_list()),
                                            cli=cli)
    controller.set_draft("base_url", "https://api.example.com/v1")
    controller.set_draft("protocol", "openai-chat")
    controller.set_draft("upstream_secret", "sk-unit-test-123456")
    result = controller.action("token_plan.discover")

    assert result.ok and "2 个模型" in result.message
    assert "已添加上游 up_new01" in result.message
    add = [call for call in cli.calls if call[0][:2] == ["upstream", "add"]]
    assert len(add) == 1
    words, stdin_text = add[0]
    assert "sk-unit-test-123456" not in " ".join(words)        # 密钥不进 argv
    assert "--secret-stdin" in words
    assert stdin_text.strip() == "sk-unit-test-123456"         # 只经 stdin
    assert words[words.index("--models") + 1] == "gpt-4o-mini,deepseek-chat"
    assert words[words.index("--protocol") + 1] == "openai-chat"
    assert result.payload["forget"] == ["upstream_secret"]     # 存好之后密钥框回空
    assert controller.discover_message in result.message       # F3：结论常驻页面


def test_discover_does_not_add_the_same_endpoint_twice():
    cli = _Cli(upstreams=[{"id": "up_old", "base_url": "https://api.example.com/v1/"}])
    controller = ctrl_mod.DesktopController(_Source(_Store(), discover=_discovered_model_list()),
                                            cli=cli)
    controller.set_draft("base_url", "https://api.example.com/v1")
    result = controller.action("token_plan.discover")
    assert "已经接入过" in result.message and "up_old" in result.message
    assert not [call for call in cli.calls if call[0][:2] == ["upstream", "add"]]


def test_discover_without_a_cli_channel_says_the_list_was_not_saved():
    controller = ctrl_mod.DesktopController(_Source(_Store(), discover=_discovered_model_list()))
    controller.set_draft("base_url", "https://api.example.com/v1")
    result = controller.action("token_plan.discover")
    assert result.ok and "没有被保存" in result.message


def test_discover_reports_a_failed_save_without_claiming_success():
    cli = _Cli(add_error="B 类接入必须显式 --kind")
    controller = ctrl_mod.DesktopController(_Source(_Store(), discover=_discovered_model_list()),
                                            cli=cli)
    controller.set_draft("base_url", "https://api.example.com/v1")
    result = controller.action("token_plan.discover")
    assert "保存接入失败" in result.message and "没有创建上游" in result.message


def test_discover_without_a_link_asks_for_it_first():
    source = _Source(_Store())
    controller = _controller(source)
    result = controller.action("token_plan.discover")
    # RC15-039 #37：界面上统一叫「请求地址」（以前一处叫「请求链接」，客户以为是两个字段）
    assert not result.ok and "请求地址" in result.message
    assert source.calls == 0                              # 不发半个请求


def test_discover_failure_surfaces_the_reason_not_a_fake_success():
    source = _Source(_Store(), discover=lambda base, proto, secret: {
        "base_url": base, "protocol": proto, "error_class": "unauthorized",
        "http_status": 401, "latency_ms": 9, "models": [], "rejected": [],
        "mapped": 0, "total": 0, "note": "密钥无效，或这个 Key 没有读模型列表的权限"})
    controller = _controller(source)
    controller.set_draft("base_url", "https://api.example.com/v1")
    result = controller.action("token_plan.discover")
    assert not result.ok and "密钥无效" in result.message


def test_selected_model_and_price_are_injected_into_the_view():
    store = _Store()
    bids_mod.BidBook(store).set_price("gpt-4o-mini", "0.35")
    controller = _controller(_Source(store))
    controller.selected["token_plan"] = "gpt-4o-mini"
    view = controller.show("token_plan")
    hint = next(field for field in view.fields if field.key == "min_price").hint
    assert "gpt-4o-mini" in hint and "0.35" in hint


# ─────────────────────────────────────────────── 真窗口：协议是只读下拉
@pytest.mark.parametrize("has_display", [True])
def test_protocol_renders_as_a_readonly_combobox(has_display, monkeypatch):
    tk = pytest.importorskip("tkinter")
    from djb_node.desktop.app import DesktopApp

    try:
        root = tk.Tk()
    except Exception:                                  # pragma: no cover - 无显示
        pytest.skip("没有可用的 Tk 显示")
    store = _Store()
    app = DesktopApp(_controller(_Source(store)), root=root)
    try:
        app.show_view("token_plan")
        root.update()
        widget = app._entry_for("protocol")
        assert widget is not None
        assert widget.winfo_class() == "TCombobox"
        assert str(widget.cget("state")) == "readonly"
        assert list(widget.cget("values")) == list(facts.UPSTREAM_PROTOCOLS)
        # 密钥框：掩码 + 有「显示」按钮（G7）
        secret = app._entry_for("upstream_secret")
        assert str(secret.cget("show")) == "•"
        assert "upstream_secret" in app._reveal_buttons
    finally:
        app.stop()                                   # stop() 已经销毁窗口
        try:
            root.destroy()
        except Exception:                             # pragma: no cover - 已销毁
            pass

def test_token_plan_primary_follows_the_stage():
    """2026-11-19 全功能 UX 复查：七颗按钮同一权重时客户不知道下一步。

    主操作必须随阶段走，且全程只能有一颗 primary。
        """
    # ① 没上游 → 添加上游
    view = vw.build_view("token_plan", _plan_snapshot())
    primaries = [a.key for a in view.actions if a.primary]
    assert primaries == ["token_plan.add_upstream"]

    # ② 有上游但没有可上报底价 → 退到「预览将上报的内容」
    view2 = vw.build_view(
        "token_plan",
        _plan_snapshot(base_url="https://api.example.com/v1", secret_seen="已保存",
                       bids={"rows": {}, "cloud": {"state": "ok", "source": "cloud"},
                             "report_blocker": "", "preview": {"models": []}}),
    )
    primaries2 = [a.key for a in view2.actions if a.primary]
    assert len(primaries2) == 1
    assert primaries2 == ["token_plan.preview_report"]

    # ③ 有上游且上报可用 → 主操作是上报
    view3 = vw.build_view(
        "token_plan",
        _plan_snapshot(base_url="https://api.example.com/v1", secret_seen="已保存",
                       bids={"rows": {"gpt-4o-mini": {"min_price": "0.35"}},
                             "cloud": {"state": "ok", "source": "cloud"},
                             "report_blocker": "", "preview": {"models": []}}),
    )
    primaries3 = [a.key for a in view3.actions if a.primary]
    assert primaries3 == ["token_plan.report"]


# ─────────────────────────────────────────────── v2 三价（TOKENPLAN v1）
def test_v2_three_prices_round_trip_and_compat_min_price():
    store = _Store()
    book = bids_mod.BidBook(store)
    written = book.set_prices("gpt-4o-mini", "0.30", "0.03", "1.20")
    assert written == {"price_in_cache_miss": "0.3", "price_in_cache_hit": "0.03",
                       "price_out": "1.2"}
    loaded = book.load_vectors()["gpt-4o-mini"]
    assert loaded["price_in_cache_miss"] == "0.3"
    assert loaded["price_in_cache_hit"] == "0.03"
    assert loaded["price_out"] == "1.2"
    # 旧字段 = max(miss,out) 向上取整到分；旧云端读它不会低于三价最高分量
    assert loaded["min_price"] == "1.2"
    assert store.kv[bids_mod.BIDS_KV_KEY]["version"] == 2


def test_v2_blank_miss_and_hit_mean_zero_out_is_required():
    book = bids_mod.BidBook(_Store())
    assert book.set_prices("m1", "", "", "0.5") == {
        "price_in_cache_miss": "0", "price_in_cache_hit": "0", "price_out": "0.5"}
    with pytest.raises(ValueError):
        book.set_prices("m2", "0.3", "0.03", "")


def test_v1_ledger_reads_as_three_equal_prices():
    store = _Store()
    store.set_kv(bids_mod.BIDS_KV_KEY, {"version": 1, "bids": {
        "old": {"min_price": "0.35", "mode": "auto_best"}}})
    item = bids_mod.BidBook(store).load_vectors()["old"]
    assert {item["price_in_cache_miss"], item["price_in_cache_hit"],
            item["price_out"]} == {"0.35"}


def test_v2_report_payload_has_vectors_but_keeps_models_shape():
    book = bids_mod.BidBook(_Store())
    book.set_prices("gpt-4o-mini", "0.30", "0.03", "1.20")
    payload = book.report_payload()
    assert payload["models"] == [{"model": "gpt-4o-mini", "min_price": "1.2"}]
    assert payload["price_vectors"] == [{
        "model": "gpt-4o-mini", "price_in_cache_miss": "0.3",
        "price_in_cache_hit": "0.03", "price_out": "1.2"}]
    assert payload["schema"] == 2


def test_save_three_prices_writes_v2_and_view_shows_three_columns():
    store = _Store()
    controller = _controller(_Source(store))
    controller.selected["token_plan"] = "gpt-4o-mini"
    controller.set_draft("price_in_cache_miss", "0.30")
    controller.set_draft("price_in_cache_hit", "0.03")
    controller.set_draft("price_out", "1.20")
    result = controller.action("token_plan.save_price", confirm=lambda _m: True)
    assert result.ok and "未命中 0.3" in result.message and "输出 1.2" in result.message
    assert controller.drafts.get("price_in_cache_miss") in (None, "")
    vector = bids_mod.BidBook(store).load_vectors()["gpt-4o-mini"]
    assert (vector["price_in_cache_miss"], vector["price_in_cache_hit"],
            vector["price_out"]) == ("0.3", "0.03", "1.2")

    snapshot = _plan_snapshot()
    plan = dict(snapshot.sections["token_plan"])
    plan["bids"] = {"rows": {"gpt-4o-mini": {"min_price": "1.2"}},
                    "vectors": {"gpt-4o-mini": {"price_in_cache_miss": "0.3",
                                                "price_in_cache_hit": "0.03",
                                                "price_out": "1.2"}},
                    "cloud": {"state": "pending", "text": "待云端开通"},
                    "report_blocker": "",
                    "preview": {"models": []}}
    snapshot.sections["token_plan"] = plan
    view = vw.build_view("token_plan", snapshot)
    assert "未命中" in view.table.columns and "命中" in view.table.columns \
        and "输出" in view.table.columns
    assert "0.03 元/百万" in view.plain_text() and "1.2 元/百万" in view.plain_text()


def test_zero_cache_price_survives_save_and_reload():
    """0 是合法缓存价（免费缓存），不能被 ``or`` 吞成 legacy 价。"""
    store = _Store()
    book = bids_mod.BidBook(store)
    book.set_prices("gpt-4o-mini", "0", "0", "0.5")
    loaded = book.load_vectors()["gpt-4o-mini"]
    assert loaded["price_in_cache_miss"] == "0"
    assert loaded["price_in_cache_hit"] == "0"
    assert loaded["price_out"] == "0.5"
    assert loaded["min_price"] == "0.5"


# ─────────────────────────────────────────── RM-076：建议价占位 / 一键采用
def test_suggested_price_values_only_uses_positive_input_output_and_10pct_hit():
    values = vw._suggested_price_values({
        "input_minor_per_million": 150, "output_minor_per_million": 600,
        "price_min_minor": 999, "price_max_minor": 999,
    })
    assert values == {"price_in_cache_miss": "1.5",
                      "price_in_cache_hit": "0.15", "price_out": "6"}
    # 0 / 缺字段不补 0：没有建议就不显示占位
    assert vw._suggested_price_values({"input_minor_per_million": 0,
                                        "output_minor_per_million": 0}) == {}
    assert vw._suggested_price_values({"input_minor_per_million": 100}) == {
        "price_in_cache_miss": "1", "price_in_cache_hit": "0.1"}


def test_suggested_price_placeholders_and_apply_action_are_wired_to_the_selected_row():
    snapshot = _plan_snapshot()
    plan = dict(snapshot.sections["token_plan"])
    plan["selected_model"] = "gpt-4o-mini"
    plan["bids"] = dict(plan["bids"])
    plan["bids"]["cloud"] = {"state": "ok", "models": [{
        "model": "gpt-4o-mini", "input_minor_per_million": 150,
        "output_minor_per_million": 600}]}
    snapshot.sections["token_plan"] = plan
    view = vw.build_view("token_plan", snapshot)
    fields = {field.key: field for field in view.fields}
    assert fields["price_in_cache_miss"].placeholder == "1.5"
    assert fields["price_in_cache_hit"].placeholder == "0.15"
    assert fields["price_out"].placeholder == "6"
    action = next(item for item in view.actions
                  if item.key == "token_plan.apply_suggested_price")
    assert action.enabled is True and action.reason == ""


def test_apply_suggested_price_returns_payload_without_saving_the_ledger():
    source = _Source(_Store())
    controller = _controller(source)
    controller.selected["token_plan"] = "gpt-4o-mini"
    snapshot = _plan_snapshot()
    plan = dict(snapshot.sections["token_plan"])
    plan["bids"] = dict(plan["bids"])
    plan["bids"]["cloud"] = {"state": "ok", "models": [{
        "model": "gpt-4o-mini", "input_minor_per_million": 150,
        "output_minor_per_million": 600}]}
    snapshot.sections["token_plan"] = plan
    controller._snapshot = snapshot
    result = controller.action("token_plan.apply_suggested_price")
    assert result.ok and result.effect == "apply_price"
    assert result.payload == {"price_in_cache_miss": "1.5",
                              "price_in_cache_hit": "0.15", "price_out": "6"}
    # 一键采用只填表，不写账本；必须再点保存
    assert source._store.kv.get(bids_mod.BIDS_KV_KEY) is None


def test_apply_suggested_price_is_disabled_when_cloud_has_no_suggestion():
    view = vw.build_view("token_plan", _plan_snapshot())
    action = next(item for item in view.actions
                  if item.key == "token_plan.apply_suggested_price")
    assert action.enabled is False
    assert "建议价暂缺" in action.reason or "先选" in action.reason


def test_placeholder_is_gray_and_never_submitted_as_a_price(tmp_path):
    """真窗口：建议价只做占位；点保存时提交的是采用后的值，不是占位文本。"""
    import os
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        pytest.skip("需要真窗口（Xvfb 下 DISPLAY=:99 复跑）")
    import tkinter as tk
    from djb_node.desktop.app import DesktopApp

    source = _Source(_Store())
    source._home = str(tmp_path)
    controller = _controller(source)
    controller.selected["token_plan"] = "gpt-4o-mini"
    snapshot = _plan_snapshot()
    plan = dict(snapshot.sections["token_plan"])
    plan["bids"] = dict(plan["bids"])
    plan["bids"]["cloud"] = {"state": "ok", "models": [{
        "model": "gpt-4o-mini", "input_minor_per_million": 150,
        "output_minor_per_million": 600}]}
    snapshot.sections["token_plan"] = plan
    controller._snapshot = snapshot

    root = tk.Tk()
    root.geometry("1200x800")
    try:
        application = DesktopApp(controller, root=root, prefs_home=tmp_path)
        application._confirm = lambda _message: True
        application.show_view("token_plan")
        entry = application._entry_for("price_in_cache_miss")
        assert entry is not None and entry.get() == "1.5"       # 灰色占位可见
        # 一键采用：填入 1.5 / 0.15 / 6（仍不落盘）
        application._on_action("token_plan.apply_suggested_price")
        assert entry.get() == "1.5"
        # 再点保存：提交的是输入框里的真实值；占位没有被当成空值/文本写进草稿
        application._on_action("token_plan.save_price")
        saved = source._store.kv[bids_mod.BIDS_KV_KEY]["bids"]["gpt-4o-mini"]
        assert saved["price_in_cache_miss"] == "1.5"
        assert saved["price_in_cache_hit"] == "0.15"
        assert saved["price_out"] == "6"
    finally:
        root.destroy()


def _price_snapshot_with_suggestion() -> ds.Snapshot:
    snapshot = _plan_snapshot()
    plan = dict(snapshot.sections["token_plan"])
    plan["selected_model"] = "gpt-4o-mini"
    plan["bids"] = dict(plan["bids"])
    plan["bids"]["cloud"] = {"state": "ok", "models": [{
        "model": "gpt-4o-mini", "input_minor_per_million": 150,
        "output_minor_per_million": 600}]}
    snapshot.sections["token_plan"] = plan
    return snapshot


def test_clicking_save_with_only_gray_placeholders_is_a_noop_and_keeps_old_price(tmp_path):
    """P0：没点“采用建议价”直接保存，不能把既有底价删掉。"""
    import os
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        pytest.skip("需要真窗口（Xvfb 下 DISPLAY=:99 复跑）")
    import tkinter as tk
    from djb_node.desktop.app import DesktopApp

    source = _Source(_Store())
    source._home = str(tmp_path)
    book = bids_mod.BidBook(source._store)
    book.set_prices("gpt-4o-mini", "2.00", "0.20", "8.00")
    controller = _controller(source)
    controller.selected["token_plan"] = "gpt-4o-mini"
    controller._snapshot = _price_snapshot_with_suggestion()

    root = tk.Tk()
    try:
        application = DesktopApp(controller, root=root, prefs_home=tmp_path)
        toasts: list[tuple[str, bool]] = []
        application._toast = lambda message, ok=True: toasts.append((str(message), bool(ok)))
        application._confirm = lambda _message: True
        application.show_view("token_plan")
        application._on_action("token_plan.save_price")
        loaded = bids_mod.BidBook(source._store).load_vectors()["gpt-4o-mini"]
        assert loaded["price_in_cache_miss"] == "2"       # 旧价还在，没被删
        assert toasts and "不会自动保存" in toasts[-1][0]
    finally:
        root.destroy()


def test_clicking_save_with_all_price_fields_blank_does_not_delete_existing_price(tmp_path):
    """RM-078 P0：三价全空时点保存，不能把已有报价删掉（客户只是切到第 4 步看一眼）。"""
    source = _Source(_Store())
    source._home = str(tmp_path)
    book = bids_mod.BidBook(source._store)
    book.set_prices("gpt-4o-mini", "2.00", "0.20", "8.00")
    controller = _controller(source)
    controller.selected["token_plan"] = "gpt-4o-mini"
    for key in ("min_price", "price_in_cache_miss", "price_in_cache_hit", "price_out"):
        controller.drafts.pop(key, None)

    result = controller.action("token_plan.save_price", confirm=lambda _message: True)

    assert result.ok is False
    assert "没有删除" in result.message
    loaded = bids_mod.BidBook(source._store).load_vectors()["gpt-4o-mini"]
    assert loaded["price_in_cache_miss"] == "2"
    assert loaded["price_in_cache_hit"] == "0.2"
    assert loaded["price_out"] == "8"


def test_typing_the_exact_suggested_numbers_saves_them_and_is_not_treated_as_placeholder(tmp_path):
    """P0：用户手打与灰色建议完全相同的数字，必须按真实输入保存。"""
    import os
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        pytest.skip("需要真窗口（Xvfb 下 DISPLAY=:99 复跑）")
    import tkinter as tk
    from djb_node.desktop.app import DesktopApp

    source = _Source(_Store())
    source._home = str(tmp_path)
    controller = _controller(source)
    controller.selected["token_plan"] = "gpt-4o-mini"
    controller._snapshot = _price_snapshot_with_suggestion()

    root = tk.Tk()
    try:
        application = DesktopApp(controller, root=root, prefs_home=tmp_path)
        application._confirm = lambda _message: True
        application.show_view("token_plan")
        for key, value in (("price_in_cache_miss", "1.5"),
                           ("price_in_cache_hit", "0.15"),
                           ("price_out", "6")):
            entry = application._entry_for(key)
            entry.event_generate("<FocusIn>")         # 真实聚焦：占位清空，交回用户
            application._vars[key].set(value)         # 手打与建议相同的数字
        # 二次聚焦不能把用户手打的同值当成占位抹掉（R2 B8）
        miss_entry = application._entry_for("price_in_cache_miss")
        miss_entry.event_generate("<FocusOut>")
        miss_entry.event_generate("<FocusIn>")
        assert application._vars["price_in_cache_miss"].get() == "1.5"
        application._on_action("token_plan.save_price")
        saved = source._store.kv[bids_mod.BIDS_KV_KEY]["bids"]["gpt-4o-mini"]
        assert (saved["price_in_cache_miss"], saved["price_in_cache_hit"],
                saved["price_out"]) == ("1.5", "0.15", "6")
    finally:
        root.destroy()


def test_placeholder_is_not_carried_to_a_model_without_suggestion(tmp_path):
    """B2：切到无建议的模型，上一个模型的灰色建议不能以黑字留在输入框。"""
    import os
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        pytest.skip("需要真窗口（Xvfb 下 DISPLAY=:99 复跑）")
    import tkinter as tk
    from djb_node.desktop.app import DesktopApp

    source = _Source(_Store())
    source._home = str(tmp_path)
    controller = _controller(source)
    controller.selected["token_plan"] = "gpt-4o-mini"
    controller._snapshot = _price_snapshot_with_suggestion()
    root = tk.Tk()
    try:
        application = DesktopApp(controller, root=root, prefs_home=tmp_path)
        application.show_view("token_plan")
        assert application._entry_for("price_in_cache_miss").get() == "1.5"
        # 切到另一行（没有云端建议）并重画：旧占位不应进 _form_keep
        controller.selected["token_plan"] = "internal-x"
        application.show_view("token_plan")
        assert application._entry_for("price_in_cache_miss").get() == ""
        assert "price_in_cache_miss" not in (application._form_keep.get("token_plan") or {})
    finally:
        root.destroy()
