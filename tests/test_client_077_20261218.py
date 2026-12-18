# SPDX-License-Identifier: Apache-2.0
"""CHG-20261218-02（0.7.7）：RM-090 缺陷 D1 / D4 回归。

1. D1a ``recover_binding()`` 成功后连 ``status`` 域一起刷 → 下一次点击不再被
   ``_binding_key_invalid()`` 打回 ``auth --recover``（真机 5 连）；
2. D1b daemon 凭据重载（client_key 变了）→ 失败计数 / 退避清零，
   ``_next_heartbeat_at`` 回到 now（下一 tick 立刻心跳 → online）；
3. D4 ``LocalDataSource.cloud`` 属性存在 → ``_device_client()`` 不再是 None。
"""
from __future__ import annotations

from djb_node.desktop.controller import DesktopController
from djb_node.desktop.datasource import FakeDataSource


class _RecoverSource(FakeDataSource):
    """recover 成功后 status 就变 online（模拟 daemon 重新心跳成功）。"""

    def __init__(self, sections):
        super().__init__(sections)
        self.recovered = False

    def snapshot(self, *, sections=None):
        if self.recovered and (sections is None or "status" in sections):
            self._sections["status"] = {"state": "online", "reason": ""}
        return super().snapshot(sections=sections)


def test_recover_success_refreshes_status_so_next_click_does_not_recover_again():
    src = _RecoverSource({
        "status": {"state": "paused", "reason": "credential_invalid"},
        "account": {"profile": {}, "security": {}, "note": ""},
        "access": {"binding": {"state": "unbound"}},
    })
    calls: list[list[str]] = []

    def cli(argv):
        calls.append(list(argv))
        if list(argv)[:2] == ["auth", "--recover"]:
            src.recovered = True
        return {"ok": True}

    controller = DesktopController(src, cli=cli)
    assert controller._binding_key_invalid() is True           # noqa: SLF001
    result = controller.action("account.bind_recover")
    assert result.ok is True
    assert controller._binding_key_invalid() is False          # noqa: SLF001
    assert controller.snapshot.get("status")["reason"] == ""

    # 再点「手输绑定码」→ 必须进 ask_code 流程，而不是又一轮 auth --recover
    asked: list[int] = []
    controller.ask_code = lambda: (asked.append(1) or "BC-1")
    controller.action("account.bind")
    assert asked == [1]
    assert [c[:2] for c in calls].count(["auth", "--recover"]) == 1
    assert any(c[:2] == ["auth", "--bind"] for c in calls)


def test_reload_credentials_resets_failure_backoff_and_next_heartbeat(
        paths, store, credentials, mock, clock):
    from tests.mock_m02 import CLIENT_KEY, NODE_ID
    from tests.test_daemon import _daemon

    credentials.set_node(NODE_ID, CLIENT_KEY)
    daemon = _daemon(paths, store, credentials, mock, clock=clock)
    daemon.api = daemon._api_factory(mock.base_url, CLIENT_KEY)
    daemon._consecutive_failures = 5                           # noqa: SLF001
    daemon._forbidden_failures = 2                             # noqa: SLF001
    from datetime import timedelta
    daemon._next_heartbeat_at = clock() + timedelta(hours=1)   # noqa: SLF001
    assert daemon._next_heartbeat_at > clock()                 # noqa: SLF001

    credentials.set_node(NODE_ID, "ck_rotated_0123456789abcdef")
    result = daemon.reload_config()
    assert "credentials:client_key" in result["applied"]
    assert daemon._consecutive_failures == 0                   # noqa: SLF001
    assert daemon._forbidden_failures == 0                     # noqa: SLF001
    assert daemon._next_heartbeat_at <= clock()                # noqa: SLF001


def test_local_datasource_cloud_property_feeds_device_client(tmp_path):
    """D4：`_device_client()` 读 `source.cloud`；LocalDataSource 以前没有这个属性。"""
    from djb_node.desktop.datasource import LocalDataSource

    source = LocalDataSource(home=tmp_path, cloud=object())
    assert source.cloud is not None
    controller = DesktopController(source)
    assert controller._device_client() is source.cloud       # noqa: SLF001

    empty = LocalDataSource(home=tmp_path, cloud=None, cloud_factory=lambda home: None)
    assert empty.cloud is None
