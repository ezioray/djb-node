# SPDX-License-Identifier: Apache-2.0
"""CHG-20261219-02 D-2（E4）：``auth --recover`` 换 client_key 后云端客户端必须重建。

真机缺陷（session-5ce63d98）：``auth --recover`` 之后 ``NodeCloudClient`` 仍持旧
client_key → ``POST /node/binding/device`` 401，只有重启客户端才恢复。
根因：0.7.7 ``datasource._ensure_cloud()`` 把 ``self._cloud`` 固化，不再看凭据变没变。

修法：``LocalDataSource`` 记住「建成时用的凭据指纹」；每次取 cloud 时比对本机
client_key 指纹，变了就作废旧客户端并当场按新凭据重建（重建失败给 None，不回落旧客户端）。
注入的 cloud（单测桩）不参与重建。
"""
from __future__ import annotations

from pathlib import Path

from djb_node.config import Paths
from djb_node.secure import CredentialStore
from djb_node.desktop import datasource as ds
from djb_node.desktop.controller import DesktopController


class _Cloud:
    """按构造时读到的 client_key 记住自己是哪一版云端客户端。"""

    def __init__(self, key: str) -> None:
        self.key = key

    def profile(self):
        return {"node_id": "n_1"}


def _source(tmp_path, factory):
    return ds.LocalDataSource(home=tmp_path, cloud_factory=factory,
                              runner=lambda argv: {"state": "stopped"},
                              facts=lambda: {}, which=lambda name: None,
                              bench=lambda **kw: {})


def _set_key(tmp_path, key: str) -> None:
    paths = Paths(str(tmp_path))
    paths.prepare()
    CredentialStore(paths).set_node("n_1", key)


def test_rotated_client_key_rebuilds_the_cloud_client(tmp_path):
    """client_key 变了（recover）→ 下一次取 cloud 重建，而不是继续用旧 key 的客户端。"""
    _set_key(tmp_path, "ck_old_0001")
    built: list[str] = []

    def factory(home):
        key = CredentialStore(Paths(str(home))).client_key() or ""
        built.append(key)
        return _Cloud(key)

    source = _source(tmp_path, factory)
    first = source.cloud
    assert isinstance(first, _Cloud) and first.key == "ck_old_0001"
    assert source.cloud is first                      # 凭据没变：不反复重建
    assert built == ["ck_old_0001"]

    _set_key(tmp_path, "ck_new_0002")                 # auth --recover / 重新绑定
    second = source.cloud
    assert isinstance(second, _Cloud) and second.key == "ck_new_0002"
    assert second is not first
    assert built == ["ck_old_0001", "ck_new_0002"]
    # 同一轮快照内多次取用只装配一次（重建后仍稳定）
    assert source.cloud is second
    assert built == ["ck_old_0001", "ck_new_0002"]


def test_controller_device_client_follows_the_rebuilt_cloud(tmp_path):
    """``_device_client()``（绑定设备码用）拿到的是重建后的客户端。"""
    _set_key(tmp_path, "ck_old_0001")

    def factory(home):
        return _Cloud(CredentialStore(Paths(str(home))).client_key() or "")

    source = _source(tmp_path, factory)
    controller = DesktopController(source)
    assert controller._device_client().key == "ck_old_0001"     # noqa: SLF001
    _set_key(tmp_path, "ck_new_0002")
    assert controller._device_client().key == "ck_new_0002"     # noqa: SLF001


def test_rebuild_failure_returns_none_instead_of_stale_client(tmp_path):
    """新凭据装配失败 → 给 None（如实说没接通），绝不回落旧 key 的客户端（那个必然 401）。"""
    _set_key(tmp_path, "ck_old_0001")
    calls: list[str] = []

    def factory(home):
        key = CredentialStore(Paths(str(home))).client_key() or ""
        calls.append(key)
        return _Cloud(key) if len(calls) == 1 else None

    source = _source(tmp_path, factory)
    assert source.cloud.key == "ck_old_0001"
    _set_key(tmp_path, "ck_new_0002")
    assert source.cloud is None
    assert calls == ["ck_old_0001", "ck_new_0002"]
    # 下一轮刷新再试（不是永久 None）
    assert source.cloud is None                       # 同一轮不再重试
    _set_key(tmp_path, "ck_new_0002")
    # snapshot() 会重置每轮一次的重试闸门；这里手动模拟下一轮
    source._cloud_probed = False                      # noqa: SLF001
    assert source.cloud is None
    assert calls == ["ck_old_0001", "ck_new_0002", "ck_new_0002"]


def test_injected_cloud_is_never_replaced(tmp_path):
    """单测注入的 cloud 桩不参与凭据比对（否则既有桩测试会被重建吃掉）。"""
    _set_key(tmp_path, "ck_any")
    stub = object()
    source = ds.LocalDataSource(home=tmp_path, cloud=stub, runner=lambda argv: {},
                                facts=lambda: {}, which=lambda name: None,
                                bench=lambda **kw: {})
    assert source.cloud is stub
    _set_key(tmp_path, "ck_other")
    assert source.cloud is stub


def test_missing_credentials_keeps_existing_client(tmp_path):
    """读不到凭据（文件暂不可读/被清空）时不做重建——由 _cloud_call 的离线原因兜底。"""
    _set_key(tmp_path, "ck_only")
    source = _source(tmp_path, lambda home: _Cloud(
        CredentialStore(Paths(str(home))).client_key() or ""))
    first = source.cloud
    assert first.key == "ck_only"
    Path(str(Paths(str(tmp_path)).credentials_file)).write_text("{}", encoding="utf-8")
    assert source.cloud is first
