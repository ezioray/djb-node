# SPDX-License-Identifier: Apache-2.0
"""S3 · 客户端建议价同步：把云端 `node/pricing/suggested` 缓存到本机。

为什么需要它
============
云端 414 建议价簿 / 价源选择器早已存在，但桌面「逐模型底价」页只读
``rc14/pricing_source`` 这个 kv，**从未有写入方**——所以供方永远看到
「待云端开通」，后台把建议价切到 T1–T4 也到不了客户端。本模块补上这一环：

    GET /api/v1/node/pricing/suggested  →  rc14/pricing_source（来源/回退）
                                        →  rc14/suggested_prices（版本 + 逐模型）

纪律
====
* **只缓存，不算价**：price_min/price_max 由云端算好；本机不改写、不补 0。
* **失败保留旧缓存**：网络/5xx 不覆盖上一版；404（尚无已发布建议价）写
  ``state="empty"``，让页面显示“暂无”而不是“接口坏了”。
* **不记价格明细到日志**：只记 source / 行数 / 错误类；模型名与价格属于供方商业信息。
* 开关 ``client.pricing_sync.enabled`` 默认关闭；关闭时停拉取、缓存只读保留。
"""
from __future__ import annotations

import threading
import time
from datetime import datetime
from typing import Any, Callable, Mapping

from . import facts
from .api import NodeApi
from .config import ClientConfig, feature_flag
from .errors import DjbError
from .httpclient import HttpClient
from .logging_setup import event
from .secure import CredentialStore
from .store import Store
from .util import iso, utcnow

__all__ = ["PricingSyncClient", "pricing_sync_enabled"]


def pricing_sync_enabled(config: Any) -> bool:
    """唯一求值入口：开关关闭时不建线程、不发请求。"""
    return bool(config is not None and feature_flag(config, facts.PRICING_SYNC_FLAG))


class PricingSyncClient:
    """拉取 → 校验形状 → 写两个 kv；不碰状态机、不阻断接单。"""

    def __init__(self, store: Store, config: ClientConfig, credentials: CredentialStore,
                 *, api: NodeApi | None = None, http: HttpClient | None = None,
                 now: Callable[[], Any] = utcnow) -> None:
        self.store = store
        self.config = config
        self.credentials = credentials
        self.http = http or HttpClient(timeout=float(facts.PRICING_SYNC_TIMEOUT_S))
        self.api = api or NodeApi(config.gateway_url,
                                  client_key=credentials.client_key(), http=self.http)
        self._now = now or utcnow
        self._lock = threading.Lock()
        self._last: dict[str, Any] = {"state": "idle"}
        self._stop = threading.Event()

    # ─────────────────────────────────────────────────────── 一次同步
    def sync(self) -> dict[str, Any]:
        key = self.credentials.client_key()
        if not key:
            outcome = {"state": "skipped", "reason": "no_client_key",
                       "at": iso(self._now())}
            self._last = outcome
            return outcome
        # 重配对/轮换密钥后，daemon 不一定重启；每轮按当前 key 重建，避免拿旧 key 401。
        current_key = getattr(self.api, "client_key", key)
        if current_key is not None and current_key != key:
            self.api = NodeApi(self.config.gateway_url, client_key=key, http=self.http)
        try:
            payload = self.api.pricing_suggested()
        except DjbError as exc:
            status = (exc.details or {}).get("status")
            if status == 404:
                # 云端还没有已发布建议价：写 empty，不覆盖上一版逐模型价格？
                # 404 代表“当前无发布”，旧版不应继续当有效价展示；清 models 但保留来源空态。
                self.store.set_kv(facts.PRICING_SYNC_KV, {
                    "state": "empty", "source": "legacy", "fallback_from": None,
                    "at": iso(self._now()), "text": "云端暂无已发布建议价",
                })
                self.store.set_kv(facts.PRICING_SYNC_MODELS_KV, {
                    "state": "empty", "models": [], "fetched_at": iso(self._now()),
                })
                outcome = {"state": "empty", "reason": "no_published_book",
                           "at": iso(self._now())}
                self._last = outcome
                event("pricing.sync", state="empty", reason="no_published_book")
                return outcome
            outcome = {"state": "error", "error": type(exc).__name__,
                       "status": status, "at": iso(self._now())}
            self._last = outcome
            event("pricing.sync", state="error", error=type(exc).__name__, status=status)
            return outcome
        except Exception as exc:                             # noqa: BLE001 - 永不打断主环
            outcome = {"state": "error", "error": type(exc).__name__,
                       "at": iso(self._now())}
            self._last = outcome
            event("pricing.sync", state="error", error=type(exc).__name__)
            return outcome

        models = payload.get("models")
        if not isinstance(models, list):                     # NodeApi 已校验；双保险
            outcome = {"state": "error", "error": "bad_models", "at": iso(self._now())}
            self._last = outcome
            return outcome
        source = str(payload.get("source") or "legacy")
        fallback = payload.get("fallback_from")
        moment = iso(self._now())
        with self._lock:
            self.store.set_kv(facts.PRICING_SYNC_KV, {
                "state": "ok", "source": source,
                "fallback_from": fallback if isinstance(fallback, str) and fallback else None,
                "expires_at": payload.get("expires_at"), "at": moment,
            })
            self.store.set_kv(facts.PRICING_SYNC_MODELS_KV, {
                "state": "ok", "version": payload.get("version"),
                "payload_hash": payload.get("payload_hash"),
                "source": source,
                "fallback_from": fallback if isinstance(fallback, str) and fallback else None,
                "models": models, "fetched_at": moment,
            })
        outcome = {"state": "ok", "source": source, "models": len(models),
                   "at": moment}
        self._last = outcome
        event("pricing.sync", state="ok", source=source, models=len(models))
        return outcome

    # ─────────────────────────────────────────────────────── 线程 / 状态
    def run_forever(self) -> None:
        """后台线程体：失败退避，永不抛出（不影响心跳/接单）。"""
        backoff = (60, 300, 900, 1800)
        failures = 0
        while not self._stop.is_set():
            try:
                outcome = self.sync()
                if outcome.get("state") in ("ok", "empty", "skipped"):
                    failures = 0
                    interval = facts.PRICING_SYNC_INTERVAL_S
                else:
                    interval = backoff[min(failures, len(backoff) - 1)]
                    failures += 1
            except Exception as exc:                         # noqa: BLE001 - 线程不能死
                # sync() 内部已兜住网络/形状错误；这里兜 store 写入等意外，留事件再退避。
                event("pricing.sync.crashed", level="warning", error=type(exc).__name__)
                self._last = {"state": "error", "error": type(exc).__name__,
                              "at": iso(self._now())}
                interval = backoff[min(failures, len(backoff) - 1)]
                failures += 1
            if self._stop.wait(max(1.0, float(interval))):
                break

    def stop(self) -> None:
        self._stop.set()

    def status(self) -> dict[str, Any]:
        cached = self.store.get_kv(facts.PRICING_SYNC_KV, {})
        models = self.store.get_kv(facts.PRICING_SYNC_MODELS_KV, {})
        return {"last": dict(self._last),
                "cached": cached if isinstance(cached, Mapping) else {},
                "models": len(models.get("models") or []) if isinstance(models, Mapping) else 0}
