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
        "status": {"reason_code": "credential_invalid", "state": "paused"},
        "access": {"binding": {}},
    }))
    fields = {field.key: field for field in view.fields}
    note = fields["profile_note"].value
    assert "credential_invalid" in note and "重新绑定" in note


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
