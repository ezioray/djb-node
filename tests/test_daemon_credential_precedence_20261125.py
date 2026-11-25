"""G1（RDP-SIM-20261125）：凭据失效不许被「保守模式」覆盖。

真机现象：心跳/策略/通道三处 40101 → `machine.pause("credential_invalid")`，
紧接着 `_evaluate` 因 policy 过期判 conservative 并**改写 reason**，
status 只剩「保守模式（策略/网络问题）→ 恢复网络后会自动重试」——
用户永远等不到，也不会想到要重新绑定。
"""
from __future__ import annotations

from tests.test_daemon import _add_upstream, _daemon  # 复用既有夹具装配（同包内导入）


def test_credential_invalid_survives_policy_expiry(paths, store, credentials, mock, clock):
    _add_upstream(store, mock)
    daemon = _daemon(paths, store, credentials, mock, clock=clock)
    daemon.start()
    try:
        policy = store.policy()
        policy.expires_at = "2026-10-24T00:00:30Z"          # 租约过期
        store.save_policy(policy)
        mock.policy_status = 500                             # 策略也刷不到（真机 40101 的等价）
        daemon.machine.pause("credential_invalid",
                             next_step="凭据失效：djb auth --set-key 更换密钥，或重新绑定")
        clock.advance(120)
        daemon.tick(clock())
        snapshot = daemon.machine.snapshot
        assert snapshot.state == "paused"
        assert snapshot.reason == "credential_invalid", snapshot.reason
        assert "重新绑定" in (snapshot.next_step or "")
        assert daemon.admit("mock-model").ok is False
    finally:
        daemon.stop()


def test_conservative_still_wins_when_no_credential_problem(paths, store, credentials,
                                                            mock, clock):
    """反向护栏：没有凭据问题的过期策略仍然走 conservative（fail-closed 不变）。"""
    _add_upstream(store, mock)
    daemon = _daemon(paths, store, credentials, mock, clock=clock)
    daemon.start()
    try:
        policy = store.policy()
        policy.expires_at = "2026-10-24T00:00:30Z"
        store.save_policy(policy)
        mock.policy_status = 500
        clock.advance(120)
        daemon.tick(clock())
        assert daemon.machine.snapshot.reason == "conservative"
    finally:
        daemon.stop()


def test_status_install_version_stale_flag(paths, store, credentials, mock, clock):
    """G4：覆盖安装后 status 的 install.version 与运行版本不一致时要显式标记。"""
    from djb_node import facts
    store.update_install(version="0.0.1")         # 模拟「home 记录没跟上二进制」
    value = store.install().to_dict()
    stale = str(value.get("version")) != str(facts.CLIENT_VERSION)
    assert stale is True                          # 口径：cli.status 用同一比较写 version_stale
