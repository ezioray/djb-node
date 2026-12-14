# SPDX-License-Identifier: Apache-2.0
"""mock M02 / M05 / 上游端点（纯 http.server，无数据库、无外网）。

上游侧同时提供两种协议（P2 探针协议感知用）：

* ``POST /v1/chat/completions`` —— OpenAI 兼容（含 SSE 流式）；
* ``POST /v1/messages`` —— anthropic-messages 形状（``content`` 块 + ``stop_reason``
  + ``usage.{input_tokens,output_tokens}``，流式发 ``message_start`` /
  ``content_block_delta`` / ``message_delta`` / ``message_stop``）；
* ``GET /v1/models`` —— 模型清单（两个协议都打这一个）。
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

PROTOCOL_VERSION = "1.0.0"
CLIENT_KEY = "ck_" + "test_mock_client_key_0123456789abcdef"
NEW_CLIENT_KEY = "ck_" + "test_rotated_key_0123456789abcdef"
NODE_ID = "node-mock-1"
POLICY_VERSION = "policy-1"
# 固定测试纪元：daemon 用假时钟（2026-10-24T00:00Z），mock 不得用真实时间生成 issued_at，
# 否则每天 UTC 00:05 之后「issued_at 在未来」会假失败（时间炸弹）。
TEST_EPOCH = "2026-10-24T00:00:00Z"


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def policy_payload(*, policy_version: str = POLICY_VERSION, quotas=None,
                   issued_at: str | None = None) -> dict[str, Any]:
    return {
        "policy_version": policy_version,
        "protocol_version": PROTOCOL_VERSION,
        "issued_at": issued_at or TEST_EPOCH,
        "effective_at": "2026-10-24T00:00:00Z",
        "digest": "b" * 64,
        "quotas": quotas or [],
        "directives": [],
        # 固定纪元 + 1h TTL 会在真实时钟 01:00Z 后永久过期（子进程用真实时钟）。
        # 统一给 10 年 TTL；过期场景由用例自行覆写 expires_at / policy_override。
        # 显式远期 expires_at：parse_policy 对 policy_ttl_s 有 30 天上限，
        # 超出会回退到默认 1h（真实时钟 01:00Z 后必过期）。过期场景由用例覆写。
        "expires_at": "2036-01-01T00:00:00Z",
        "settings": {"policy_ttl_s": 3600},
    }


class MockServer:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.heartbeats: list[dict[str, Any]] = []
        self.receipts: list[dict[str, Any]] = []
        # CR-20261106-OFFICIAL-SUPPLY-01 报价：内容指纹命中即复用（created=false，
        # 与云端 quotes.register 一致：不升版本、不延长 expires_at）
        self.quotes: list[dict[str, Any]] = []
        self.quote_keys: dict[tuple, str] = {}
        self.quote_fail_models: set[str] = set()
        self.quote_status = 201
        #: 探针上报的模拟状态（200=正常；429=预算超限，配合 extra_headers["Retry-After"]）
        self.probe_status = 200
        # P4（R29）：permit 签发行为。permit_enabled=False 模拟**老云端**（404 → 客户端降级）
        self.permit_enabled = True
        self.permit_status = 200
        self.permits_issued: list[dict] = []
        self.reports_seen: list[dict] = []
        self.policy_version = POLICY_VERSION
        self.policy_issued_at: str | None = None
        self.policy_updated = True
        self.policy_quotas: list[dict[str, Any]] = []
        self.register_state = "active"
        self.register_returns_key = True
        self.fail_register_count = 0
        # R8（F1）：注册响应里的节点身份（默认与既有用例一致；恢复用例可换值验证「身份变化」）
        self.register_node_id = NODE_ID
        self.register_client_key = CLIENT_KEY
        # W3 0.7.4：注册响应可带节点供方签名密钥（= 云端 derive_secret(node_id)）；
        # 默认 None 模拟旧云端（客户端保留旧随机 key 并记 warning）。
        self.register_signing_secret: str | None = None
        # R8（F1）：绑定/轮换前先吃 401 client_key_revoked 的次数（模拟网页端刚解绑）
        self.binding_revoked_count = 0
        self.pair_revoked_count = 0
        # P5（CR-20261106-OFFICIAL-SUPPLY-01）：注册唯一键冲突。非 None 时注册端点按云侧
        # 40903 的真实形状回包（`{"error":{...,"code":40903,"message":...,"node_id":...}}`）。
        self.register_conflict_code: int | None = None
        self.register_conflict_message = "该设备已注册并已绑定账户：请在原账户解绑或联系管理员（INV-01）"
        self.policy_override: dict[str, Any] | None = None
        self.fail_heartbeat_count = 0
        self.fail_receipts_count = 0
        self.heartbeat_status = 200
        # 40305 的响应体里可以带「节点当前状态」（云 app/supply/router.py::_fail 平铺 details）。
        # None = 老形状（只有 message），用来覆盖「不猜状态」的兜底路径。
        self.heartbeat_error_state: str | None = None
        self.receipts_status = 200
        self.policy_status = 200
        self.capabilities_status = 200
        self.capabilities_override: dict[str, Any] | None = None
        self.chat_status = 200
        self.chat_usage = {"prompt_tokens": 7, "completion_tokens": 5, "total_tokens": 12}
        # anthropic-messages（P2 探针协议感知）：`POST /v1/messages`
        self.messages_status = 200
        self.messages_usage = {"input_tokens": 7, "output_tokens": 5}
        # `GET /v1/models` 的清单（None = 原来的单条 mock-model）
        self.models: list[str] | None = None
        self.extra_headers: dict[str, str] = {}
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.port = 0

    # ── 生命周期
    def start(self) -> "MockServer":
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt: str, *args: Any) -> None:
                return

            def _body(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length") or "0")
                if not length:
                    return {}
                try:
                    return json.loads(self.rfile.read(length).decode("utf-8"))
                except ValueError:
                    return {}

            def _json(self, status: int, payload: Any) -> None:
                data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                for key, value in outer.extra_headers.items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(data)

            def _error(self, status: int, code: int, message: str,
                       **extra: Any) -> None:
                self._json(status, {"error": {"type": "invalid_request_error",
                                              "code": code, "message": message,
                                              "request_id": "mock", **extra}})

            def do_GET(self) -> None:                      # noqa: N802
                path = self.path.split("?", 1)[0]
                outer.requests.append({"method": "GET", "path": path,
                                       "headers": dict(self.headers)})
                if path == "/api/v1/protocol/capabilities":
                    if outer.capabilities_status != 200:
                        self._error(outer.capabilities_status, 42601, "protocol")
                        return
                    if outer.capabilities_override is not None:
                        self._json(200, outer.capabilities_override)
                        return
                    self._json(200, {"protocol_version": PROTOCOL_VERSION,
                                     "min_supported_version": PROTOCOL_VERSION,
                                     "capabilities": [{"id": "chat_completions",
                                                       "version": "1.0.0",
                                                       "status": "stable"},
                                                      {"id": "receipts",
                                                       "version": "1.0.0",
                                                       "status": "stable"}],
                                     "server_time": _iso_now()})
                    return
                if path == "/api/v1/protocol/deprecations":
                    self._json(200, {"items": [], "protocol_version": PROTOCOL_VERSION})
                    return
                if path == "/api/v1/node/policy":
                    if not outer._authed(self):
                        return
                    if outer.policy_status != 200:
                        self._error(outer.policy_status, 40305, "node state")
                        return
                    if_none_match = (self.headers.get("If-None-Match") or "").strip()
                    if if_none_match and if_none_match == outer.policy_version:
                        self.send_response(304)
                        self.send_header("ETag", outer.policy_version)
                        self.end_headers()
                        return
                    if outer.policy_override is not None:
                        self._json(200, outer.policy_override)
                        return
                    self._json(200, policy_payload(
                        policy_version=outer.policy_version,
                        quotas=outer.policy_quotas,
                        issued_at=outer.policy_issued_at))
                    return
                if path == "/api/v1/node/binding":
                    if not outer._authed(self):
                        return
                    if outer.binding_revoked_count > 0:
                        outer.binding_revoked_count -= 1
                        self._error(401, 40102, "节点密钥已失效",
                                    reason="client_key_revoked")
                        return
                    self._json(200, {"node_id": NODE_ID, "bound": True,
                                     "account_id": "acct-1"})
                    return
                if path == "/v1/models":
                    # `models` 旋钮：探针用例要「一个上游挂多个模型」；缺省仍是 mock-model，
                    # 既有用例的清单不变。
                    listed = outer.models or ["mock-model"]
                    self._json(200, {"object": "list", "data": [
                        {"id": model, "object": "model", "owned_by": "mock"}
                        for model in listed]})
                    return
                self._error(404, 40401, "not found")

            def do_POST(self) -> None:                     # noqa: N802
                path = self.path.split("?", 1)[0]
                body = self._body()
                outer.requests.append({"method": "POST", "path": path,
                                       "headers": dict(self.headers), "body": body})
                if path == "/api/v1/node/register":
                    if outer.fail_register_count > 0:
                        outer.fail_register_count -= 1
                        self._error(500, 50001, "mock register failure")
                        return
                    if outer.register_conflict_code is not None:
                        self._error(409, outer.register_conflict_code,
                                    outer.register_conflict_message, node_id=NODE_ID)
                        return
                    payload = {"node_id": outer.register_node_id,
                               "state": outer.register_state,
                               "policy_version": outer.policy_version,
                               "protocol_version": PROTOCOL_VERSION,
                               "server_time": _iso_now()}
                    if outer.register_returns_key:
                        payload["client_key"] = outer.register_client_key
                    if outer.register_returns_key and outer.register_signing_secret:
                        payload["signing_secret"] = outer.register_signing_secret
                    self._json(201, payload)
                    return
                if path == "/api/v1/node/pair":
                    if outer.pair_revoked_count > 0:
                        outer.pair_revoked_count -= 1
                        self._error(401, 40102, "节点密钥已失效",
                                    reason="client_key_revoked")
                        return
                    self._json(201, {"node_id": NODE_ID, "client_key": NEW_CLIENT_KEY,
                                     "key_prefix": "ck_test_",
                                     "previous_key_expires_at": _iso_now()})
                    return
                if path == "/api/v1/node/binding":
                    if outer.binding_revoked_count > 0:
                        outer.binding_revoked_count -= 1
                        self._error(401, 40102, "节点密钥已失效",
                                    reason="client_key_revoked")
                        return
                    self._json(200, {"node_id": NODE_ID, "bound": True,
                                     "account_id": "acct-1"})
                    return
                if path == "/api/v1/node/heartbeat":
                    if not outer._authed(self):
                        return
                    outer.heartbeats.append(body)
                    if outer.fail_heartbeat_count > 0:
                        outer.fail_heartbeat_count -= 1
                        self._error(500, 50001, "mock failure")
                        return
                    if outer.heartbeat_status != 200:
                        code = {403: 40305, 429: 42901, 426: 42601}.get(
                            outer.heartbeat_status, 50001)
                        extra = ({"state": outer.heartbeat_error_state}
                                 if (outer.heartbeat_status == 403
                                     and outer.heartbeat_error_state) else {})
                        self._error(outer.heartbeat_status, code,
                                    "frozen" if outer.heartbeat_status == 403 else "err",
                                    **extra)
                        return
                    updated = outer.policy_updated
                    outer.policy_updated = False
                    self._json(200, {"server_time": _iso_now(),
                                     "protocol_version": PROTOCOL_VERSION,
                                     "policy_version": outer.policy_version,
                                     "next_heartbeat_seconds": 30,
                                     "policy_updated": updated,
                                     "announcement": {"seq": len(outer.heartbeats),
                                                      "accepted": True,
                                                      "expires_at": _iso_now()}})
                    return
                if path == "/api/v1/node/upstream":
                    self._json(200, {"upstream_id": "up-1", "state": "declared",
                                     "models_declared": body.get("models") or [],
                                     "probe_hint": "probe_locally"})
                    return
                if path == "/api/v1/node/probe-permits":
                    if not outer.permit_enabled:
                        self._json(404, {"error": {"code": 40401, "message": "not found"}})
                        return
                    if outer.permit_status != 200:
                        self._error(outer.permit_status, 42901, "probe budget exceeded",
                                    reason="probe_budget_exceeded")
                        return
                    permit = {"permit": f"v1.stub.{len(outer.permits_issued)}",
                              "permit_id": f"jti-{len(outer.permits_issued)}",
                              "upstream_id": body.get("upstream_id"),
                              "expires_at": _iso_now(), "ttl_s": 120, "mode": "enforce",
                              "budget": {"limit": 4, "used_today": 0, "remaining": 3,
                                         "next_allowed_at": _iso_now(), "retry_after_s": 0}}
                    outer.permits_issued.append(permit)
                    self._json(200, permit)
                    return
                if path == "/api/v1/node/upstream/probe":
                    outer.reports_seen.append(body)
                    # 事故 02-INCIDENT-PROBE-BURN：可模拟云端 429（含 Retry-After），
                    # 用来验证客户端退避——旧客户端在这里是**无声重试**。
                    if outer.probe_status != 200:
                        self._error(outer.probe_status, 42901, "probe budget exceeded",
                                    reason="probe_budget_exceeded")
                        return
                    self._json(200, {"upstream_id": body.get("upstream_id"),
                                     "state": "verified", "recorded_at": _iso_now(),
                                     "probe_budget": {"limit": 4, "used_today": 1,
                                                      "remaining": 3, "retry_after_s": 0}})
                    return
                if path == "/api/v1/schedule/quotes":
                    # 云端契约：X-Client-Key 鉴权；body {node_id?, access, model, unit,
                    # price_min, price_max?, ttl_s, currency?}；201 + 扁平 QuoteAck
                    if not outer._authed(self):
                        return
                    outer.quotes.append(body)
                    model = body.get("model")
                    if model in outer.quote_fail_models:
                        self._error(400, 40001, "mock quote rejected")
                        return
                    if outer.quote_status != 201:
                        self._error(outer.quote_status, 50001, "mock quote failure")
                        return
                    fingerprint = (body.get("node_id") or NODE_ID, body.get("access"),
                                   model, body.get("unit"), body.get("price_min"),
                                   body.get("price_max"), body.get("ttl_s"),
                                   body.get("currency"))
                    created = fingerprint not in outer.quote_keys
                    quote_id = outer.quote_keys.setdefault(
                        fingerprint, "q-" + str(len(outer.quote_keys) + 1))
                    self._json(201, {"quote_id": quote_id, "state": "active",
                                     "quote_version": 1 if created else 1,
                                     "expires_at": _iso_now(), "created": created})
                    return
                if path == "/api/v1/node/receipts":
                    if not outer._authed(self):
                        return
                    if not self.headers.get("X-DJB-Idempotency-Key"):
                        self._error(400, 40001, "idempotency required")
                        return
                    outer.receipts.append(body)
                    if outer.fail_receipts_count > 0:
                        outer.fail_receipts_count -= 1
                        self._error(500, 50001, "mock receipts failure")
                        return
                    if outer.receipts_status != 200:
                        self._error(outer.receipts_status, 40001, "bad receipts")
                        return
                    receipts = body.get("receipts") or []
                    self._json(200, {"accepted": [item.get("receipt_id") for item in receipts],
                                     "rejected": []})
                    return
                if path == "/v1/chat/completions":
                    outer._chat(self, body)
                    return
                if path == "/v1/messages":
                    outer._messages(self, body)
                    return
                self._error(404, 40401, "not found")

            def do_DELETE(self) -> None:                   # noqa: N802
                path = self.path.split("?", 1)[0]
                outer.requests.append({"method": "DELETE", "path": path,
                                       "headers": dict(self.headers)})
                if path == "/api/v1/node/binding":
                    self._json(200, {"node_id": NODE_ID, "bound": False})
                    return
                self._error(404, 40401, "not found")

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever,
                                        kwargs={"poll_interval": 0.05}, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    @property
    def base_url(self) -> str:
        return "http://127.0.0.1:" + str(self.port)

    @property
    def upstream_base_url(self) -> str:
        return self.base_url + "/v1"

    # ── 行为
    def _authed(self, handler: BaseHTTPRequestHandler) -> bool:
        key = handler.headers.get("X-Client-Key")
        if key in (CLIENT_KEY, NEW_CLIENT_KEY):
            return True
        handler._json(401, {"error": {"type": "authentication_error", "code": 40101,
                                      "message": "bad key", "request_id": "mock"}})
        return False

    def _chat(self, handler: BaseHTTPRequestHandler, body: dict[str, Any]) -> None:
        if self.chat_status != 200:
            handler._json(self.chat_status, {"error": {"type": "upstream_error",
                                                       "code": 50903,
                                                       "message": "mock upstream",
                                                       "request_id": "mock"}})
            return
        if body.get("stream"):
            handler.send_response(200)
            handler.send_header("Content-Type", "text/event-stream")
            handler.send_header("Cache-Control", "no-cache")
            handler.end_headers()
            chunks = [
                {"id": "chatcmpl-1", "object": "chat.completion.chunk",
                 "choices": [{"index": 0, "delta": {"content": "你"}}]},
                {"id": "chatcmpl-1", "object": "chat.completion.chunk",
                 "choices": [{"index": 0, "delta": {"content": "好"}}]},
                {"id": "chatcmpl-1", "object": "chat.completion.chunk",
                 "choices": [], "usage": dict(self.chat_usage)},
            ]
            for chunk in chunks:
                handler.wfile.write(("data: " + json.dumps(chunk,
                                                           ensure_ascii=False) + "\n\n")
                                    .encode("utf-8"))
                handler.wfile.flush()
            handler.wfile.write(b"data: [DONE]\n\n")
            handler.wfile.flush()
            handler.close_connection = True
            return
        handler._json(200, {"id": "chatcmpl-1", "object": "chat.completion",
                            "created": 1, "model": body.get("model"),
                            "choices": [{"index": 0,
                                         "message": {"role": "assistant",
                                                     "content": "你好"},
                                         "finish_reason": "stop"}],
                            "usage": dict(self.chat_usage)})

    def _messages(self, handler: BaseHTTPRequestHandler, body: dict[str, Any]) -> None:
        """anthropic-messages 形状（P2：探针协议感知；流式 = 事件名 + data 两行一组）。"""
        if self.messages_status != 200:
            handler._json(self.messages_status,
                          {"type": "error",
                           "error": {"type": "api_error", "message": "mock upstream"}})
            return
        if body.get("stream"):
            handler.send_response(200)
            handler.send_header("Content-Type", "text/event-stream")
            handler.send_header("Cache-Control", "no-cache")
            handler.end_headers()
            events: list[tuple[str, dict[str, Any]]] = [
                ("message_start", {"type": "message_start",
                                   "message": {"id": "msg_1", "model": body.get("model"),
                                               "usage": {"input_tokens":
                                                         self.messages_usage["input_tokens"]}}}),
                ("content_block_start", {"type": "content_block_start", "index": 0,
                                         "content_block": {"type": "text", "text": ""}}),
                ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                         "delta": {"type": "text_delta", "text": "你"}}),
                ("message_delta", {"type": "message_delta",
                                   "delta": {"stop_reason": "max_tokens"},
                                   "usage": {"output_tokens":
                                             self.messages_usage["output_tokens"]}}),
                ("message_stop", {"type": "message_stop"}),
            ]
            for name, payload in events:
                handler.wfile.write(("event: " + name + "\n").encode("utf-8"))
                handler.wfile.write(("data: " + json.dumps(payload, ensure_ascii=False)
                                     + "\n\n").encode("utf-8"))
                handler.wfile.flush()
            handler.close_connection = True
            return
        handler._json(200, {"id": "msg_1", "type": "message", "role": "assistant",
                            "model": body.get("model"),
                            "content": [{"type": "text", "text": "你好"}],
                            "stop_reason": "max_tokens",
                            "usage": dict(self.messages_usage)})
