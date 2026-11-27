# SPDX-License-Identifier: Apache-2.0
"""C7 · daemon 侧：启动校验 + 周期复探（注入时钟/间隔，不 sleep）+ 开关门控。"""
from __future__ import annotations

import pytest

from djb_node import facts
from djb_node.config import ClientConfig, feature_flag, flag_env_name
from djb_node.probe import periodic_interval_s
from tests.test_daemon import _add_upstream, _daemon


@pytest.fixture
def mock():
    from tests.mock_m02 import MockServer
    server = MockServer().start()
    yield server
    server.stop()


def _flag_config(mock, enabled: bool) -> ClientConfig:
    return ClientConfig(gateway_url=mock.base_url, mirror_port=1717,
                        extra={facts.PROBE_FLAG_PERIODIC: enabled})


def _chat_count(mock) -> int:
    return len([item for item in mock.requests
                if item.get("path") == "/v1/chat/completions"])


# ─────────────────────────────────────────────────────────── 开关三字段（C-01b）
def _clean_config(mock) -> ClientConfig:
    """干净 home 的配置：**不写** feature_flags，走登记表默认值（真机客户就是这个形态）。"""
    return ClientConfig(gateway_url=mock.base_url, mirror_port=1717)


def test_status_exposes_flag_with_three_fields(paths, store, credentials, mock, clock):
    """C-01b 路径 1/3：**默认开**（没有显式配置、没有环境变量）。"""
    _add_upstream(store, mock)
    daemon = _daemon(paths, store, credentials, mock, clock=clock,
                     config=_clean_config(mock))
    daemon.start()
    try:
        status = daemon.status()
        flag = status["flags"][facts.PROBE_FLAG_PERIODIC]
        assert flag["enabled"] is True                      # 0.2.5 起默认开
        assert flag["owner"] == "client-seat"
        assert flag["expire_at"] == "2027-06-30T00:00:00+08:00"
        assert flag["rollback_rule"]
        assert status["probe"]["periodic_enabled"] is True
        # P6 + C-01b：基础周期已降到 half-fresh ⇒ 间隔 == cap == 450，且**永不越过 cap**
        assert status["probe"]["interval_s"] == facts.PROBE_PERIODIC_CAP_S == 450
        assert status["probe"]["cap_s"] == facts.PROBE_PERIODIC_CAP_S
        assert status["probe"]["next_at"]
    finally:
        daemon.stop()


def test_default_on_reprobes_without_any_flag_setting(paths, store, credentials, mock,
                                                      clock):
    """C-01b 路径 1/3 的行为面：干净 home 下到点就自己复探（不再靠人手动 probe）。"""
    _add_upstream(store, mock)
    daemon = _daemon(paths, store, credentials, mock, clock=clock,
                     config=_clean_config(mock))
    daemon.start()
    try:
        baseline = _chat_count(mock)
        clock.advance(facts.PROBE_PERIODIC_CAP_S + 1)        # 越过一个周期
        daemon.tick(clock())
        assert _chat_count(mock) > baseline
        assert daemon._last_probe["reason"] == "periodic"
    finally:
        daemon.stop()


def test_explicit_config_disable_still_wins(paths, store, credentials, mock, clock):
    """C-01b 路径 2/3：配置层显式关（`djb flags --disable` 写的就是这个值）。"""
    _add_upstream(store, mock)
    daemon = _daemon(paths, store, credentials, mock, clock=clock,
                     config=_flag_config(mock, False))
    daemon.start()
    try:
        baseline = _chat_count(mock)
        clock.advance(facts.PROBE_PERIODIC_CAP_S * 4)
        daemon.tick(clock())
        assert _chat_count(mock) == baseline
        assert daemon.status()["probe"]["periodic_enabled"] is False
    finally:
        daemon.stop()


def test_env_disable_wins_over_default(paths, store, credentials, mock, clock,
                                       monkeypatch):
    """C-01b 路径 2/3（环境变量）：`DJB_FLAG_CLIENT_PROBE_PERIODIC_ENABLED=false`。

    回滚规则写的就是这条 —— 事故现场不必改配置文件、不必发版。
    """
    monkeypatch.setenv(flag_env_name(facts.PROBE_FLAG_PERIODIC), "false")
    _add_upstream(store, mock)
    daemon = _daemon(paths, store, credentials, mock, clock=clock,
                     config=_clean_config(mock))
    daemon.start()
    try:
        baseline = _chat_count(mock)
        clock.advance(facts.PROBE_PERIODIC_CAP_S * 4)
        daemon.tick(clock())
        assert _chat_count(mock) == baseline
        assert daemon.status()["probe"]["periodic_enabled"] is False
    finally:
        daemon.stop()


def test_illegal_flag_value_falls_back_to_safe_side(paths, store, credentials, mock, clock):
    """C-01b 路径 3/3：配置里写错值时不猜、不崩，落到**安全侧**（关）。

    口径沿用 C7 既有语义（`config.feature_flag`）：只有 bool 真值 / `_TRUE_TEXT` 里的文本
    算开，其余文本一律关。默认开之后这条尤其要紧 —— 不能因为配置里手滑写了 `maybe`
    就把周期复探打开，也不能因此让 daemon 抛异常。
    """
    for value, expected in (("maybe", False), ("off", False), ("  ", False),
                            (0, False), (1, True), (None, True)):
        config = ClientConfig()
        config.extra = {} if value is None else {facts.PROBE_FLAG_PERIODIC: value}
        assert feature_flag(config, facts.PROBE_FLAG_PERIODIC) is expected, value
    # daemon 侧只验一条（每 start 一次都要建 mock/端口，别把用例拖成几十秒）：
    # 非法值既不让 daemon 崩，也不会偷偷把周期复探打开。
    _add_upstream(store, mock)
    daemon = _daemon(paths, store, credentials, mock, clock=clock,
                     config=ClientConfig(gateway_url=mock.base_url, mirror_port=1717,
                                         extra={facts.PROBE_FLAG_PERIODIC: "maybe"}))
    daemon.start()
    try:
        assert daemon.status()["probe"]["periodic_enabled"] is False
    finally:
        daemon.stop()


def test_startup_probe_with_unreachable_upstream_still_boots(paths, store, credentials,
                                                             mock, clock):
    store.add_upstream(upstream_id="u-bad", access_type="A1",
                       base_url="http://127.0.0.1:1/v1",
                       models=[{"id": "m1", "enabled": True}], credential_ref=None)
    daemon = _daemon(paths, store, credentials, mock, clock=clock)
    daemon.start()
    try:
        assert daemon.machine.snapshot.state == "online"      # 探针失败不拖垮启动
        assert store.upstream("u-bad").state == "rejected"
        assert daemon.health()["upstream"]["announced"] == 0
        assert {item["model"]: item["max_qps"]
                for item in daemon.upstreams.announce_capacity(store.profile(),
                                                               now=clock())} == {
            "m1": 0.0}
    finally:
        daemon.stop()


# ─────────────────────────────────────────────────────────── 周期开关
def test_periodic_off_never_reprobes(paths, store, credentials, mock, clock):
    """关掉时行为与改前完全一致：只有启动校验那一次探针。"""
    _add_upstream(store, mock)
    daemon = _daemon(paths, store, credentials, mock, clock=clock,
                     config=_flag_config(mock, False))
    daemon.start()
    try:
        baseline = _chat_count(mock)                     # 启动校验的那一次
        assert baseline >= 1
        clock.advance(30 * 60)
        daemon.tick(clock())
        assert _chat_count(mock) == baseline             # 开关关闭：一次都不复探
        assert daemon._last_probe["reason"] == "startup"
    finally:
        daemon.stop()


def test_periodic_on_reprobes_when_due(paths, store, credentials, mock, clock):
    _add_upstream(store, mock)
    daemon = _daemon(paths, store, credentials, mock, clock=clock,
                     config=_flag_config(mock, True))
    daemon.start()
    try:
        baseline = _chat_count(mock)
        clock.advance(facts.PROBE_PERIODIC_DEFAULT_S + 1)
        daemon.tick(clock())
        assert _chat_count(mock) > baseline
        assert daemon._last_probe["reason"] == "periodic"
        assert daemon._probe_failures == 0
        assert daemon.status()["probe"]["next_at"] is not None
    finally:
        daemon.stop()


def test_periodic_failure_backoff_never_crosses_half_fresh(paths, store, credentials,
                                                            mock, clock):
    """失败仍然计数（退避语义在），但**间隔不得越过新鲜度的一半**（P6 / E2E-12）。

    修前这里断言 1200 / 2400 s：那正是「每周期掉 5 分钟容量 → 永久 0 容量」的根因。
    """
    _add_upstream(store, mock)
    daemon = _daemon(paths, store, credentials, mock, clock=clock,
                     config=_flag_config(mock, True))
    cap = facts.PROBE_FRESH_S // 2
    daemon.start()
    try:
        mock.chat_status = 500                          # L1 可达、推理失败
        clock.advance(facts.PROBE_PERIODIC_DEFAULT_S + 1)
        daemon.tick(clock())
        assert daemon._probe_failures == 1
        assert daemon._probe_interval_s <= cap
        # 下一轮：失败继续计数，但间隔仍被钳住（不再翻倍到 1200/2400 s）
        clock.advance(daemon._probe_interval_s + 1)
        daemon.tick(clock())
        assert daemon._probe_failures == 2
        assert daemon._probe_interval_s <= cap
        # 上游恢复后失败计数归零，间隔仍在 half-fresh 之内
        mock.chat_status = 200
        clock.advance(daemon._probe_interval_s + 1)
        daemon.tick(clock())
        assert daemon._probe_failures == 0
        assert daemon._probe_interval_s <= cap
    finally:
        daemon.stop()


def test_periodic_interval_scales_with_model_count(paths, store, credentials, mock,
                                                   clock):
    models = ["mock-model"] + ["m%d" % index for index in range(9)]   # 共 10 个
    store.add_upstream(upstream_id="u1", access_type="A2",
                       base_url=mock.upstream_base_url,
                       models=[{"id": name, "enabled": True} for name in models],
                       credential_ref="upstream:u1")
    daemon = _daemon(paths, store, credentials, mock, clock=clock,
                     config=_flag_config(mock, True))
    daemon.start()
    try:
        clock.advance(facts.PROBE_PERIODIC_DEFAULT_S * 2 + 1)
        daemon.tick(clock())
        expected = periodic_interval_s(10, daemon._probe_failures)
        assert daemon._probe_interval_s == expected
        # P6：模型数缩放与退避一起被钳在 half-fresh 之内（修前这里是 ≥ 2×默认 600）
        assert expected <= facts.PROBE_FRESH_S // 2
    finally:
        daemon.stop()


def test_failed_reprobe_zeroes_announced_capacity(paths, store, credentials, mock, clock):
    _add_upstream(store, mock)
    daemon = _daemon(paths, store, credentials, mock, clock=clock,
                     config=_flag_config(mock, True))
    daemon.start()
    try:
        assert mock.heartbeats[-1]["capacity"][0]["max_qps"] > 0
        mock.chat_status = 500
        clock.advance(facts.PROBE_PERIODIC_DEFAULT_S + 1)
        daemon.tick(clock())
        assert store.upstream("u1").state == "rejected"
        assert mock.heartbeats[-1]["capacity"][0]["max_qps"] == 0.0
    finally:
        daemon.stop()


def test_flag_off_keeps_manual_probe_path(paths, store, credentials, mock, clock):
    """回滚规则：开关关闭 → 只保留手动 probe，公告按已存 last_probe_at 判新鲜。"""
    _add_upstream(store, mock)
    daemon = _daemon(paths, store, credentials, mock, clock=clock,
                     config=_flag_config(mock, False))
    daemon.start()
    try:
        assert daemon.status()["probe"]["periodic_enabled"] is False
        clock.advance(16 * 60)                           # 超过 15 min 新鲜窗口
        daemon.tick(clock())                             # 心跳刷新容量：已过期
        assert mock.heartbeats[-1]["capacity"][0]["max_qps"] == 0.0
        result = daemon.probe_now(reason="manual")       # 手动 probe 仍可用
        assert result["verified"] == 1
        clock.advance(31)                                # 等下一次心跳
        daemon.tick(clock())
        assert mock.heartbeats[-1]["capacity"][0]["max_qps"] > 0
    finally:
        daemon.stop()


# ─────────────────────────────────────────────────────────── 隐私 / 可见性
def test_probe_never_logs_prompt_or_upstream_content(paths, store, credentials, mock,
                                                     clock):
    _add_upstream(store, mock)
    daemon = _daemon(paths, store, credentials, mock, clock=clock)
    daemon.start()
    try:
        clock.advance(30)
        daemon.tick(clock())
        with open(paths.log_file, "r", encoding="utf-8") as handle:
            log = handle.read()
        assert facts.PROBE_PROMPT not in log            # 不落合成 prompt
        assert "你好" not in log                        # 不落上游响应正文
        assert "Bearer" not in log                      # 不落凭据
    finally:
        daemon.stop()


def test_health_and_status_report_probe_visibility(paths, store, credentials, mock,
                                                   clock):
    _add_upstream(store, mock)
    daemon = _daemon(paths, store, credentials, mock, clock=clock)
    daemon.start()
    try:
        health = daemon.health()
        assert health["upstream"]["verified_models"] == 1
        assert health["upstream"]["announced"] == 1
        assert health["upstream"]["stale_models"] == 0
        clock.advance(facts.PROBE_FRESH_S + 1)
        health = daemon.health()
        assert health["upstream"]["stale_models"] == 1
        assert health["upstream"]["announced"] == 0
        details = daemon.status()["probe"]["models"]
        assert details[0]["model"] == "mock-model"
        assert details[0]["inference_ok"] is True
    finally:
        daemon.stop()


# ──────────────────────────────────────────── D-PROBE-03：周期探针必须上报
def test_startup_probe_reports_to_cloud(paths, store, credentials, mock, clock):
    """daemon 的探针结论必须上行 `POST /node/upstream/probe`。

    D-PROBE-03 现场：`report_probe` 全仓只有 `cli.py` 一个调用点，daemon 零处。
    于是本地 `last_probe_at` 新鲜（节点算得出正 QPS），云端 `verified_at` 却不动，
    `_gate_unverified(now-900s)` 15 分钟后把容量打回 0，**且只有人工 CLI 能刷新**。
    这条用例锁的是"自动恢复路径存在"这件事，不是"某个函数被调用了"。
    """
    _add_upstream(store, mock)
    daemon = _daemon(paths, store, credentials, mock, clock=clock)
    daemon.start()
    try:
        reports = [item for item in mock.requests
                   if item.get("path") == "/api/v1/node/upstream/probe"]
        assert reports, "启动探针没有上报到云端（D-PROBE-03 回归）"
        body = reports[-1].get("body") or {}
        # 必须带服务端 id 字段（本地 id 与服务端 id 不同，缺了会 404 NodeNotFound）
        assert body.get("upstream_id")
        # 结论字段要和本地探针同形
        assert "reachable" in body or "model_checks" in body
    finally:
        daemon.stop()


def test_periodic_probe_reports_each_round(paths, store, credentials, mock, clock):
    """周期复探打开后，**每一轮**都要上报，而不是只报启动那一次。"""
    _add_upstream(store, mock)
    config = _flag_config(mock, True)
    daemon = _daemon(paths, store, credentials, mock, clock=clock, config=config)
    daemon.start()
    try:
        before = len([item for item in mock.requests
                      if item.get("path") == "/api/v1/node/upstream/probe"])
        daemon.probe_now(reason="periodic")
        after = len([item for item in mock.requests
                     if item.get("path") == "/api/v1/node/upstream/probe"])
        assert after == before + 1, "周期探针没有上报（云端 verified_at 会过期）"
    finally:
        daemon.stop()


# ───────────────────────────── RC14 §3-B.1：逐模型判定（取代 D-PROBE-03 的 all()）
def test_partially_working_upstream_counts_as_verified(paths, store, credentials, mock,
                                                       clock):
    """一个模型通、一个模型不通 ⇒ 仍计 verified（**这是 owner 2026-11-14 的裁决**）。

    历史：D-PROBE-03（2026-11-04）曾把这里对齐成「任一失败即 failed」，理由是节点与
    云端日志口径要一致。W6 现场（6/7 模型可用、整条上游 rejected、容量归零）证明那条
    对齐会**放大故障**：一个模型下架就能拖死整条上游。RC14 起判定改为
    「至少一个 enabled 模型通过即 ok」，逐模型结论进 ``per_upstream[].per_model``，
    云端侧同步改成按 enabled 集合判定（契约 1.14.0 的 ``verdict_scope=enabled_only``）。
    """
    mock.models = ["probe-model"]                 # 上游只列 probe-model（另一个是下架模型）
    store.add_upstream(upstream_id="u1", access_type="A2",
                       base_url=mock.upstream_base_url,
                       models=[{"id": "probe-model", "enabled": True, "min_price": "0.5"},
                               {"id": "not-served-model", "enabled": True,
                                "min_price": "0.5"}],
                       credential_ref="upstream:u1")
    daemon = _daemon(paths, store, credentials, mock, clock=clock)
    daemon.start()
    try:
        result = daemon.probe_now(reason="manual")
        assert result["models"] == 2
        assert result["verified"] == 1
        assert result["failed"] == 0
        # 逐模型结论必须留在 last_pass 里（桌面「为什么没通过」的唯一来源之一）
        detail = result["per_upstream"][0]
        assert detail["ok"] is True and detail["passed"] == 1 and detail["total"] == 2
        per_model = {item["model"]: item for item in detail["per_model"]}
        assert per_model["probe-model"]["ok"] is True
        assert per_model["not-served-model"]["ok"] is False
        assert per_model["not-served-model"]["error_class"] == "model_not_listed"
    finally:
        daemon.stop()


def test_no_working_model_still_counts_failed(paths, store, credentials, mock, clock):
    """一个都不通 ⇒ failed（新口径的边界：至少一个通过才算 ok，不许无条件放行）。"""
    store.add_upstream(upstream_id="u1", access_type="A2",
                       base_url=mock.upstream_base_url,
                       models=[{"id": "not-served-a", "enabled": True, "min_price": "0.5"},
                               {"id": "not-served-b", "enabled": True,
                                "min_price": "0.5"}],
                       credential_ref="upstream:u1")
    daemon = _daemon(paths, store, credentials, mock, clock=clock)
    daemon.start()
    try:
        result = daemon.probe_now(reason="manual")
        assert result["verified"] == 0 and result["failed"] == 1
        assert result["per_upstream"][0]["passed"] == 0
    finally:
        daemon.stop()


def test_all_models_ok_still_counts_verified(paths, store, credentials, mock, clock):
    """全通仍计 verified（防止把 all() 写反成"永远 failed"）。"""
    _add_upstream(store, mock)
    daemon = _daemon(paths, store, credentials, mock, clock=clock)
    daemon.start()
    try:
        result = daemon.probe_now(reason="manual")
        assert result["verified"] == 1 and result["failed"] == 0
    finally:
        daemon.stop()


# ───────────────────── 事故 02-INCIDENT-PROBE-BURN：429 必须退避，禁止无声重试
def test_429_sets_backoff_and_stops_paid_probing(paths, store, credentials, mock, clock):
    """云端 429（带 Retry-After）后：本轮留痕 + 下一轮**一次上游都不打**。

    这条用例守的是事故的第二个根因：闸门掐在回执上，节点被拒后仍按 2.2 次/分钟
    继续打上游两天。花费在本地发生，只有本地停手才真的省钱。
    """
    _add_upstream(store, mock)
    mock.probe_status = 429
    mock.extra_headers["Retry-After"] = "600"
    daemon = _daemon(paths, store, credentials, mock, clock=clock)
    daemon.start()
    try:
        daemon.probe_now(reason="periodic")
        assert daemon._probe_backoff_until is not None, "429 没有设置退避"
        assert daemon._probe_backoff_reason == "probe_budget_exceeded"
        spent_before = _chat_count(mock)
        daemon.probe_now(reason="periodic")
        assert _chat_count(mock) == spent_before, "退避期内仍在打上游（钱还在烧）"
        # 手动 probe 是人在排障：允许穿透退避，但要留痕
        daemon.probe_now(reason="manual")
        assert _chat_count(mock) > spent_before, "手动 probe 被误拦"
    finally:
        daemon.stop()


def test_backoff_defaults_when_no_retry_after(paths, store, credentials, mock, clock):
    """云端只给 429、不给 Retry-After 时，用 facts 的默认退避（不许当成 0）。"""
    _add_upstream(store, mock)
    mock.probe_status = 429
    daemon = _daemon(paths, store, credentials, mock, clock=clock)
    daemon.start()
    try:
        daemon.probe_now(reason="periodic")
        until = daemon._probe_backoff_until
        assert until is not None
        delta = (until - daemon._now()).total_seconds()
        assert facts.PROBE_BACKOFF_DEFAULT_S - 5 <= delta <= facts.PROBE_BACKOFF_DEFAULT_S + 5
    finally:
        daemon.stop()


def test_report_carries_permit_from_cloud(paths, store, credentials, mock, clock):
    """P4（R29）：探测前先领票，上报时把 `permit` 带上。"""
    _add_upstream(store, mock)
    daemon = _daemon(paths, store, credentials, mock, clock=clock)
    daemon.start()
    try:
        daemon.probe_now(reason="periodic")
        # 启动本身可能已跑过一轮（所以用 >=1 而不是 ==1）
        assert len(mock.permits_issued) >= 1, "没有申请许可就上报了（等于先花钱后问）"
        assert mock.reports_seen, "没有上报"
        issued = {p["permit"] for p in mock.permits_issued}
        assert mock.reports_seen[-1].get("permit") in issued, "上报没带许可"
    finally:
        daemon.stop()


def test_old_cloud_without_permit_endpoint_degrades(paths, store, credentials, mock, clock):
    """老云端（无 permit 端点）→ 404 → 客户端照旧上报，不阻塞体检。"""
    _add_upstream(store, mock)
    mock.permit_enabled = False
    daemon = _daemon(paths, store, credentials, mock, clock=clock)
    daemon.start()
    try:
        daemon.probe_now(reason="periodic")
        assert mock.permits_issued == []
        assert mock.reports_seen, "老云端上不该因为领票失败就不上报"
        assert "permit" not in mock.reports_seen[-1]
    finally:
        daemon.stop()


def test_permit_429_sets_backoff_before_spending(paths, store, credentials, mock, clock):
    """领票被 429 → **不打上游、不上报**，直接退避（钱没花出去）。"""
    _add_upstream(store, mock)
    mock.permit_status = 429
    mock.extra_headers["Retry-After"] = "900"
    daemon = _daemon(paths, store, credentials, mock, clock=clock)
    daemon.start()
    try:
        before = _chat_count(mock)
        daemon.probe_now(reason="periodic")
        assert _chat_count(mock) == before, "领票被拒后仍打了上游（钱白花）"
        assert daemon._probe_backoff_until is not None
        assert daemon._probe_backoff_reason == "probe_budget_exceeded"
        assert mock.reports_seen == []
    finally:
        daemon.stop()
