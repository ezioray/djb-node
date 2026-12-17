# SPDX-License-Identifier: Apache-2.0
"""2026-12-17 真人测试三项客户端修复的回归钉子：

1. profile 读取失败时账户页仍显示本机节点身份，不跳到「双因素验证」卡；
2. 2FA 可选，不显示「去控制台开启 2FA」，已开启时入口也不抢 primary；
3. 设备流程带 ``verification_uri_complete``（旧云端用 verify_url + user_code 兜底）。
"""
from __future__ import annotations

from djb_node import device_flow as df
from djb_node import errors, relay
from djb_node.desktop import views


def _snapshot(account: dict, *, binding: dict | None = None) -> views.Snapshot:
    return views.Snapshot({
        "account": account,
        "access": {"binding": binding or {}},
    })


def test_profile_failure_keeps_local_node_identity():
    node_id = "n_00006b01d4b57b388438cb2807b37923"
    view = views.build_view("account", _snapshot({
        "profile": None,
        "security": {"node_id": node_id},
        "note": "账户资料暂不可用：登录已过期（401）",
    }))
    fields = {field.key: field for field in view.fields}
    assert fields["node_label"].value != "—"
    assert fields["node_id"].value == node_id
    assert "profile_note" in fields and "401" in fields["profile_note"].value
    assert "twofa" not in fields
    assert [card.title for card in view.cards][:2] == ["共享状态", "节点绑定"] or \
        "节点绑定" in [card.title for card in view.cards]
    assert not any(action.key == "account.open_2fa_page" for action in view.actions)


def test_credential_invalid_profile_failure_explains_rebind():
    node_id = "n_00006b01d4b57b388438cb2807b37923"
    view = views.build_view("account", views.Snapshot({
        "account": {"profile": None, "security": {"node_id": node_id},
                    "note": "账户资料暂不可用：认证失败（401）"},
        # 真实 djb status --json 形状：只有 reason（代码值）+ reason_label，没有 reason_code。
        "status": {"state": "paused", "reason": "credential_invalid",
                   "reason_label": "凭据失效"},
        "access": {"binding": {}},
    }))
    fields = {field.key: field for field in view.fields}
    note = fields["profile_note"].value
    assert "credential_invalid" in note and "重新绑定" in note


def test_credential_invalid_real_payload_recovers_once_before_bind():
    from djb_node.desktop.controller import DesktopController
    from djb_node.desktop.datasource import FakeDataSource

    calls: list[list[str]] = []
    source = FakeDataSource({
        "account": {"profile": {}, "security": {}, "note": ""},
        "access": {"binding": {"state": "unbound"}},
        "status": {"state": "paused", "reason": "credential_invalid",
                   "reason_label": "凭据失效"},
    }, source="test")
    controller = DesktopController(
        source, cli=lambda argv: calls.append(list(argv)) or {"ok": True},
        ask_code=lambda: (_ for _ in ()).throw(
            AssertionError("密钥失效时不该先要绑定码")))
    assert controller._binding_key_invalid() is True
    result = controller.action("account.bind")
    assert result.ok is True and "节点密钥已恢复" in result.message
    assert calls == [["auth", "--recover"]]


def test_2fa_off_is_optional_and_never_pushed():
    view = views.build_view("account", _snapshot({
        "profile": {"node_id": "n_abcdef0123456789", "twofa_enabled": False},
        "security": {"node_id": "n_abcdef0123456789"},
    }))
    assert not any(action.key == "account.open_2fa_page" for action in view.actions)
    fields = {field.key: field for field in view.fields}
    assert "可选" in fields["twofa"].label


def test_2fa_enabled_only_gets_non_primary_manage_link():
    view = views.build_view("account", _snapshot({
        "profile": {"node_id": "n_abcdef0123456789", "twofa_enabled": True},
        "security": {"node_id": "n_abcdef0123456789"},
    }, binding={"state": "bound"}))
    entry = next(action for action in view.actions
                 if action.key == "account.open_2fa_page")
    assert entry.label == "去控制台管理 2FA"
    assert entry.primary is False


def test_parse_start_prefers_verification_uri_complete():
    flow = df.parse_start({
        "user_code": "7QK2M4XA", "device_code": "dc",
        "verify_url": "/activate",
        "verification_uri_complete": "/activate?user_code=7QK2M4XA",
    }, base_url="https://tkbank.ai")
    assert flow.verify_url == "https://tkbank.ai/activate"
    assert flow.confirm_url == "https://tkbank.ai/activate?user_code=7QK2M4XA"
    assert flow.as_dict()["confirm_url"] == flow.confirm_url


def test_parse_start_builds_complete_url_for_old_cloud():
    flow = df.parse_start({
        "user_code": "7QK2M4XA", "device_code": "dc",
        "verify_url": "https://tkbank.ai/activate",
    })
    assert flow.verify_url == "https://tkbank.ai/activate"
    assert flow.confirm_url == "https://tkbank.ai/activate?user_code=7QK2M4XA"


def test_discover_keeps_network_failure_detail_for_diagnostics():
    class _Boom:
        def request(self, *_args, **_kwargs):
            raise errors.NetworkError(
                "无法连接", reason="unreachable",
                details={"host": "bad.example", "exc_type": "gaierror",
                         "exc_msg": "Name or service not known"})

    result = relay.discover_models(
        relay.RelayProfile(upstream_id="discover", base_url="https://bad.example/v1"),
        "sk-test", http=_Boom())
    assert result.error_class == "unreachable"
    assert result.detail["host"] == "bad.example"
    assert result.detail["exc_type"] == "gaierror"


# ── D2（CHG-20261217-05）：读取模型成功必须覆盖旧 fail，确认页要判为已连通
class _DiscoverSource:
    def __init__(self, sections: dict, result: dict | None = None):
        self._sections = dict(sections)
        self._result = result
        self.calls = 0

    def snapshot(self, *, sections=None):
        return views.Snapshot(dict(self._sections), source="test")

    def discover_upstream_models(self, base_url, protocol, secret):
        self.calls += 1
        if self._result is None:
            return {"base_url": base_url, "protocol": protocol, "error_class": "unreachable",
                    "http_status": None, "latency_ms": 3, "models": [], "rejected": [],
                    "mapped": 0, "total": 0,
                    "note": "连不上这个链接（目标域名 api.example.com；gaierror）"}
        return dict(self._result, base_url=base_url, protocol=protocol)


def _discover_sections(*, confirm_open: bool = False) -> dict:
    from djb_node.desktop.app import demo_snapshot

    sections = dict(demo_snapshot().sections)
    plan = dict(sections.get("token_plan") or {})
    plan.update({"ui_v2": True, "step": 5, "step_explicit": True,
                 "confirm_open": confirm_open, "base_url": "https://api.example.com/v1",
                 "secret_seen": "已保存"})
    sections["token_plan"] = plan
    access = dict(sections.get("access") or {})
    access["binding"] = {"state": "bound"}
    access["daemon"] = {}
    sections["access"] = access
    sections["account"] = {"profile": {"node_id": "n_demo", "role": "buyer"},
                           "security": {"node_id": "n_demo"}}
    return sections


def _run_discover(result: dict | None):
    from djb_node.desktop.controller import DesktopController

    source = _DiscoverSource(_discover_sections(confirm_open=True), result)
    controller = DesktopController(source)
    controller.connectivity = {"state": "fail", "target": "api.example.com",
                               "text": "读取失败：连不上这个链接",
                               "next": "核对请求地址后重试", "at": "2026-12-17T15:00:00+08:00"}
    controller.set_draft("base_url", "https://api.example.com/v1")
    controller.set_draft("protocol", "openai-chat")
    action = controller.action("token_plan.discover")
    return controller, action


_ONE_MODEL = {"error_class": None, "http_status": 200, "latency_ms": 20, "mapped": 1,
              "models": [{"model": "gpt-4o-mini", "canonical": "gpt-4o-mini",
                          "state": "mapped"}], "rejected": [], "total": 1, "note": ""}


def test_discover_success_after_failure_sets_connectivity_ok():
    controller, action = _run_discover(_ONE_MODEL)
    assert action.ok is True
    conn = controller.connectivity_state()
    assert conn["state"] == "ok"
    assert conn["target"] == "api.example.com"
    assert conn["at"]
    assert "联通正常" in conn["text"] and "1 个模型" in conn["text"]
    assert "latency_ms" in conn


def test_discover_success_from_idle_sets_connectivity_ok():
    from djb_node.desktop.controller import DesktopController

    source = _DiscoverSource(_discover_sections(confirm_open=False), _ONE_MODEL)
    controller = DesktopController(source)
    controller.set_draft("base_url", "https://api.example.com/v1")
    controller.set_draft("protocol", "openai-chat")
    assert controller.connectivity_state()["state"] == "idle"
    action = controller.action("token_plan.discover")
    assert action.ok is True
    assert controller.connectivity_state()["state"] == "ok"


def test_discover_success_updates_confirm_page_connection_check():
    controller, action = _run_discover(_ONE_MODEL)
    assert action.ok is True
    sections = _discover_sections(confirm_open=True)
    sections["token_plan"]["connectivity"] = controller.connectivity_state()
    view = views._token_plan(views.Snapshot(sections))
    assert view.title == "确认开始共享"
    checks = [note for note in view.notes if note.startswith("共享前检查：连接正常")]
    assert checks and "✅" in checks[0] and "还没测通" not in checks[0]


def test_discover_zero_models_clears_stale_failure():
    zero = {"error_class": None, "http_status": 200, "latency_ms": 20,
            "mapped": 0, "models": [], "rejected": [], "total": 0,
            "note": "上游返回 0 个模型：检查这个 Key 的权限，或改用「手动填模型」。"}
    controller, action = _run_discover(zero)
    conn = controller.connectivity_state()
    assert conn["state"] != "fail"
    assert "0 个模型" in conn["text"] and "权限" in conn["text"]


def test_discover_failure_keeps_host_and_error_detail():
    controller, action = _run_discover(None)
    assert action.ok is False
    conn = controller.connectivity_state()
    assert conn["state"] == "fail"
    assert conn["target"] == "api.example.com"
    assert "api.example.com" in conn["text"] and "gaierror" in conn["text"]


# ── CHG-20261217-07：discover 的配置校验错误（RelayError/UsageError）要直接说人话
class _RelayErrorSource(_DiscoverSource):
    def __init__(self, sections, message):
        super().__init__(sections, None)
        self._message = message

    def discover_upstream_models(self, base_url, protocol, secret):
        from djb_node.relay import RelayError
        raise RelayError(self._message)


def test_discover_usage_error_surfaces_reason_not_class_name():
    from djb_node.desktop.controller import DesktopController

    msg = "第三方中转站必须使用 https://（仅回环允许 http://；自签证书需显式 pin 指纹）"
    source = _RelayErrorSource(_discover_sections(confirm_open=True), msg)
    controller = DesktopController(source)
    controller.set_draft("base_url", "http://192.168.51.29:3000/v1")
    controller.set_draft("protocol", "openai-chat")
    action = controller.action("token_plan.discover")
    assert action.ok is False
    assert "必须使用 https://" in action.message
    assert "RelayError" not in action.message
    conn = controller.connectivity_state()
    assert conn["state"] == "fail"
    assert "必须使用 https://" in conn["text"]


def test_host_of_strips_userinfo_path_query_and_keeps_port():
    from djb_node.desktop.controller import _host_of

    assert _host_of("https://api.example.com/v1") == "api.example.com"
    assert _host_of("http://127.0.0.1:3000/v1") == "127.0.0.1:3000"
    heard = _host_of("https://user:pass@example.com/v1?api_key=sk-SECRET-123")
    assert heard == "example.com"
    assert "sk-SECRET" not in heard and "pass" not in heard
    assert _host_of("https://example.com?api_key=sk-SECRET-123") == "example.com"


def test_connectivity_usage_error_surfaces_reason_not_class_name():
    from djb_node.desktop.controller import DesktopController

    msg = "第三方中转站必须使用 https://（仅回环允许 http://；自签证书需显式 pin 指纹）"
    source = _RelayErrorSource(_discover_sections(confirm_open=True), msg)
    controller = DesktopController(source)
    action = controller.run_connectivity({
        "base_url": "http://192.168.51.29:3000/v1", "protocol": "openai-chat",
        "secret": "sk-test"})
    assert action.ok is False
    assert "必须使用 https://" in action.message
    assert "RelayError" not in action.message
    conn = controller.connectivity_state()
    assert conn["state"] == "fail"
    assert "必须使用 https://" in conn["text"]
