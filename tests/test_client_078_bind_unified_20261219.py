# SPDX-License-Identifier: Apache-2.0
"""CHG-20261219-02 §17.3 / 图 02：绑定码统一 v2（客户端侧）。

统一规则：**一个词 / 一种格式 / 一套生命周期**
* 一律叫「绑定码」（不再混用「短码」「设备码」）；
* 8 位 ``^[A-Z2-9]{8}$``，显示 ``XXXX-XXXX``；10 分钟、一次性；
* **成功前不失效**（失败可重试），成功后这个码作废；
* 等待态显示剩余时间与 5/15/30 s 退避。
"""
from __future__ import annotations

from djb_node import device_flow as df
from djb_node.desktop import views as vw
from djb_node.desktop.app import demo_snapshot
from djb_node.desktop.controller import DesktopController
from djb_node.desktop.datasource import FakeDataSource
from djb_node.desktop.datasource import Snapshot


FULL_NODE_ID = "n_" + "3f9a2c1b" * 4


def _pending_snapshot(**flow):
    data = {"enabled": True, "state": "pending", "user_code": "8f3k2p9q",
            "verify_url": "https://tkbank.ai/activate",
            "confirm_url": "https://tkbank.ai/activate?user_code=8F3K2P9Q",
            "attempts": 2, "elapsed_s": 12, "expires_in": 600, "reason": "", "hint": ""}
    data.update(flow)
    sections = dict(demo_snapshot().sections)
    sections["access"] = {
        "config": {"price_mode": "auto", "node_secret": "••••1234", "node_id": FULL_NODE_ID},
        "valid": True, "saved": True,
        "binding": {"state": "unbound", "node_id": FULL_NODE_ID},
        "node_id": FULL_NODE_ID, "node_id_source": "credentials",
        "display_name": "测试机", "note": "", "path": "~/.djb/desktop/access-config.json",
    }
    sections["account"] = {
        "profile": {"node_id": FULL_NODE_ID, "display_name": "测试机", "state": "active",
                    "region": "cn-east", "platform": "linux",
                    "last_seen_at": "2026-12-19T10:00:00Z", "bound": False},
        "security": {"storage": "file", "node_id": FULL_NODE_ID},
        "device_flow": data,
        "note": "",
    }
    return Snapshot(sections)


def test_pending_binding_code_is_named_and_shows_remaining_time():
    view = vw.build_view("account", _pending_snapshot())
    field = next(item for item in view.fields if item.key == "device_state")
    assert field.label == "绑定码"                        # 不再叫「绑定短码」
    assert "8F3K-2P9Q" in field.value
    assert "还剩 9:48" in field.value                      # 600 - 12 = 588 s = 9:48
    assert "等待第 2 次确认（5/15/30 s 退避）" in field.value
    assert "绑定码只用于绑定" in field.hint
    assert "成功前不失效" in field.hint or "成功前不失效" in field.value


def test_copy_action_is_called_binding_code():
    view = vw.build_view("account", _pending_snapshot())
    copy = next(item for item in view.actions if item.key == "account.copy_short_code")
    assert copy.label == "复制绑定码"
    controller = DesktopController(FakeDataSource(dict(demo_snapshot().sections)))
    controller.device_flow = df.DeviceFlow(user_code="8f3k2p9q", state="pending")
    result = controller.action("account.copy_short_code")
    assert result.ok and result.effect == "copy" and result.payload == "8F3K-2P9Q"
    assert "已复制绑定码" in result.message and "一次性" in result.message


def test_pending_account_text_no_longer_says_short_code():
    text = vw.build_view("account", _pending_snapshot()).plain_text()
    assert "短码" not in text
    assert "绑定码" in text


def test_expired_text_uses_binding_code_wording():
    flow = df.DeviceFlow(state="pending", user_code="8F3K2P9Q", device_code="dc", attempts=1)
    flow = df.apply_poll(flow, {"state": "expired"}, attempts=1)
    assert flow.state == "expired"
    assert "绑定码已过期" in flow.reason
    assert "绑定码" in flow.hint and "短码" not in flow.hint


def test_success_keeps_invalid_semantics_and_retry_allowed_before_that():
    flow = df.DeviceFlow(state="pending", user_code="8F3K2P9Q", device_code="dc")
    flow = df.apply_poll(flow, {"state": "denied"}, attempts=1)
    # 失败不失效：状态是 denied（非 approved），hint 明确可以重试
    assert flow.approved is False and "重试" in flow.hint
    flow = df.apply_poll(flow, {"state": "approved", "node_id": "n_x"}, attempts=2)
    assert flow.approved is True
    # 云端只回 state 没有 node_id 时不算成功（0.5.8 假绑定防线仍在）
    flow2 = df.apply_poll(df.DeviceFlow(state="pending", device_code="dc"),
                          {"state": "approved"}, attempts=1)
    assert flow2.bound_node_id == ""
