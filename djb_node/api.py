# SPDX-License-Identifier: Apache-2.0
"""M02 / M05 出站调用（只消费，不拥有）。

端点与信封按当前契约（只读；版本一律看 `openapi.yaml` 的 `info.version`，本文件不写死版本号）：

    POST /api/v1/node/register            201  首次 pending；同指纹幂等
    POST /api/v1/node/pair                201  生成 / 轮换 X-Client-Key（明文只回一次）
    GET  /api/v1/node/binding                  查询绑定
    POST /api/v1/node/binding                  一次性码绑定
    POST /api/v1/node/heartbeat           200  心跳 + 容量公告
    POST /api/v1/node/upstream            200  申报 A1/A2/B（只报 credential_handle）
    POST /api/v1/node/upstream/probe      200  上报**本地**体检结论（服务端不探测）
    POST /api/v1/schedule/quotes          201  供方区间报价（内容不变时复用，不延长 TTL）
    GET  /api/v1/node/policy              200 / 304（If-None-Match = policy_version）
    GET  /api/v1/protocol/capabilities    200
    GET  /api/v1/protocol/deprecations    200
    POST /api/v1/node/channel/poll        200 / 204（C10c 长轮询取 job；204 = 暂无 job）
    POST /api/v1/node/channel/result      200  回传 job 结果（幂等键 = job_id）
    GET  /api/v1/node/model-catalog       200 / 304（M18b 模型/tokenizer 签名 bundle）
    POST /api/v1/node/model-sync/state    200  上报已应用版本 / 漂移 / 错误类
    GET  /api/v1/node/notifications       200  站内信列表（游标 since / limit / category）
    GET  /api/v1/node/notifications/unread_count  200 未读数（G4：下划线，spec 口径）
    POST /api/v1/node/notifications/{id}/read     200 标记已读（幂等）
    POST /api/v1/node/notifications/{id}/ack      200 确认（幂等）

硬规则：出站头只用 spec 头名；凭据只在 X-Client-Key 头里出现，绝不进 URL / body /
日志；错误信封只按 type / code / reason 判断，不解析 message 文案。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from . import facts, protocol
from .errors import (AuthError, ConflictError, DjbError, ForbiddenError, NetworkError,
                     RateLimitError, UsageError, VerifyError)
from .httpclient import HttpClient, HttpResponse, join_url
from .util import first_line, new_request_id, utcnow


@dataclass
class PolicyFetch:
    status: int
    payload: dict[str, Any] | None
    etag: str | None
    not_modified: bool


class NodeApi:
    """M02 / M05 的薄客户端。401 一律 fail-closed；429/5xx 交给退避层。"""

    def __init__(self, base_url: str, *, client_key: str | None = None,
                 http: HttpClient | None = None,
                 protocol_version: str = facts.PROTOCOL_VERSION,
                 capabilities: tuple[str, ...] = protocol.CLIENT_CAPABILITIES,
                 clock: Callable[[], Any] = utcnow) -> None:
        self.base_url = (base_url or "").rstrip("/")
        self.client_key = client_key
        self.http = http or HttpClient()
        self.protocol_version = protocol_version
        self.client_capabilities = tuple(capabilities)
        self._clock = clock

    # ─────────────────────────────────────────────────────── 基础
    def url(self, path: str) -> str:
        return join_url(self.base_url, path)

    def _headers(self, *, idempotency_key: str | None = None,
                 request_id: str | None = None,
                 extra: dict[str, str] | None = None) -> dict[str, str]:
        return protocol.build_headers(
            client_key=self.client_key, protocol_version=self.protocol_version,
            capabilities=self.client_capabilities,
            request_id=request_id or new_request_id(),
            idempotency_key=idempotency_key, extra=extra)

    def _call(self, method: str, path: str, *, json_body: Any = None,
              idempotency_key: str | None = None,
              extra_headers: dict[str, str] | None = None,
              timeout: float | None = None) -> HttpResponse:
        response = self.http.request(
            method, self.url(path),
            headers=self._headers(idempotency_key=idempotency_key, extra=extra_headers),
            json_body=json_body, timeout=timeout)
        if response.status >= 400:
            raise raise_for_response(response, what=path)
        return response

    # ─────────────────────────────────────────────────────── 协议（无鉴权）
    def capabilities(self) -> protocol.CapabilityView:
        response = self._call("GET", protocol.PATHS["capabilities"], timeout=10)
        return protocol.parse_capabilities(response.json())

    def deprecations(self, *, protocol_major: int | None = None) -> list[dict[str, Any]]:
        path = protocol.PATHS["deprecations"]
        if protocol_major is not None:
            path = path + "?protocol_major=" + str(int(protocol_major))
        response = self._call("GET", path, timeout=10)
        return protocol.parse_deprecations(response.json())

    # ─────────────────────────────────────────────────────── 注册 / 绑定
    def register(self, *, hardware_fingerprint: str,
                 access_modes: list[str] | None = None,
                 capabilities: list[str] | None = None,
                 platform: str = facts.PLATFORM,
                 client_version: str = facts.CLIENT_VERSION) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "platform": platform,
            "hardware_fingerprint": hardware_fingerprint,
            "client_version": client_version,
            "protocol_version": self.protocol_version,
            "capabilities": list(capabilities or self.client_capabilities),
        }
        if access_modes:
            payload["access_modes"] = list(access_modes)
        response = self._call("POST", protocol.PATHS["register"], json_body=payload, timeout=20)
        body = response.json()
        if not isinstance(body, dict) or not body.get("node_id"):
            raise NetworkError("注册响应缺少 node_id（契约不匹配）", code=50001)
        return body

    def pair_key(self, node_id: str, *, rotate: bool = False,
                 overlap_seconds: int = 0) -> dict[str, Any]:
        payload = {"node_id": node_id, "rotate": bool(rotate),
                   "overlap_seconds": int(max(0, overlap_seconds))}
        response = self._call("POST", protocol.PATHS["pair"], json_body=payload, timeout=20)
        body = response.json()
        if not isinstance(body, dict) or not body.get("client_key"):
            raise NetworkError("密钥轮换响应缺少 client_key（契约不匹配）", code=50001)
        return body

    def binding(self, node_id: str) -> dict[str, Any]:
        response = self._call("GET", protocol.PATHS["binding"] + "?node_id="
                              + _quote(node_id), timeout=10)
        body = response.json()
        return body if isinstance(body, dict) else {}

    def bind(self, node_id: str, code: str) -> dict[str, Any]:
        payload = {"node_id": node_id, "code": code}
        response = self._call("POST", protocol.PATHS["binding"], json_body=payload, timeout=20)
        body = response.json()
        return body if isinstance(body, dict) else {}

    def unbind(self, node_id: str) -> dict[str, Any]:
        response = self._call("DELETE", protocol.PATHS["binding"] + "?node_id="
                              + _quote(node_id), timeout=10)
        body = response.json()
        return body if isinstance(body, dict) else {}

    # ─────────────────────────────────────────────────────── 心跳 / 公告
    def heartbeat(self, payload: dict[str, Any]) -> dict[str, Any]:
        response = self._call("POST", protocol.PATHS["heartbeat"], json_body=payload,
                              timeout=15)
        body = response.json()
        if not isinstance(body, dict):
            raise NetworkError("心跳响应不是 JSON 对象（契约不匹配）", code=50001)
        return body

    # ─────────────────────────────────────────────────────── 上游
    def declare_upstream(self, payload: dict[str, Any]) -> dict[str, Any]:
        response = self._call("POST", protocol.PATHS["upstream"], json_body=payload,
                              timeout=20)
        body = response.json()
        return body if isinstance(body, dict) else {}

    def issue_probe_permit(self, upstream_id: str) -> dict[str, Any] | None:
        """领一张探针许可（P4 · R29）。失败**不抛**：返回 ``None`` 让调用方按旧路走。

        为什么不抛：老云端（<1.19.0）没有这个路径，404 属正常降级；网络抖动也不该
        让整轮探针停摆——签发的意义是**省钱**，不是**挡住体检**。
        """
        try:
            response = self._call("POST", protocol.PATHS["probe_permits"],
                                  json_body={"upstream_id": upstream_id}, timeout=10)
            body = response.json()
            return body if isinstance(body, dict) and body.get("permit") else None
        except DjbError as exc:
            if exc.code in (40401, 404):
                return None
            raise
        except Exception:
            return None

    def report_probe(self, payload: dict[str, Any]) -> dict[str, Any]:
        response = self._call("POST", protocol.PATHS["upstream_probe"], json_body=payload,
                              timeout=20)
        body = response.json()
        return body if isinstance(body, dict) else {}

    # ─────────────────────────────────────────────────────── 报价（CR-20261106-OFFICIAL-SUPPLY-01）
    def publish_quote(self, payload: dict[str, Any]) -> dict[str, Any]:
        """POST /api/v1/schedule/quotes 发布一条区间报价（201；内容不变时服务端复用）。

        请求体**照云端契约抄，字段名不要改**：``{node_id?, access, model, unit,
        price_min, price_max?, ttl_s, currency?}``；``price_min`` / ``price_max`` 是
        **USD 分的整数**（每 1M tokens）。响应 ``{quote_id, state, quote_version,
        expires_at, created}``。

        错误分类与既有方法一致（:func:`raise_for_response`）：401 凭据 / 403 状态 /
        404 节点不存在 / 409 冲突 / 429 限流 / 5xx 网络。**故意不带幂等键**：
        幂等键会在账本侧回放旧响应，导致过期报价永远不再登记（见 `quotes.py` 注释）。
        """
        response = self._call("POST", protocol.PATHS["quotes"], json_body=payload,
                              timeout=20)
        body = response.json()
        if not isinstance(body, dict) or not body.get("quote_id"):
            raise NetworkError("报价响应缺少 quote_id（契约不匹配）", code=50001)
        return body

    # ─────────────────────────────────────────────────────── 策略
    def policy(self, *, if_none_match: str | None = None) -> PolicyFetch:
        extra: dict[str, str] = {}
        if if_none_match:
            extra[protocol.IF_NONE_MATCH] = if_none_match
        response = self.http.request(
            "GET", self.url(protocol.PATHS["policy"]),
            headers=self._headers(extra=extra), timeout=15)
        if response.status == 304:
            return PolicyFetch(status=304, payload=None,
                              etag=response.headers.get("etag"), not_modified=True)
        if response.status >= 400:
            raise raise_for_response(response, what=protocol.PATHS["policy"])
        payload = response.json()
        return PolicyFetch(status=response.status,
                           payload=payload if isinstance(payload, dict) else None,
                           etag=response.headers.get("etag"), not_modified=False)

    # ─────────────────────────────────────────────────────── 出站长轮询通道（C10c）
    def poll_channel(self, wait_s: int = facts.CHANNEL_POLL_WAIT_S) -> dict[str, Any] | None:
        """POST /api/v1/node/channel/poll 长轮询取 job。

        * 200 → 解析 job（JSON 对象；形状由 channel.parse_job 校验）；
        * 204 → 本轮没有 job，返回 None（调用方立即再 poll）；
        * >=400 → 抛错（401/403 由调用方判停，其余走退避）。

        超时按 ``wait_s + 10s`` 余量，避免服务端挂起时间略超就判网络失败。
        """
        response = self.http.request(
            "POST", self.url(facts.CHANNEL_POLL_PATH),
            headers=self._headers(), json_body={"wait_s": int(wait_s)},
            timeout=facts.CHANNEL_POLL_TIMEOUT_S)
        if response.status == 204:
            return None
        if response.status >= 400:
            raise raise_for_response(response, what=facts.CHANNEL_POLL_PATH)
        payload = response.json()
        return payload if isinstance(payload, dict) else None

    def submit_channel_result(self, payload: dict[str, Any]) -> dict[str, Any]:
        """POST /api/v1/node/channel/result 回传执行结果（幂等键 = job_id）。

        返回 ``{"accepted": [...], "duplicate": bool}``；缺 accepted 视为契约不匹配。
        """
        job_id = str(payload.get("job_id") or "").strip()
        if not job_id:
            raise UsageError("通道结果缺少 job_id（无法幂等回传）")
        response = self._call("POST", facts.CHANNEL_RESULT_PATH, json_body=payload,
                              idempotency_key=job_id,
                              timeout=facts.CHANNEL_RESULT_TIMEOUT_S)
        body = response.json()
        if not isinstance(body, dict) or "accepted" not in body:
            raise NetworkError("通道结果响应缺少 accepted（契约不匹配）", code=50001)
        return body

    # ─────────────────────────────────────────────────────── 模型同步（M18b）
    def model_catalog(self, since: int | str | None = None) -> dict[str, Any]:
        """GET /api/v1/node/model-catalog 拉签名 bundle。

        * 带 ``since`` 时作为查询参数（服务端可回 304 / ``not_modified=true``）；
        * 200 → bundle JSON；304 → ``{"not_modified": True}``（调用方据此跳过应用）。

        返回值只做形状兜底，字段语义交给 ``model_sync.sync()`` 校验。
        """
        path = facts.MODEL_CATALOG_PATH
        if since is not None and str(since).strip() != "":
            path = path + "?since=" + _quote(str(since).strip())
        response = self.http.request(
            "GET", self.url(path), headers=self._headers(),
            timeout=facts.MODEL_SYNC_TIMEOUT_S)
        if response.status == 304:
            return {"not_modified": True, "version": since}
        if response.status >= 400:
            raise raise_for_response(response, what=facts.MODEL_CATALOG_PATH)
        payload = response.json()
        if not isinstance(payload, dict):
            raise NetworkError("模型目录响应不是 JSON 对象（契约不匹配）", code=50001)
        return payload

    def pricing_suggested(self) -> dict[str, Any]:
        """S3：`GET /api/v1/node/pricing/suggested`（414 同形；source/fallback_from 也在内）。

        只读；404（尚无已发布建议价）由调用方转成“空缓存”，不当作网络错误。
        """
        response = self._call("GET", facts.PRICING_SYNC_PATH,
                              timeout=float(facts.PRICING_SYNC_TIMEOUT_S))
        body = response.json()
        if not isinstance(body, dict) or not isinstance(body.get("models"), list):
            raise NetworkError("建议价响应缺少 models[]（契约不匹配）", code=50001)
        return body

    def submit_model_sync_state(self, payload: dict[str, Any]) -> dict[str, Any]:
        """POST /api/v1/node/model-sync/state 上报应用状态（只版本/漂移/错误类）。

        返回 ``{"accepted": bool, "server_version": ...}``；缺 accepted 视为契约不匹配。
        """
        response = self._call("POST", facts.MODEL_SYNC_STATE_PATH, json_body=payload,
                              timeout=facts.MODEL_SYNC_STATE_TIMEOUT_S)
        body = response.json()
        if not isinstance(body, dict) or "accepted" not in body:
            raise NetworkError("模型同步状态响应缺少 accepted（契约不匹配）", code=50001)
        return body

    # ─────────────────────────────────────────────────────── 站内信（C16）
    def list_node_notifications(self, since: str | None = None, limit: int = 50,
                                category: str | None = None) -> dict[str, Any]:
        """GET /api/v1/node/notifications 拉站内信（游标分页）。

        返回原始 JSON 对象（``items`` / ``notifications`` / ``data`` 任一都认，由调用方归一）；
        缺列表字段时按空列表处理，避免把「无消息」当错误。
        """
        count = max(1, min(int(limit), facts.NOTIFICATIONS_MAX_LIMIT))
        query = ["limit=" + str(count)]
        if since:
            query.append("since=" + _quote(str(since)))
        if category:
            query.append("category=" + _quote(str(category)))
        path = facts.NOTIFICATIONS_PATH + "?" + "&".join(query)
        response = self._call("GET", path, timeout=facts.NOTIFICATIONS_SYNC_TIMEOUT_S)
        payload = response.json()
        return payload if isinstance(payload, dict) else {"items": []}

    def node_notification_unread_count(self) -> dict[str, Any]:
        """GET /api/v1/node/notifications/unread_count 服务端未读数（spec 口径，G4）。"""
        response = self._call("GET", facts.NOTIFICATIONS_UNREAD_PATH,
                              timeout=facts.NOTIFICATIONS_ACTION_TIMEOUT_S)
        payload = response.json()
        return payload if isinstance(payload, dict) else {}

    def read_node_notification(self, notification_id: str) -> dict[str, Any]:
        """POST /api/v1/node/notifications/{id}/read（服务端幂等）。"""
        return self._notification_action(notification_id, "read")

    def ack_node_notification(self, notification_id: str) -> dict[str, Any]:
        """POST /api/v1/node/notifications/{id}/ack（服务端幂等）。"""
        return self._notification_action(notification_id, "ack")

    def _notification_action(self, notification_id: str, action: str) -> dict[str, Any]:
        key = str(notification_id or "").strip()
        if not key:
            raise UsageError("通知 id 不能为空")
        if action not in facts.NOTIFICATIONS_ACTIONS:
            raise UsageError("未知通知动作：" + str(action))
        path = facts.NOTIFICATIONS_PATH + "/" + _quote(key) + "/" + action
        response = self._call("POST", path, json_body={},
                              timeout=facts.NOTIFICATIONS_ACTION_TIMEOUT_S)
        payload = response.json()
        return payload if isinstance(payload, dict) else {}

    # ─────────────────────────────────────────────────────── 收据（M05）
    def submit_receipts(self, receipts: list[dict[str, Any]], *,
                        idempotency_key: str) -> dict[str, Any]:
        response = self._call("POST", protocol.PATHS["receipts"],
                              json_body={"receipts": receipts},
                              idempotency_key=idempotency_key, timeout=25)
        body = response.json()
        if not isinstance(body, dict) or "accepted" not in body:
            raise NetworkError("收据批量响应缺少 accepted（契约不匹配）", code=50001)
        return body


def raise_for_response(response: HttpResponse, *, what: str) -> DjbError:
    """错误信封 -> 本模块异常（只按 type/code/reason；不解析文案）。"""
    status = int(response.status)
    code = response.error_code()
    reason = None
    payload = response.json()
    if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
        value = payload["error"].get("reason")
        reason = value if isinstance(value, str) else None
    message = response.error_message() or ("请求失败（HTTP " + str(status) + "）")
    if reason:
        message = first_line(message) + " [reason=" + reason + "]"
    retry_after_header = response.headers.get("retry-after")
    retry_after = None
    if retry_after_header:
        try:
            retry_after = int(retry_after_header)
        except ValueError:
            retry_after = None
    # 未映射状态的兜底：5xx 按「内部错误(500) / 依赖不可用(502-504)」分流，
    # 不再一律 50001（那会把内部错误误报成「依赖不可用」）
    default_codes = {400: 40001, 401: 40101, 403: 40305, 404: 40401,
                     409: 40919, 413: 40013, 426: 42601, 429: 42901,
                     500: 50000, 502: 50001, 503: 50001, 504: 50001}
    code = code if code not in (None, 0) else default_codes.get(status, 50000)
    details = {"status": status, "what": what}
    # 40305（节点状态不允许该动作）把「节点当前状态」平铺在 error.state
    # （云 app/supply/router.py::_fail ← NodeStateForbidden(state=...)）。
    # 只搬运服务端已经给了的字段：没给就不加，兜底文案保持原样。
    if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
        raw_state = payload["error"].get("state")
        if isinstance(raw_state, str) and raw_state.strip():
            details["state"] = raw_state.strip()
        # 40903（指纹冲突）把已占用节点的 node_id 平铺在 error.node_id，供界面定位
        raw_node = payload["error"].get("node_id")
        if isinstance(raw_node, str) and raw_node.strip():
            details["node_id"] = raw_node.strip()
    if status == 401:
        return AuthError(message, code=code, details=details, reason=reason)
    if status == 403:
        return ForbiddenError(message, code=code, details=details, reason=reason)
    if status == 409:
        return ConflictError(message, code=code, details=details, reason=reason)
    if status == 426:
        return VerifyError(message, code=code, details=details, reason=reason)
    if status == 429:
        return RateLimitError(message, code=code, details=details, reason=reason,
                              retry_after=retry_after)
    if status >= 500:
        return NetworkError(message, code=code, details=details, reason=reason)
    return UsageError(message, code=code, details=details, reason=reason)


def _quote(value: str) -> str:
    from urllib.parse import quote
    return quote(str(value), safe="")
