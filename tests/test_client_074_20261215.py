# SPDX-License-Identifier: Apache-2.0
"""W3 · 客户端 0.7.4 离线回归（CR-20261215-TONIGHT-DEV）。

覆盖：Token Plan 向导自动步骤 / 收据节点签名密钥与本机 HMAC 复算 / accepted 本地
副本保留与旧库迁移 diff=0 / 费率快照提示 / 版本号。
"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import pytest

from djb_node import crypto, facts, quotes as quotes_mod
from djb_node.config import Paths
from djb_node.crypto import new_key
from djb_node.errors import AuthError
from djb_node.outbox import SealedReceiptBuffer, signature
from djb_node.secure import CredentialStore
from djb_node.store import SCHEMA_VERSION, Store


class _Store:
    def __init__(self) -> None:
        self.kv: dict[str, object] = {}

    def get_kv(self, key, default=None):
        return self.kv.get(key, default)

    def set_kv(self, key, value):
        self.kv[key] = value


# ─────────────────────────────────────────────── Token Plan 向导（自动步骤）
def test_wizard_recommended_step_math():
    from djb_node.desktop.views import _recommend_token_plan_step

    assert _recommend_token_plan_step(
        retired=False, bound=False, has_upstream=False, connectivity_ok=False,
        row_count=0, priced=0) == 1
    assert _recommend_token_plan_step(
        retired=False, bound=True, has_upstream=False, connectivity_ok=False,
        row_count=0, priced=0) == 2
    # 0.7.6：测通但还没「② 保存链接」（row_count=0）→ 留在第 2 步；
    # 已保存模型但还没设价（priced=0）→ 第 3 步「展示全部模型」。
    assert _recommend_token_plan_step(
        retired=False, bound=True, has_upstream=True, connectivity_ok=True,
        row_count=0, priced=0) == 2
    assert _recommend_token_plan_step(
        retired=False, bound=True, has_upstream=True, connectivity_ok=True,
        row_count=2, priced=0) == 3
    assert _recommend_token_plan_step(
        retired=False, bound=True, has_upstream=True, connectivity_ok=True,
        row_count=2, priced=1) == 4
    assert _recommend_token_plan_step(
        retired=False, bound=True, has_upstream=True, connectivity_ok=True,
        row_count=2, priced=2) == 5
    # 清退优先回绑定/恢复入口
    assert _recommend_token_plan_step(
        retired=True, bound=True, has_upstream=True, connectivity_ok=True,
        row_count=2, priced=2) == 1


def test_wizard_manual_step_is_temporary_and_show_all_does_not_lock():
    from djb_node.desktop import views as vw
    from tests.test_tokenplan_ui_v2_20261211 import _snapshot

    # 未绑定：默认按推荐步落到第 1 步（0.7.8 / #4：每屏标题 + 顶部 tab 取代 wizard_step 字段）
    view = vw._token_plan(_snapshot(bound=False, ui_v2=True, step=0,
                                    step_explicit=False))
    assert view.heading == "第 1 步 · 绑定电脑"
    assert [step.active for step in view.steps] == [True, False, False, False, False]
    assert any("推荐步骤" in note for note in view.notes)

    # 手动看第 4 步只是临时屏，仍有 1 主 1 次
    manual = vw._token_plan(_snapshot(step=4, step_explicit=True))
    assert manual.heading == "第 4 步 · 逐模型设置价格"
    assert any("完成后会自动回到推荐步骤" in note for note in manual.notes)
    core = [a for a in manual.actions if a.group == "当前步骤"]
    assert [a.key for a in core] == ["token_plan.apply_suggested_all",
                                     "token_plan.preview_report"]
    assert [a.primary for a in core] == [True, False]

    # 「显示全部」展开完整页面，但不锁推荐步
    show_all = vw._token_plan(_snapshot(show_all=True, step=0, step_explicit=False))
    keys = {f.key for f in show_all.fields}
    assert {"wizard_step", "protocol", "upstream_secret", "min_price"} <= keys
    sf = next(f for f in show_all.fields if f.key == "wizard_step")
    assert sf.value == "全部步骤"
    assert "完成后会自动回到推荐步骤" in sf.hint


def test_controller_business_success_resumes_auto_step():
    from djb_node.desktop.controller import DesktopController

    store = _Store()

    class _Src:
        _home = None

        def __init__(self):
            self._store = store

        def snapshot(self, sections=None):
            raise RuntimeError("本测试只测动作状态")

    source = _Src()
    controller = DesktopController(source)
    source.bids_store = lambda: store
    # 手动锁在第 4 步
    assert controller.action("token_plan.step_4").ok is True
    assert controller.token_plan_step == 4 and controller.token_plan_step_explicit is True
    # 业务成功：保存报价后解除手动锁，交回推荐步
    controller.selected["token_plan"] = "gpt-4o-mini"
    controller.set_draft("min_price", "0.35")
    result = controller.action("token_plan.save_price", confirm=lambda _t: True)
    assert result.ok is True
    assert controller.token_plan_step == 0
    assert controller.token_plan_step_explicit is False
    assert controller.token_plan_show_all is False
    # 「显示全部」也不锁：不置 explicit
    assert controller.action("token_plan.step_all").ok is True
    assert controller.token_plan_show_all is True
    assert controller.token_plan_step_explicit is False


# ─────────────────────────────────────────────── 收据签名密钥统一
def test_secure_stores_node_signing_secret_without_leaking(tmp_path):
    paths = Paths(str(tmp_path))
    paths.prepare()
    cred = CredentialStore(paths)
    secret = "ab" * 32
    cred.set_node("node-1", "ck_test", signing_secret=secret)
    assert cred.provider_signing_secret() == secret
    assert cred.provider_signing_key() == secret.encode("utf-8")
    key, source = cred.provider_signing_key_info()
    assert key == secret.encode("utf-8") and source == "node"
    info = cred.describe()
    assert info["provider_signing_key"] is True
    assert info["provider_signing_key_source"] == "node"
    assert secret not in json.dumps(info, ensure_ascii=False)
    if os.name != "nt":
        assert (os.stat(paths.credentials_file).st_mode & 0o777) == 0o600
    with pytest.raises(AuthError):
        cred.set_node("node-1", "ck_test", signing_secret="")
    cred.clear_node()
    assert cred.provider_signing_secret() is None


def test_legacy_local_provider_key_is_reported_as_local(tmp_path):
    paths = Paths(str(tmp_path))
    paths.prepare()
    cred = CredentialStore(paths)
    key = cred.provider_signing_key()
    assert len(key) == 32
    got, source = cred.provider_signing_key_info()
    assert got == key and source == "local"
    assert cred.describe()["provider_signing_key_source"] == "local"


def test_daemon_register_persists_signing_secret_and_rebuilds_factory(
        paths, store, credentials, mock, clock):
    from tests.test_daemon import _add_upstream, _daemon

    secret = "cd" * 32
    mock.register_signing_secret = secret
    _add_upstream(store, mock)
    daemon = _daemon(paths, store, credentials, mock, clock=clock)
    daemon.start()
    try:
        assert credentials.provider_signing_secret() == secret
        assert credentials.provider_signing_key() == secret.encode("utf-8")
        assert daemon.factory.provider_key == secret.encode("utf-8")
        info = credentials.describe()
        assert info["provider_signing_key_source"] == "node"
        assert secret not in json.dumps(info, ensure_ascii=False)
    finally:
        daemon.stop()


def test_daemon_register_without_signing_secret_keeps_legacy_key_warning(
        paths, store, credentials, mock, clock):
    from tests.test_daemon import _add_upstream, _daemon

    mock.register_signing_secret = None
    _add_upstream(store, mock)
    daemon = _daemon(paths, store, credentials, mock, clock=clock)
    daemon.start()
    try:
        assert credentials.provider_signing_secret() is None
        key = daemon.factory.provider_key
        assert len(key) == 32
        assert credentials.provider_signing_key_info()[1] == "local"
    finally:
        daemon.stop()


# ─────────────────────────────────────────────── accepted 保留本地副本 + 迁移
def test_accepted_receipt_retains_local_copy_and_is_not_pending(store, clock):
    buffer = SealedReceiptBuffer(store, new_key(), now=clock)
    receipt = _sample_receipt()
    assert buffer.enqueue(receipt) is True
    assert buffer.ack([receipt["receipt_id"]]) == 1
    assert buffer.count() == 0
    assert buffer.pending(now=clock()) == []
    assert buffer.get(receipt["receipt_id"]) == receipt
    rows = store.receipts()
    assert len(rows) == 1 and rows[0].acked is True
    assert store.receipt_count() == 0
    assert store.receipt_count(include_acked=True) == 1
    assert store.oldest_receipt_at() is None
    assert store.stale_receipt_count() == 0
    assert buffer.age_of_oldest_s(now=clock()) == 0
    assert not buffer.must_stop_accepting(now=clock())
    # 超期清理只清未 ack 的；已受理副本保留（不会再次误报 no_local）
    from datetime import datetime, timezone
    later = datetime(2026, 12, 20, tzinfo=timezone.utc)
    assert store.purge_receipts_older_than(later) == []
    assert buffer.get(receipt["receipt_id"]) == receipt


def test_ack_upgrade_adds_only_acked_column_and_preserves_rows(tmp_path):
    """0.7.4 迁移证据：旧 v4 库打开后仅多一列 `acked=0`，行内容/摘要/版本号全不变。"""
    home = tmp_path / "migration"
    home.mkdir()
    paths = Paths(str(home))
    paths.prepare()
    store = Store.create(paths.db_file, version="0.1.0")
    key = new_key()
    buffer = SealedReceiptBuffer(store, key)
    receipt = _sample_receipt()
    buffer.enqueue(receipt)
    before_rows = store.connect().execute(
        "SELECT receipt_id, sealed, buffered_at, attempts, next_attempt_at,"
        " last_error, stale FROM receipts ORDER BY receipt_id").fetchall()
    before_payload = [tuple(row) for row in before_rows]
    store.close()
    # 还原成 0.7.3 的 v4 表形状（无 acked 列）
    connection = sqlite3.connect(paths.db_file)
    try:
        connection.execute("ALTER TABLE receipts DROP COLUMN acked")
        connection.execute("PRAGMA user_version = 4")
        connection.commit()
        cols_before = [row[1] for row in
                       connection.execute("PRAGMA table_info(receipts)").fetchall()]
    finally:
        connection.close()
    assert "acked" not in cols_before

    reopened = Store(paths.db_file)
    try:
        reopened.connect()
        cols_after = [row[1] for row in opened_columns(paths.db_file)]
        assert cols_after == cols_before + ["acked"]
        assert SCHEMA_VERSION == 4
        connection = sqlite3.connect(paths.db_file)
        try:
            assert connection.execute("PRAGMA user_version").fetchone()[0] == 4
            after = connection.execute(
                "SELECT receipt_id, sealed, buffered_at, attempts, next_attempt_at,"
                " last_error, stale, acked FROM receipts ORDER BY receipt_id").fetchall()
        finally:
            connection.close()
        assert len(after) == len(before_payload) == 1
        assert tuple(after[0][:7]) == before_payload[0]      # 非增量列逐字节一致
        assert after[0][7] == 0
        # 密封内容仍可解密，语义未变
        decrypted = json.loads(crypto.open_sealed(key, after[0][1]).decode("utf-8"))
        assert decrypted == receipt
    finally:
        reopened.close()
    # 幂等：再次打开不报错、不再改结构
    reopened2 = Store(paths.db_file)
    try:
        reopened2.connect()
        assert len(opened_columns(paths.db_file)) == len(cols_after)
    finally:
        reopened2.close()


def opened_columns(db_file):
    connection = sqlite3.connect(db_file)
    try:
        return connection.execute("PRAGMA table_info(receipts)").fetchall()
    finally:
        connection.close()


def test_ack_upgrade_idempotent_with_real_key(tmp_path):
    """迁移可重复打开（幂等）：同一份带 key 的旧库连续打开两次都只补一列。"""
    home = tmp_path / "migration2"
    home.mkdir()
    paths = Paths(str(home))
    paths.prepare()
    store = Store.create(paths.db_file, version="0.1.0")
    key = new_key()
    buffer = SealedReceiptBuffer(store, key)
    receipt = _sample_receipt()
    buffer.enqueue(receipt)
    store.close()
    connection = sqlite3.connect(paths.db_file)
    try:
        connection.execute("ALTER TABLE receipts DROP COLUMN acked")
        connection.execute("PRAGMA user_version = 4")
        connection.commit()
    finally:
        connection.close()
    for _ in range(2):
        reopened = Store(paths.db_file)
        try:
            reopened.connect()
            assert "acked" in [row[1] for row in opened_columns(paths.db_file)]
            assert reopened.receipts()[0].acked is False
            opened = SealedReceiptBuffer(reopened, key).get(receipt["receipt_id"])
            assert opened == receipt
        finally:
            reopened.close()


# ─────────────────────────────────────────────── 收据校验（本机 HMAC / W4 字段）
def _sample_receipt(receipt_id="r1", task_id="t1"):
    fields = {"receipt_id": receipt_id, "task_id": task_id, "access": "A2",
              "usage_amount": "1000", "usage_unit": "token", "price_amount": "25"}
    return {
        "receipt_id": receipt_id, "task_id": task_id, "access": "A2",
        "usage": {"amount": "1000", "unit": "token"},
        "price": {"amount": "25", "unit": "usd_minor"},
        "sig_provider": signature(b"k" * 32, fields),
        "sig_consumer": facts.RECEIPT_SIGNATURE_PREFIX + "c" * 64,
        "usage_source": "client_reported",
    }


def _verify_controller(tmp_path, *, local, cloud, secret: str | None = None,
                       local_key: bool = False, row=None):
    from djb_node.desktop.controller import DesktopController
    from djb_node.desktop.datasource import FakeDataSource

    if secret is not None or local_key:
        paths = Paths(str(tmp_path))
        paths.prepare()
        cred = CredentialStore(paths)
        if secret is not None:
            cred.set_node("node-1", "ck_test", signing_secret=secret)
        if local_key:
            cred.provider_signing_key()
    sections = {"receipts": {"rows": [row or {
        "receipt_id": "r1", "task_id": "t1", "status": "verified"}], "note": ""}}

    class Source(FakeDataSource):
        _home = str(tmp_path)

        def local_receipt(self, receipt_id):
            return local

        def cloud_receipt(self, receipt_id):
            return cloud

    controller = DesktopController(Source(sections))
    controller.select_row("receipts", "r1")
    return controller


def _signed_receipt_with_key(key: bytes, receipt_id="r1", task_id="t1"):
    fields = {"receipt_id": receipt_id, "task_id": task_id, "access": "A2",
              "usage_amount": "1000", "usage_unit": "token", "price_amount": "25"}
    receipt = _sample_receipt(receipt_id, task_id)
    receipt["sig_provider"] = signature(key, fields)
    return receipt, fields


def test_verify_local_hmac_and_cloud_w4_top_level_fields(tmp_path):
    secret = "ab" * 32
    key = secret.encode("utf-8")
    receipt, fields = _signed_receipt_with_key(key)
    cloud = {
        "receipt_id": "r1", "state": "accepted", "task_id": "t1", "access": "A2",
        "usage_amount": "1000", "usage_unit": "token", "price_amount": "25",
        "sig_provider": receipt["sig_provider"], "price_micro": 25_000_000,
        "tokens": 1000, "model": "mock", "request_id": "req-1",
    }
    controller = _verify_controller(tmp_path, local=receipt, cloud=cloud, secret=secret)
    result = controller.action("receipts.verify")
    assert result.ok is True and "已验证" in result.message
    assert "已本机复算供方 HMAC" in result.message
    assert "已用本机节点密钥复算云端 sig_provider 一致" in result.message
    assert "平台/需方签名（sig_consumer）无法在本机独立验证" in result.message


def test_verify_cloud_canonical_fields_container_supported(tmp_path):
    secret = "ef" * 32
    key = secret.encode("utf-8")
    receipt, fields = _signed_receipt_with_key(key)
    cloud = {"receipt_id": "r1", "state": "accepted",
             "canonical_fields": dict(fields),
             "sig_provider": receipt["sig_provider"], "signature_alg": "hmac-sha256"}
    controller = _verify_controller(tmp_path, local=receipt, cloud=cloud, secret=secret)
    result = controller.action("receipts.verify")
    assert result.ok is True and "已用本机节点密钥复算云端 sig_provider 一致" in result.message


def test_verify_detects_tampered_local_provider_signature(tmp_path):
    secret = "12" * 32
    receipt, _fields = _signed_receipt_with_key(b"wrong-key-" + b"x" * 22)
    cloud = {"receipt_id": "r1", "state": "accepted"}
    controller = _verify_controller(tmp_path, local=receipt, cloud=cloud, secret=secret)
    result = controller.action("receipts.verify")
    assert result.ok is False and "不一致" in result.message
    assert "供方签名（sig_provider）" in result.message
    assert "本机复算=" in result.message


def test_verify_detects_tampered_cloud_provider_signature(tmp_path):
    secret = "34" * 32
    key = secret.encode("utf-8")
    receipt, fields = _signed_receipt_with_key(key)
    cloud = {"receipt_id": "r1", "state": "accepted", **fields,
             "sig_provider": signature(b"other-key-" + b"y" * 22, fields)}
    controller = _verify_controller(tmp_path, local=receipt, cloud=cloud, secret=secret)
    result = controller.action("receipts.verify")
    assert result.ok is False and "不一致" in result.message
    assert "云端供方签名（sig_provider）" in result.message


def test_verify_old_cloud_without_extra_fields_reports_unavailable(tmp_path):
    secret = "56" * 32
    key = secret.encode("utf-8")
    receipt, _fields = _signed_receipt_with_key(key)
    controller = _verify_controller(
        tmp_path, local=receipt, cloud={"receipt_id": "r1", "state": "accepted"},
        secret=secret)
    result = controller.action("receipts.verify")
    assert result.ok is True and "已验证" in result.message
    assert "云端未返回规范字段/sig_provider（旧接口），无法做云端复算" in result.message
    assert "平台/需方签名（sig_consumer）无法在本机独立验证" in result.message


def test_verify_without_key_blocks_cloud_recompute(tmp_path):
    receipt, fields = _signed_receipt_with_key(b"some-key-" + b"z" * 23)
    cloud = {"receipt_id": "r1", "state": "accepted", **fields,
             "sig_provider": receipt["sig_provider"]}
    controller = _verify_controller(tmp_path, local=receipt, cloud=cloud)
    result = controller.action("receipts.verify")
    assert result.ok is False and "无法验证" in result.message
    assert "本机没有签名密钥" in result.message
    assert "无法复算云端供方签名（sig_provider）" in result.message


def test_verify_warns_when_using_legacy_local_random_key(tmp_path):
    paths = Paths(str(tmp_path))
    paths.prepare()
    cred = CredentialStore(paths)
    key = cred.provider_signing_key()
    receipt, _fields = _signed_receipt_with_key(key)
    controller = _verify_controller(
        tmp_path, local=receipt, cloud={"receipt_id": "r1", "state": "accepted"},
        local_key=True)
    result = controller.action("receipts.verify")
    assert result.ok is True and "已验证" in result.message
    assert "旧版本地随机签名密钥" in result.message


# ─────────────────────────────────────────────── 费率快照提示
def _fee_dialog(template_store=None, *, source_snapshot=None, snapshot_sections=None):
    from djb_node.desktop.controller import DesktopController
    from djb_node.desktop.datasource import Snapshot

    seen: list[str] = []
    holder: dict[str, object] = {"store": template_store or _Store()}

    class _Src:
        _home = None

        def __init__(self):
            self._store = holder["store"]

        def snapshot(self, sections=None):
            if snapshot_sections is not None:
                return Snapshot(sections=snapshot_sections)
            raise RuntimeError("本测试不取数")

        def service_fee_snapshot(self):
            if source_snapshot is None:
                return None
            return source_snapshot

    source = _Src()
    controller = DesktopController(source)
    source.bids_store = lambda: source._store
    controller.selected["token_plan"] = "gpt-4o-mini"
    controller.set_draft("min_price", "0.35")
    result = controller.action("token_plan.save_price",
                               confirm=lambda text: (seen.append(text), True)[1])
    assert result.ok is True and seen
    return seen[0]


def test_fee_dialog_reads_server_snapshot_from_source():
    dialog = _fee_dialog(source_snapshot={
        "fee_bps": 1000, "fee_mode": "add", "source": "quote_ack"})
    assert "10%" in dialog and "1000bp" in dialog
    assert "1.1" in dialog and "0.39" in dialog
    assert "以成交时服务端快照为准" in dialog
    assert "quote_ack" in dialog
    assert "15%" not in dialog and "1.15" not in dialog


def test_fee_dialog_reads_server_snapshot_from_local_store():
    store = _Store()
    store.kv[facts.FEE_SNAPSHOT_KV] = {
        "fee_bps": 2000, "fee_mode": "add", "source": "quote_ack"}
    dialog = _fee_dialog(store)
    assert "20%" in dialog and "2000bp" in dialog
    assert "1.2" in dialog and "0.42" in dialog
    assert "以成交时服务端快照为准" in dialog


def test_fee_dialog_reads_server_snapshot_from_snapshot_sections():
    dialog = _fee_dialog(snapshot_sections={
        "token_plan": {"fee_snapshot": {
            "fee_bps": 500, "fee_mode": "add", "source": "quote_ack"}}})
    assert "5%" in dialog and "500bp" in dialog
    assert "1.05" in dialog and "0.37" in dialog
    assert "以成交时服务端快照为准" in dialog
    assert "15%" not in dialog


def test_fee_dialog_fallback_still_says_server_snapshot_wins():
    dialog = _fee_dialog()
    assert "15%" in dialog and "1500bp" in dialog and "1.15" in dialog
    assert "客户实付" in dialog and "最优价" in dialog
    assert "以成交时服务端快照为准" in dialog


def test_quote_publish_captures_fee_snapshot_and_persists():
    class Api:
        def publish_quote(self, payload):
            return {"quote_id": "q-1", "created": True,
                    "expires_at": "2026-12-15T00:00:00Z",
                    "fee_mode": "add", "fee_bps": 1000}

    row = quotes_mod.QuoteRow(upstream_id="u1", access="A2", model="m1",
                              price_min=35, price_max=35, ttl_s=120)
    result = quotes_mod.publish(Api(), [row], node_id="node-1")
    assert result.ok and result.fee_mode == "add" and result.fee_bps == 1000
    assert result.to_dict()["fee_mode"] == "add" and result.to_dict()["fee_bps"] == 1000
    store = _Store()
    assert quotes_mod.remember_fee_snapshot(store, result) is True
    assert facts.read_fee_snapshot(store) == (1000, "add", "quote_ack")
    assert store.kv[facts.FEE_SNAPSHOT_KV]["fee_bps"] == 1000


def test_views_fee_hint_uses_snapshot_and_default():
    from djb_node.desktop import views as vw
    from tests.test_tokenplan_ui_v2_20261211 import _snapshot

    default_hint = next(f.hint for f in vw._token_plan(
        _snapshot(show_all=True, step=0, step_explicit=False)).fields
                        if f.key == "min_price")
    assert "15%" in default_hint and "1.15" in default_hint
    snap = _snapshot(show_all=True, step=0, step_explicit=False)
    plan = dict(snap.sections["token_plan"])
    plan["fee_bps"] = 1000
    snap.sections["token_plan"] = plan
    hint = next(f.hint for f in vw._token_plan(snap).fields if f.key == "min_price")
    assert "10%" in hint and "1.1" in hint


# ─────────────────────────────────────────────── 版本 / 契约不动
def test_client_version_is_0_7_7_and_contract_untouched():
    from djb_node import __version__

    assert __version__ == "0.7.7"
    assert facts.CLIENT_VERSION == "0.7.7"
    root = Path(__file__).resolve().parents[1]
    assert 'version = "0.7.7"' in (root / "pyproject.toml").read_text(encoding="utf-8")


# ─────────────────────────────────────────────── 审计修复：acked 本地副本不截断新收据
def test_buffer_get_finds_receipt_beyond_old_scan_window(store):
    """旧实现只扫 receipts(limit=10000)：超过 1 万行旧收据后新收据 get 返回 None。"""
    key = new_key()
    buffer = SealedReceiptBuffer(store, key)
    receipt = _sample_receipt("r-new", "t-new")
    assert buffer.enqueue(receipt) is True
    connection = store.connect()
    connection.executemany(
        "INSERT INTO receipts (receipt_id, sealed, buffered_at, attempts, acked)"
        " VALUES (?,?,?,?,1)",
        [("old-%05d" % index, "dummy", "2026-01-01T00:00:00+00:00", 0)
         for index in range(10005)])
    connection.commit()
    assert store.receipt("r-new") is not None
    assert buffer.get("r-new") == receipt


def test_acked_retention_purges_only_expired_acked_rows(store, clock):
    key = new_key()
    buffer = SealedReceiptBuffer(store, key, now=clock)
    done = _sample_receipt("r-done", "t1")
    pending = _sample_receipt("r-pending", "t2")
    assert buffer.enqueue(done) is True
    assert buffer.ack(["r-done"]) == 1
    assert buffer.enqueue(pending) is True
    from datetime import timedelta
    later = clock.current + timedelta(days=facts.RECEIPT_ACKED_RETENTION_DAYS + 1)
    purged = store.purge_acked_receipts(later)
    assert purged == ["r-done"]
    assert store.receipt("r-done") is None
    assert store.receipt("r-pending") is not None
    assert buffer.get("r-pending") == pending


def test_local_receipts_use_newest_rows_after_acked_retention(tmp_path):
    """保留 acked 行后，本地回退列表必须取最新 200 条（旧实现按升序被旧行占满）。"""
    from djb_node.desktop.datasource import LocalDataSource
    from djb_node.store import Store as StoreCls

    paths = Paths(str(tmp_path))
    paths.prepare()
    store = StoreCls.create(paths.db_file, version="0.1.0")
    buffer = SealedReceiptBuffer(store, CredentialStore(paths).buffer_key())
    for index in range(210):
        receipt = _sample_receipt("r-%04d" % index, "t-%04d" % index)
        assert buffer.enqueue(receipt) is True
    rows, note, readable = LocalDataSource(home=tmp_path)._local_receipts()
    assert note == "" and readable is True
    ids = [row["receipt_id"] for row in rows]
    assert len(ids) == 200
    assert ids[0] == "r-0209" and "r-0000" not in ids
    assert rows[0].get("created_at")
    store.close()


# ─────────────────────────────────────────────── 审计修复：signing_secret 跨节点/恢复/重载
def test_set_node_clears_stale_signing_secret_only_when_node_changes(tmp_path):
    paths = Paths(str(tmp_path))
    paths.prepare()
    credentials = CredentialStore(paths)
    secret = "ab" * 32
    credentials.set_node("node-a", "ck_a", signing_secret=secret)
    credentials.set_node("node-a", "ck_a2")             # 同节点无新 secret：保留
    assert credentials.provider_signing_secret() == secret
    credentials.set_node("node-b", "ck_b")              # 换节点无新 secret：清除旧密钥
    assert credentials.provider_signing_secret() is None
    key = credentials.provider_signing_key()
    assert len(key) == 32 and key != secret.encode("utf-8")
    assert credentials.provider_signing_key_info()[1] == "local"


def test_daemon_register_new_node_without_secret_rebuilds_factory(
        paths, store, credentials, mock, clock):
    from tests.test_daemon import _add_upstream, _daemon

    old_secret = "ab" * 32
    credentials.set_node("n_old", "ck_old", signing_secret=old_secret)
    mock.register_signing_secret = None
    _add_upstream(store, mock)
    daemon = _daemon(paths, store, credentials, mock, clock=clock)
    assert daemon.factory.provider_key == old_secret.encode("utf-8")
    daemon.api = daemon._api_factory(mock.base_url, None)
    assert daemon._register() is True
    assert credentials.node_id() == mock.register_node_id != "n_old"
    assert credentials.provider_signing_secret() is None
    assert daemon.factory.provider_key == credentials.provider_signing_key()
    assert daemon.factory.provider_key != old_secret.encode("utf-8")


def test_recover_saves_signing_secret_when_cloud_returns_it(
        home, mock_server, capsys):
    from djb_node.cli import main
    from tests.mock_m02 import CLIENT_KEY, NODE_ID

    assert main(["init", "--no-env", "--gateway", mock_server.base_url]) == 0
    paths = Paths(str(home))
    credentials = CredentialStore(paths)
    credentials.set_node(NODE_ID, CLIENT_KEY)
    recovered_key = "ck_recovered_0123456789abcdef"
    secret = "ef" * 32
    mock_server.register_client_key = recovered_key
    mock_server.register_signing_secret = secret
    capsys.readouterr()
    assert main(["auth", "--recover", "--json"]) == 0
    assert credentials.client_key() == recovered_key
    assert credentials.provider_signing_secret() == secret


def test_reload_refreshes_credentials_and_signing_factory(
        paths, store, credentials, mock, clock):
    from tests.test_daemon import _daemon
    from tests.mock_m02 import CLIENT_KEY, NODE_ID

    old_secret = "ab" * 32
    new_secret = "cd" * 32
    credentials.set_node(NODE_ID, CLIENT_KEY, signing_secret=old_secret)
    daemon = _daemon(paths, store, credentials, mock, clock=clock)
    daemon.api = daemon._api_factory(mock.base_url, CLIENT_KEY)
    credentials.set_node(NODE_ID, "ck_rotated_0123456789abcdef",
                         signing_secret=new_secret)
    result = daemon.reload_config()
    assert result["ok"] is True
    assert "credentials:client_key" in result["applied"]
    assert "credentials:signing_key" in result["applied"]
    assert daemon.api.client_key == "ck_rotated_0123456789abcdef"
    assert daemon.factory.provider_key == new_secret.encode("utf-8")


# ─────────────────────────────────────────────── 审计修复：清退节点 ui_v2 主按钮 / 离线校验口径
def test_retired_ui_v2_primary_action_is_reset_not_disabled_bind():
    from djb_node.desktop import views as vw
    from tests.test_tokenplan_ui_v2_20261211 import _snapshot

    snapshot = _snapshot(bound=True, step=0, step_explicit=False, ui_v2=True)
    access = dict(snapshot.sections["access"])
    access["daemon"] = {"reason_code": "retired", "reason": "已清退"}
    snapshot.sections["access"] = access
    view = vw._token_plan(snapshot)
    core = [action for action in view.actions if action.group == "当前步骤"]
    assert core and core[0].key == "token_plan.goto_access_reset"
    assert core[0].primary is True and core[0].enabled is True
    assert all(not (action.primary and not action.enabled) for action in view.actions)


def test_offline_local_only_receipts_are_not_counted_as_verified(monkeypatch, tmp_path):
    from djb_node.desktop import datasource as ds
    from djb_node.desktop import views as vw
    from djb_node.desktop.datasource import LocalDataSource
    from tests.test_desktop_nodecloud import _seed_local_receipt

    _seed_local_receipt(tmp_path, "r1", "t1", signature_hex="a" * 64)
    source = LocalDataSource(home=tmp_path)

    def _offline(*_args, **_kwargs):
        raise ds.ProviderError("offline")

    monkeypatch.setattr(source, "_cloud_pages", _offline)
    section = source._receipts()
    assert section["origin"] == "local"
    assert section["rows"][0]["local_check"] == "local_only"
    snapshot = ds.Snapshot({"receipts": section})
    assert vw._overview_verify(snapshot) == ("0 / 1 通过", "muted")
    text = vw._receipts(snapshot).plain_text()
    assert "仅本机（未云端比对）" in text
    assert "仅本机副本" in text


def test_daemon_flush_purges_expired_acked_local_copies(
        paths, store, credentials, mock, clock):
    from datetime import timedelta
    from tests.test_daemon import _daemon

    buffer = SealedReceiptBuffer(store, credentials.buffer_key(), now=clock)
    receipt = _sample_receipt("r-old", "t-old")
    assert buffer.enqueue(receipt) is True
    assert buffer.ack(["r-old"]) == 1
    daemon = _daemon(paths, store, credentials, mock, clock=clock)
    later = clock.current + timedelta(days=facts.RECEIPT_ACKED_RETENTION_DAYS + 1)
    daemon._flush_receipts(later)
    assert store.receipt("r-old") is None


def test_signing_secret_whitespace_is_stripped_and_blank_rejected(tmp_path):
    paths = Paths(str(tmp_path))
    paths.prepare()
    credentials = CredentialStore(paths)
    secret = "ab" * 32
    credentials.set_node("node-1", "ck_1", signing_secret="  " + secret + "\n")
    assert credentials.provider_signing_secret() == secret
    assert credentials.provider_signing_key() == secret.encode("utf-8")
    credentials.set_provider_signing_secret("\t" + secret + "  ")
    assert credentials.provider_signing_secret() == secret
    with pytest.raises(AuthError):
        credentials.set_node("node-1", "ck_1", signing_secret="   ")
    with pytest.raises(AuthError):
        credentials.set_provider_signing_secret("\n\t ")


def test_reload_rebuilds_factory_when_provider_key_info_is_none(
        paths, store, credentials, mock, clock):
    from tests.test_daemon import _daemon

    credentials.set_node("node-1", "ck_0123456789abcdef",
                         signing_secret="ab" * 32)
    daemon = _daemon(paths, store, credentials, mock, clock=clock)
    old_key = daemon.factory.provider_key
    replacement = b"\x01" * 32
    credentials.provider_signing_key_info = lambda: (None, "none")
    credentials.provider_signing_key = lambda: replacement
    result = daemon.reload_config()
    assert "credentials:signing_key" in result["applied"]
    assert daemon.factory.provider_key == replacement
    assert daemon.factory.provider_key != old_key


def test_describe_provider_key_source_ignores_blank_signing_secret(tmp_path):
    paths = Paths(str(tmp_path))
    paths.prepare()
    credentials = CredentialStore(paths)
    credentials.set_node("node-1", "ck_1", signing_secret="ab" * 32)
    assert credentials.describe()["provider_signing_key_source"] == "node"
    data = credentials._load_all()
    data["signing_secret"] = "   \t"
    credentials._save_all(data)
    described = credentials.describe()
    assert described["provider_signing_key_source"] != "node"
    assert described["provider_signing_key_source"] in ("local", "none")
