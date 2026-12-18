# SPDX-License-Identifier: Apache-2.0
"""0.7.8 / #9（CHG-20261219-02 §17.5 / 图 09）：收据页筛选（全本机）+ 60 s 缓存。

覆盖：
* datasource：60 s 内只请求云端一次；过期/强制重拉（invalidate）/开关关 → 重新请求；
* views：时间（默认近 7 天）/状态/本机校验/模型/搜索 五筛选 + 汇总行 + 空态 + 模型列；
* controller：``receipts.filter``（白名单拒绝 + 本机视图状态）与 ``receipts.refresh``（清缓存）。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from djb_node.desktop import datasource as ds
from djb_node.desktop import views as vw
from djb_node.desktop.controller import DesktopController
from djb_node.desktop.datasource import FakeDataSource, LocalDataSource

NOW = datetime(2026, 12, 19, 2, 0, tzinfo=timezone.utc)


class FakeStore:
    def receipts(self, limit=200):
        return []

    def get_kv(self, key):
        return None


class CountingCloud:
    """契约桩：记 ``fetch("receipts")`` 次数。"""

    def __init__(self, rows):
        self.rows = list(rows)
        self.calls = 0

    def fetch(self, kind):
        if kind == "receipts":
            self.calls += 1
            return {"items": list(self.rows), "next_cursor": None, "truncated": False}
        return {"items": [], "next_cursor": None, "truncated": False}

    def earnings(self):
        return {"settled": None, "pending": None, "payouts": [], "currency": "USDT", "note": ""}

    def profile(self):
        return {}


def _row(rid, *, state="accepted", when="2026-12-18T10:00:00Z", model="claude-sonnet-4",
         check="no_local", tokens=10):
    return {"receipt_id": rid, "state": state, "created_at": when, "tokens": tokens,
            "model": model, "local_check": check}


def _make_source(rows, *, clock):
    cloud = CountingCloud(rows)
    source = LocalDataSource(home="/tmp/djb-rcpt-filter-test", cloud=cloud,
                             runner=lambda argv: {}, facts=lambda: {}, which=lambda name: None,
                             bench=lambda **kw: {}, store_factory=lambda path: FakeStore(),
                             clock=clock)
    return source, cloud


# ───────────────────────────────────────────────────────── 缓存（datasource）
def test_receipts_cache_serves_within_60s_then_refetches(monkeypatch):
    monkeypatch.setenv("DJB_FLAG_CLIENT_SNAPSHOT_CACHE", "true")
    now = [1_000_000.0]
    source, cloud = _make_source([_row("r1")], clock=lambda: now[0])
    first = source._receipts()
    assert first["cache"]["cached"] is False and cloud.calls == 1
    second = source._receipts()
    assert cloud.calls == 1 and second["cache"]["cached"] is True
    assert second["cache"]["ttl_s"] == 60
    assert second["rows"][0]["receipt_id"] == "r1"     # 缓存命中仍返回同样的行
    now[0] += 61
    third = source._receipts()
    assert cloud.calls == 2 and third["cache"]["cached"] is False


def test_invalidate_receipts_cache_forces_a_real_refetch(monkeypatch):
    monkeypatch.setenv("DJB_FLAG_CLIENT_SNAPSHOT_CACHE", "true")
    source, cloud = _make_source([_row("r1")], clock=lambda: 1_000_000.0)
    source._receipts()
    source._receipts()
    assert cloud.calls == 1
    source.invalidate_receipts_cache()
    after = source._receipts()
    assert cloud.calls == 2 and after["cache"]["cached"] is False


def test_flag_off_disables_the_receipts_cache(monkeypatch):
    monkeypatch.setenv("DJB_FLAG_CLIENT_SNAPSHOT_CACHE", "false")
    source, cloud = _make_source([_row("r1")], clock=lambda: 1_000_000.0)
    source._receipts()
    source._receipts()
    assert cloud.calls == 2                        # 开关关 → 每次刷新都实时取数（旧行为）


# ───────────────────────────────────────────────────────── 筛选（本机）
def _filters(**kw):
    base = {"time": "7d", "state": "all", "check": "all", "model": "all", "q": ""}
    base.update(kw)
    return base


def test_time_filter_default_is_last_7_days_and_all_keeps_old_rows():
    old = _row("old", when="2026-11-01T00:00:00Z")
    new = _row("new", when="2026-12-18T00:00:00Z")
    rows = [old, new]
    assert [r["receipt_id"] for r in vw._filter_receipts(rows, _filters(), now=NOW)] == ["new"]
    assert [r["receipt_id"] for r in vw._filter_receipts(rows, _filters(time="all"),
                                                         now=NOW)] == ["old", "new"]
    assert [r["receipt_id"] for r in vw._filter_receipts(rows, _filters(time="30d"),
                                                         now=NOW)] == ["new"]
    same_day = _row("today", when="2026-12-19T01:00:00Z")
    assert [r["receipt_id"] for r in vw._filter_receipts([same_day], _filters(time="today"),
                                                         now=NOW)] == ["today"]


def test_state_and_check_and_model_and_query_filters():
    rows = [
        _row("accepted-1", state="accepted", check="no_local", model="claude-sonnet-4"),
        _row("verified-1", state="verified", check="match", model="claude-opus-5"),
        _row("pending-1", state="pending", check="mismatch", model="claude-sonnet-4"),
        _row("rejected-1", state="rejected", check="unreadable", model="deepseek-v3"),
        _row("expired-1", state="expired", check="local_only", model="claude-sonnet-4"),
    ]
    def ids(**kw):
        return [r["receipt_id"] for r in vw._filter_receipts(rows, _filters(**kw), now=NOW)]
    assert ids(state="settled") == ["accepted-1", "verified-1"]
    assert ids(state="rejected") == ["rejected-1"]
    assert ids(state="expired") == ["expired-1"]
    assert ids(check="match") == ["verified-1"]
    assert ids(check="mismatch") == ["pending-1"]
    assert ids(check="unverified") == ["accepted-1", "rejected-1", "expired-1"]
    assert ids(model="claude-sonnet-4") == ["accepted-1", "pending-1", "expired-1"]
    assert ids(q="OPUS") == ["verified-1"]            # 搜索大小写不敏感（模型/收据号）
    assert ids(q="rejected") == ["rejected-1"]


# ───────────────────────────────────────────────────────── 视图（汇总 / 空态 / 模型列）
def _snapshot(rows, *, filters=None):
    section = {"rows": rows, "note": "", "origin": "cloud",
               "cache": {"fetched_at": "12:03", "age_s": 0, "ttl_s": 60, "cached": False}}
    if filters is not None:
        section["filter"] = filters
    return ds.Snapshot({"receipts": section})


def test_receipts_view_has_five_filters_model_column_and_summary():
    rows = [
        _row("r1", state="accepted", check="match", model="claude-sonnet-4"),
        _row("r2", state="rejected", check="mismatch", model="claude-opus-5"),
        _row("r3", state="expired", check="no_local", model="claude-sonnet-4"),
    ]
    view = vw._receipts(_snapshot(rows, filters=_filters()))
    assert [f.key for f in view.filters] == ["receipts_time", "receipts_state",
                                             "receipts_check", "receipts_model", "receipts_q"]
    assert [f.kind for f in view.filters] == ["select", "select", "select", "select", "text"]
    assert view.table.columns == ("收据号", "时间", "模型", "Tokens", "状态", "本机校验")
    assert view.table.rows[0].cells[2] == "claude-sonnet-4"
    assert len(view.table.rows[0].narrow) == len(view.table.rows[0].cells)
    text = view.plain_text()
    assert "共 3 条 · 符合 3 条 · 本机校验：一致 1 · 不一致 1 · 未校验 1" in text
    assert "模型筛选" in text or "模型" in text
    assert "刷新（强制重拉）" in text and "校验选中收据" in text


def test_receipts_view_summary_counts_only_filtered_rows_and_shows_filter_empty_state():
    rows = [
        _row("r1", state="accepted", check="match", model="claude-sonnet-4"),
        _row("r2", state="rejected", check="mismatch", model="claude-opus-5"),
    ]
    view = vw._receipts(_snapshot(rows, filters=_filters(state="rejected")))
    text = view.plain_text()
    assert "共 2 条 · 符合 1 条 · 本机校验：一致 0 · 不一致 1 · 未校验 0" in text
    empty = vw._receipts(_snapshot(rows, filters=_filters(model="不存在的模型")))
    assert "没有符合筛选的收据 → 换个时间范围试试 / 清空筛选" in empty.plain_text()


def test_receipts_view_says_cache_age_honestly():
    rows = [_row("r1")]
    cached = {"rows": rows, "note": "", "origin": "cloud",
              "cache": {"fetched_at": "12:03", "age_s": 30, "ttl_s": 60, "cached": True}}
    text = vw._receipts(ds.Snapshot({"receipts": cached})).plain_text()
    assert "数据来自 12:03 缓存 · 60 秒后过期" in text
    fresh = _snapshot(rows, filters=_filters())
    assert "刚刚更新（12:03）· 缓存 60 秒" in vw._receipts(fresh).plain_text()


# ───────────────────────────────────────────────────────── controller 动作
def _controller(rows):
    return DesktopController(FakeDataSource({"receipts": {"rows": rows, "note": ""}}))


def test_controller_receipts_filter_updates_state_and_rejects_unknown_values():
    controller = _controller([_row("r1")])
    controller.set_draft("receipts_state", "rejected")
    controller.set_draft("receipts_q", "opus")
    result = controller.action("receipts.filter")
    assert result.ok is True and "本机过滤" in result.message
    assert controller.receipt_filters["state"] == "rejected"
    assert controller.receipt_filters["q"] == "opus"
    assert "receipts_state" not in controller.drafts      # 视图状态不进草稿
    controller.set_draft("receipts_time", "昨天")
    rejected = controller.action("receipts.filter")
    assert rejected.ok is False and "不认识的时间范围" in rejected.message
    assert controller.receipt_filters["time"] == "7d"      # 拒绝时不改状态


def test_controller_receipts_refresh_invalidates_cache():
    class Source(FakeDataSource):
        invalidated = 0

        def invalidate_receipts_cache(self):
            Source.invalidated += 1

    controller = DesktopController(Source({"receipts": {"rows": [], "note": ""}}))
    result = controller.action("receipts.refresh")
    assert result.ok is True and result.effect == "refresh"
    assert Source.invalidated == 1
    assert "强制重拉" in result.message


def test_snapshot_injects_receipt_filter_into_view():
    controller = _controller([_row("r1")])
    controller.receipt_filters = {**controller.receipt_filters, "state": "rejected"}
    controller.show("receipts")
    text = controller.current().plain_text()
    assert "共 1 条 · 符合 0 条" in text
    assert "没有符合筛选的收据" in text


# ─────────────────────────────────────── 设计 09：云端取不到 → 读上次缓存 + 黄条
class _FailingCloud(CountingCloud):
    """云端先成功一次，之后超时/离线（ProviderError）。"""

    fail = False

    def fetch(self, kind):
        if kind == "receipts" and self.fail:
            from djb_node.desktop.datasource import ProviderError
            self.calls += 1
            raise ProviderError("云端超时")
        return super().fetch(kind)


def test_stale_cache_serves_rows_and_marks_itself_stale_when_cloud_fails(monkeypatch):
    monkeypatch.setenv("DJB_FLAG_CLIENT_SNAPSHOT_CACHE", "true")
    now = [1_000_000.0]
    cloud = _FailingCloud([_row("r1")])
    source = LocalDataSource(home="/tmp/djb-rcpt-filter-test", cloud=cloud,
                             runner=lambda argv: {}, facts=lambda: {}, which=lambda name: None,
                             bench=lambda **kw: {}, store_factory=lambda path: FakeStore(),
                             clock=lambda: now[0])
    first = source._receipts()
    assert first["cache"]["cached"] is False and cloud.calls == 1
    now[0] += 120                                  # TTL 已过 → 本来要重新拉
    cloud.fail = True
    stale = source._receipts()
    assert cloud.calls == 2                        # 真的去拉过（失败了）
    assert stale["cache"]["stale"] is True
    assert stale["cache"]["fetched_at"]
    assert stale["cache"]["reason"] == "云端超时"
    assert [row["receipt_id"] for row in stale["rows"]] == ["r1"]
    assert "云端收据暂不可用" in stale["note"]


def test_receipts_view_shows_an_amber_stale_cache_banner():
    rows = [_row("r1")]
    cached = {"rows": rows, "note": "云端收据暂不可用：云端超时", "origin": "cloud",
              "cache": {"fetched_at": "12:03", "age_s": 120, "ttl_s": 60,
                        "cached": True, "stale": True, "reason": "云端超时"}}
    view = vw._receipts(ds.Snapshot({"receipts": cached}))
    banner = [text for text in view.unavailable if "缓存" in text]
    assert banner and "12:03" in banner[0] and "云端超时" in banner[0]
    text = view.plain_text()
    assert "显示 12:03 的缓存" in text
    assert "数据来自 12:03 缓存" not in text       # 不是「60 秒后过期」的正常缓存态
