# SPDX-License-Identifier: Apache-2.0
"""S3 客户端建议价同步：拉取 → 缓存 → 供方页可见；失败保留旧缓存。"""
from __future__ import annotations

from types import SimpleNamespace

from djb_node import facts
from djb_node.errors import UsageError
from djb_node.pricing_sync import PricingSyncClient, pricing_sync_enabled


class _Store:
    def __init__(self):
        self.kv = {}

    def get_kv(self, key, default=None):
        return self.kv.get(key, default)

    def set_kv(self, key, value):
        self.kv[key] = value


class _Credentials:
    def __init__(self, key="ck_test"):
        self._key = key

    def client_key(self):
        return self._key


class _Api:
    def __init__(self, payload=None, error=None):
        self.payload = payload
        self.error = error
        self.calls = 0

    def pricing_suggested(self):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.payload


def _client(api, store=None, key="ck_test"):
    return PricingSyncClient(store or _Store(), SimpleNamespace(gateway_url="http://x"),
                             _Credentials(key), api=api)


def test_pricing_sync_flag_is_registered_and_default_on():
    """0.7.8（CHG-20261219-02 §17.1 / 图 01·05）：owner 01:52 批准默认开（原 False）。"""
    from djb_node.config import ClientConfig

    spec = facts.FEATURE_FLAGS[facts.PRICING_SYNC_FLAG]
    assert spec["default"] is True
    for field in facts.FLAG_REQUIRED_FIELDS:
        assert spec.get(field) not in (None, ""), field
    assert pricing_sync_enabled(ClientConfig()) is True
    config = ClientConfig()
    config.extra = {"feature_flags": {facts.PRICING_SYNC_FLAG: False}}
    assert pricing_sync_enabled(config) is False
    assert pricing_sync_enabled(None) is False


def test_sync_caches_source_and_models():
    store = _Store()
    api = _Api({"source": "market_min", "fallback_from": None,
                "models": [{"model": "gpt-x", "price_min_minor": 10,
                            "price_max_minor": 50}]})
    outcome = _client(api, store).sync()
    assert outcome["state"] == "ok" and outcome["models"] == 1
    assert store.kv[facts.PRICING_SYNC_KV]["source"] == "market_min"
    assert store.kv[facts.PRICING_SYNC_MODELS_KV]["models"][0]["model"] == "gpt-x"


def test_sync_404_writes_empty_not_stale_prices():
    store = _Store()
    error = UsageError("尚无已发布建议价", code=40401,
                       details={"status": 404}, reason="no_published_book")
    outcome = _client(_Api(error=error), store).sync()
    assert outcome["state"] == "empty"
    assert store.kv[facts.PRICING_SYNC_KV]["state"] == "empty"
    assert store.kv[facts.PRICING_SYNC_MODELS_KV]["models"] == []


def test_sync_without_client_key_does_not_call_cloud():
    api = _Api({})
    outcome = _client(api, key="").sync()
    assert outcome["state"] == "skipped" and outcome["reason"] == "no_client_key"
    assert api.calls == 0


def test_suggested_text_is_rendered_from_minor_units():
    from djb_node.desktop.views import _suggested_price_text
    assert _suggested_price_text({"price_min_minor": 10, "price_max_minor": 50}) \
        == "0.10–0.50 元/百万"
    assert _suggested_price_text(None) == "—"
    assert _suggested_price_text({"price_min_minor": 0, "price_max_minor": 50}) == "—"


def test_desktop_reads_cached_suggestions_without_network():
    from djb_node.desktop.datasource import LocalDataSource

    store = _Store()
    store.kv[facts.PRICING_SYNC_KV] = {"state": "ok", "source": "market_min",
                                       "fallback_from": "settled_avg"}
    store.kv[facts.PRICING_SYNC_MODELS_KV] = {
        "state": "ok", "models": [{"model": "gpt-x", "price_min_minor": 10,
                                   "price_max_minor": 50}]}
    source = object.__new__(LocalDataSource)
    source._store = lambda: store                     # 只读缓存，不发请求
    got = source._pricing_source()
    assert got["state"] == "ok" and got["source"] == "market_min"
    assert got["fallback_from"] == "settled_avg"
    assert got["models"][0]["price_min_minor"] == 10


def test_desktop_empty_cache_says_no_published_book():
    from djb_node.desktop.datasource import LocalDataSource

    store = _Store()
    store.kv[facts.PRICING_SYNC_KV] = {"state": "empty", "source": "legacy"}
    store.kv[facts.PRICING_SYNC_MODELS_KV] = {"state": "empty", "models": []}
    source = object.__new__(LocalDataSource)
    source._store = lambda: store
    got = source._pricing_source()
    assert got["state"] == "empty"
    assert "暂无" in got["text"] and got["models"] == []


def test_bid_rows_show_suggested_price_column():
    from djb_node.desktop.views import _bid_rows

    plan = {"models": [{"model": "gpt-x", "upstream_id": "up-1", "canonical": "gpt-x",
                        "announceable": True}]}
    bids = {"rows": {}, "cloud": {"state": "ok", "source": "market_min",
                                  "models": [{"model": "gpt-x", "price_min_minor": 10,
                                              "price_max_minor": 50}]}}
    rows = _bid_rows(plan, bids)
    assert len(rows) == 1
    # 三价 + 旧单价格 + 云端建议 + 生效来源共 10 列
    assert len(rows[0].cells) == 10
    assert rows[0].cells[8] == "0.10–0.50 元/百万"
    assert rows[0].cells[9] == "未设价"

    # state=empty 时 models 可能是上一轮残留；旧建议价不能再显示。
    stale = {"rows": {}, "cloud": {"state": "empty", "models": [
        {"model": "gpt-x", "price_min_minor": 10, "price_max_minor": 50}]}}
    assert _bid_rows(plan, stale)[0].cells[8] == "—"
