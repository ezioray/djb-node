# SPDX-License-Identifier: Apache-2.0
"""CHG-20261219-02 §17.4 / 图 08（0.7.8 / #8）：探针「立即探测」loading 进度 + http_503 人话。

现场（session-5ce63d98）：点「立即探测」只有一条状态文字、页面不动；失败原因直接显示
原文 ``http_503``（``PROBE_REASON_TEXT`` 只登记了 ``http_5xx``，命中不到）。

修法：
* ``probe_reason_text()`` 归一 ``http_NNN``：503 → 「上游 503（对方服务暂时不可用，稍后重试）」，
  其余 5xx / 4xx 给状态码 + 方向，未登记原文 +「（未登记的原因）」，人话在前原值留 ``[...]``；
* ``run_probe()`` 逐上游写 ``controller.probe_progress = {state, done, total, current}``；
* ``_models`` 在探测中画按钮「⟳ 探测中… N/M」（禁用 + 理由）、进度条卡、当前行「探测中…」。
"""
from __future__ import annotations

from types import SimpleNamespace

from djb_node.desktop import views as vw
from djb_node.desktop.app import DesktopApp, demo_snapshot
from djb_node.desktop.controller import DesktopController
from djb_node.desktop.datasource import FakeDataSource, Snapshot


def _row(**overrides) -> dict:
    base = {"upstream_id": "u1", "base_url": "https://relay.example/v1", "model": "m-1",
            "enabled": True, "inference_ok": True, "stream_ok": True, "usage_ok": True,
            "probe_version": 3, "last_probe_at": "2026-12-19T10:00:00+0800",
            "probe_error_class": None, "probe_age_s": 30, "fresh": True,
            "announceable": True}
    base.update(overrides)
    return base


def _snapshot(rows, progress=None) -> Snapshot:
    sections = dict(demo_snapshot().sections)
    models = {"catalog": [], "local": [], "online": True, "note": "",
              "probe": {"rows": rows, "fresh_window_s": 900, "quote_window_s": 600}}
    if progress is not None:
        models["probe_progress"] = progress
    sections["models"] = models
    return Snapshot(sections=sections)


class _Cli:
    def __init__(self, listing, probes):
        self.listing = listing
        self.probes = probes
        self.calls: list[list[str]] = []

    def __call__(self, argv):
        self.calls.append(list(argv))
        if list(argv) == ["upstream", "list"]:
            return self.listing
        if list(argv)[:2] == ["upstream", "probe"]:
            identifier = list(argv)[-1]
            return self.probes.get(identifier, {"model_checks": []})
        return {}


# ── 1. 原因映射：http_503 说人话，不再裸英文码
def test_http_503_maps_to_the_plain_chinese_sentence():
    text = vw.probe_reason_text("http_503")
    assert text.startswith("上游 503（对方服务暂时不可用，稍后重试）")
    assert "http_503" in text                      # 原值留着（排障能搜英文码）
    assert vw.probe_reason_text("http_502").startswith("上游 502（")
    assert vw.probe_reason_text("http_504").startswith("上游 504（")
    assert vw.probe_reason_text("http_429").startswith("上游 429（请求被拒")
    assert vw.probe_reason_text("timeout").startswith("超时")
    assert vw.probe_reason_text("something_new") == "something_new（未登记的原因）"
    assert vw.probe_reason_text("") == "" and vw.probe_reason_text(None) == ""


def test_http_503_row_shows_human_reason_in_the_table():
    row = _row(probe_error_class="http_503", inference_ok=False, stream_ok=None,
               usage_ok=None, announceable=False)
    view = vw.build_view("models", _snapshot([row]))
    reason = view.table.rows[0].cells[7]
    assert "上游 503" in reason and "对方服务暂时不可用" in reason
    assert not reason.startswith("http_"), "原因列不能只剩裸英文码"


# ── 2. 进度：run_probe 逐上游写 probe_progress
def test_run_probe_reports_progress_per_upstream():
    cli = _Cli(listing={"upstreams": [{"id": "u1"}, {"id": "u2"}]},
               probes={"u1": {"model_checks": [{"ok": True}]},
                       "u2": {"model_checks": [{"ok": True}]}})
    controller = DesktopController(FakeDataSource({"status": {}}), cli=cli)
    seen: list[dict] = []

    original = cli.__call__

    def tracing(argv):
        if list(argv)[:2] == ["upstream", "probe"]:
            seen.append(dict(controller.probe_progress or {}))
        return original(argv)

    controller.cli = tracing
    result = controller.run_probe()
    assert result.ok and result.payload["state"] == "done"
    assert seen == [{"state": "probing", "done": 0, "total": 2, "current": "u1"},
                    {"state": "probing", "done": 1, "total": 2, "current": "u2"}]
    assert controller.probe_progress["state"] == "done"
    assert controller.probe_progress["done"] == 2 and controller.probe_progress["total"] == 2
    assert controller.probe_progress["current"] == ""


def test_run_probe_without_upstreams_clears_progress():
    controller = DesktopController(FakeDataSource({"status": {}}),
                                   cli=_Cli(listing={"upstreams": []}, probes={}))
    controller.probe_progress = {"state": "probing", "done": 0, "total": 0, "current": ""}
    result = controller.run_probe()
    assert result.ok is False
    assert controller.probe_progress is None


def test_probe_action_marks_progress_immediately_on_async_channel():
    controller = DesktopController(FakeDataSource({"status": {}}),
                                   cli=_Cli(listing={"upstreams": []}, probes={}))
    controller.probe_via = lambda: True
    result = controller.action("probe.run")
    assert result.payload == {"state": "probing"}
    assert controller.probe_progress == {"state": "probing", "done": 0, "total": 0,
                                         "current": ""}


# ── 2b. 进度不能永久卡在 probing（rev-node 复核 P1）
def test_upstream_list_failure_never_leaves_progress_in_probing():
    """``upstream list`` 失败：早退但进度不是 probing（否则按钮永远「⟳ 探测中…」）。"""
    from djb_node.desktop.datasource import ProviderError

    def failing(_argv):
        raise ProviderError("cli 不可用")

    controller = DesktopController(FakeDataSource({"status": {}}), cli=failing)
    controller.probe_progress = {"state": "probing", "done": 0, "total": 0, "current": ""}
    result = controller.run_probe()
    assert result.ok is False and "探测未开始" in result.message
    assert (controller.probe_progress or {}).get("state") != "probing"


def test_cli_missing_never_leaves_progress_in_probing():
    controller = DesktopController(FakeDataSource({"status": {}}), cli=None)
    controller.probe_progress = {"state": "probing", "done": 0, "total": 0, "current": ""}
    result = controller.run_probe()
    assert result.ok is False
    assert (controller.probe_progress or {}).get("state") != "probing"


def test_worker_finishing_inside_the_hook_is_not_overwritten_by_the_main_thread():
    """hook() 内 worker 同步跑完（没有上游 → 提前 return）：主线程不得再写回 probing。"""
    controller = DesktopController(FakeDataSource({"status": {}}),
                                   cli=_Cli(listing={"upstreams": []}, probes={}))

    def hook():
        controller.run_probe()          # worker 在 hook() 返回前就跑完了
        return True

    controller.probe_via = hook
    result = controller.action("probe.run")
    assert result.payload == {"state": "probing"}
    assert controller.probe_progress is None        # 不能被主线程盖回「探测中」


def test_worker_finishing_inside_the_hook_keeps_the_done_progress():
    controller = DesktopController(FakeDataSource({"status": {}}),
                                   cli=_Cli(listing={"upstreams": [{"id": "u1"}]},
                                            probes={"u1": {"model_checks": [{"ok": True}]}}))

    def hook():
        controller.run_probe()
        return True

    controller.probe_via = hook
    controller.action("probe.run")
    assert controller.probe_progress["state"] == "done"
    assert controller.probe_progress["verified"] == 1


def test_apply_probe_clears_a_leftover_probing_progress():
    """app 侧兜底：worker 已回报结果，但进度还残留 probing → ``_apply_probe`` 清掉。"""
    app = object.__new__(DesktopApp)
    calls: list[str] = []
    app._controller = SimpleNamespace(probe_progress={"state": "probing", "done": 0,
                                                       "total": 0, "current": ""})
    app._toast = lambda *a, **k: calls.append("toast")    # noqa: SLF001
    app._request_refresh_async = lambda *a, **k: calls.append("refresh")  # noqa: SLF001
    DesktopApp._apply_probe(app, SimpleNamespace(message="探测完成", ok=True), None)
    assert app._controller.probe_progress is None
    assert calls == ["toast", "refresh"]


# ── 3. 进行中的页面：按钮 / 进度条 / 当前行
def test_probing_view_disables_button_and_shows_progress_card():
    rows = [_row(upstream_id="u1", model="m-1"), _row(upstream_id="u2", model="m-2")]
    progress = {"state": "probing", "done": 1, "total": 2, "current": "u2"}
    view = vw.build_view("models", _snapshot(rows, progress))
    action = next(item for item in view.actions if item.key == "probe.run")
    assert action.label == "⟳ 探测中… 1/2"
    assert action.enabled is False
    assert action.reason == "上一次探测还没结束，已忽略"
    card = next(item for item in view.cards if item.title == "探测进度")
    assert card.value == "1 / 2"
    assert "正在探测第 2 个（u2）" in card.meta
    assert card.progress is not None and card.progress[1] == 0.5
    by_model = {row.cells[0]: row for row in view.table.rows}
    assert by_model["m-2"].cells[2] == "探测中…"
    assert by_model["m-1"].cells[2] != "探测中…"


def test_idle_view_has_the_plain_probe_button_and_no_progress_card():
    view = vw.build_view("models", _snapshot([_row()]))
    action = next(item for item in view.actions if item.key == "probe.run")
    assert action.label == "立即探测（全部上游）" and action.enabled is True
    assert not any(card.title == "探测进度" for card in view.cards)


def test_done_progress_does_not_leave_the_button_stuck():
    progress = {"state": "done", "done": 2, "total": 2, "current": "",
                "verified": 2, "failed": 0}
    view = vw.build_view("models", _snapshot([_row()], progress))
    action = next(item for item in view.actions if item.key == "probe.run")
    assert action.label == "立即探测（全部上游）" and action.enabled is True
    assert not any(card.title == "探测进度" for card in view.cards)


# ── 4. app 侧 200 ms 轮询：只在「探测中」重画，结束就停
def test_probe_tick_rerenders_while_probing_and_stops_when_done():
    app = object.__new__(DesktopApp)
    calls: list[int] = []
    app._controller = SimpleNamespace(probe_progress={"state": "probing", "done": 1,
                                                       "total": 3, "current": "u2"},
                                      current=lambda: "view")
    app._probe_tick_job = None
    app._root = SimpleNamespace()                       # 没有 after → 不再排下一拍
    app._render = lambda *a, **k: calls.append(1)       # noqa: SLF001
    app._update_status = lambda: calls.append(2)        # noqa: SLF001
    DesktopApp._probe_tick(app)
    assert calls == [1, 2]
    assert app._probe_tick_job is None

    calls.clear()
    app._controller = SimpleNamespace(probe_progress={"state": "done", "done": 3, "total": 3})
    DesktopApp._probe_tick(app)
    assert calls == []                                  # 完成后不再空转重画


def test_probe_started_renders_immediately_without_event_loop():
    app = object.__new__(DesktopApp)
    calls: list[str] = []
    app._controller = SimpleNamespace(current=lambda: "view")
    app._root = SimpleNamespace()
    app._probe_tick_job = None
    app._toast = lambda *a, **k: calls.append("toast")   # noqa: SLF001
    app._render = lambda *a, **k: calls.append("render")  # noqa: SLF001
    DesktopApp._probe_started(app)
    assert calls == ["toast", "render"]                 # 200ms 内先画「探测中」按钮
