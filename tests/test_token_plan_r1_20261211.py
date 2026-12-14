# SPDX-License-Identifier: Apache-2.0
"""R1 共享 Token Plan 止血：配置读取不再假阻断；清退节点有唯一恢复入口。"""
from __future__ import annotations

from pathlib import Path

from djb_node.desktop import datasource as ds
from djb_node.desktop import views as vw


class _Store:
    """最小 kv store：让 _bids_block 走到 config 分支，而不是在账本初始化处提前返回。"""

    def __init__(self) -> None:
        self.kv: dict[str, object] = {}

    def get_kv(self, key, default=None):
        return self.kv.get(key, default)

    def set_kv(self, key, value):
        self.kv[key] = value


def test_bids_block_does_not_fake_config_blocker(tmp_path: Path, monkeypatch) -> None:
    """回归：datasource 曾用未导入的 Paths，NameError 被吞成「本机配置读不到」。

    修复后同一路径应返回空 blocker；干净机器（无 config.json）也不会被误拦。
    """
    source = ds.LocalDataSource(home=tmp_path)
    monkeypatch.setattr(source, "_store", lambda: _Store())
    block = source._bids_block()
    assert block["report_blocker"] == ""
    assert "config_error" not in block


def _snapshot(reason_code: str, state: str = "retired") -> ds.Snapshot:
    return ds.Snapshot({
        "status": {"state": state},
        "access": {"daemon": {"reason_code": reason_code, "reason": "已清退"}},
        "token_plan": {"upstreams": [], "bids": {"report_blocker": ""}},
        "receipts": {},
        "account": {},
    })


def test_retired_token_plan_shows_reset_entry_and_explains() -> None:
    view = vw._token_plan(_snapshot("retired"))
    assert view.cards[0].value == vw.MARK_FAIL + " 已清退"
    reset = [a for a in view.actions if a.key == "token_plan.goto_access_reset"]
    assert len(reset) == 1
    assert reset[0].nav == "access"
    assert reset[0].primary is True
    assert "清退" in view.notes[0]
    report = [a for a in view.actions if a.key == "token_plan.report"][0]
    assert "清退" in report.reason


def test_normal_node_has_no_retired_entry() -> None:
    view = vw._token_plan(_snapshot("", state="online"))
    assert view.cards[0].value == vw.MARK_DONE + " 已上线"
    assert not [a for a in view.actions if a.key == "token_plan.goto_access_reset"]


def test_retired_ui_v2_primary_action_is_reset_not_disabled_bind() -> None:
    from tests.test_tokenplan_ui_v2_20261211 import _snapshot as ui_snapshot

    snapshot = ui_snapshot(bound=True, step=0, step_explicit=False, ui_v2=True)
    access = dict(snapshot.sections["access"])
    access["daemon"] = {"reason_code": "retired", "reason": "已清退"}
    snapshot.sections["access"] = access
    view = vw._token_plan(snapshot)
    core = [action for action in view.actions if action.group == "当前步骤"]
    assert core and core[0].key == "token_plan.goto_access_reset"
    assert core[0].primary is True and core[0].enabled is True
    assert all(not (action.primary and not action.enabled) for action in view.actions)


def test_offline_local_only_receipts_not_counted_as_verified(monkeypatch, tmp_path) -> None:
    from tests.test_desktop_nodecloud import _seed_local_receipt

    _seed_local_receipt(tmp_path, "r1", "t1", signature_hex="a" * 64)
    source = ds.LocalDataSource(home=tmp_path)

    def _offline(*_args, **_kwargs):
        raise ds.ProviderError("offline")

    monkeypatch.setattr(source, "_cloud_pages", _offline)
    section = source._receipts()
    assert section["origin"] == "local"
    assert section["rows"][0]["local_check"] == "local_only"
    snapshot = ds.Snapshot({"receipts": section})
    text = vw._receipts(snapshot).plain_text()
    assert "仅本机（未云端比对）" in text
    assert "仅本机副本" in text
