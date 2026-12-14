# SPDX-License-Identifier: Apache-2.0
"""C10c · 出站长轮询通道：开关门控、204 空转、job 执行与字段映射、错误映射、退避、
停止语义、幂等回传、日志脱敏、daemon 线程起停。

全部本机回环 / 注入替身，不联网、不 sleep（退避用注入 sleep 记录器）。
"""
from __future__ import annotations

import json
import logging
import threading
import time

import pytest

from djb_node import facts, logging_setup
from djb_node.api import NodeApi
from djb_node.channel import ChannelClient, channel_enabled, parse_job
from djb_node.config import ClientConfig
from djb_node.daemon import Daemon
from djb_node.errors import AuthError, ForbiddenError, NetworkError
from djb_node.httpclient import HttpClient, HttpResponse
from djb_node.util import utcnow
from tests.mock_channel import DEFAULT_COMPLETION, MockChannel

LOCAL_TOKEN = "t" * 40
SECRET_TEXT = "机密正文ZZ1234"          # 断言：正文与令牌都不进日志
MESSAGES = [{"role": "user", "content": SECRET_TEXT}]
JOB = {"job_id": "job-1", "node_id": "node-1", "timeout_s": 30,
       "requests": {"model": "mock-model", "messages": MESSAGES,
                    "max_tokens": 16, "temperature": 0.3, "stop": ["\n\n"]}}

# spec 1.2.9 NodeChannelResultRequest：客户端只发这些键（多余会被丢弃/40001）
WIRE_COMPLETED = {"job_id", "status", "content", "finish_reason", "tokens_in",
                  "tokens_out", "usage_source", "latency_ms"}
WIRE_FAILED = {"job_id", "status", "error_code", "error_class", "latency_ms"}
LEGACY_FIELDS = {"succeeded", "node_id", "usage", "duration_ms", "completed_at"}


# ─────────────────────────────────────────────────────────── 夹具 / 替身
class Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.items: list[dict] = []

    def emit(self, record: logging.LogRecord) -> None:
        fields = getattr(record, "fields", None) or {}
        merged = {"event": getattr(record, "event", record.getMessage())}
        merged.update(fields)
        self.items.append(merged)


@pytest.fixture
def events():
    logger = logging_setup.get_logger()
    handler = Capture()
    previous = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    yield handler.items
    logger.removeHandler(handler)
    logger.setLevel(previous)


class FakeApi:
    """平台 API 替身：脚本化 poll（None=204 / dict=job / 异常），记录 submit。"""

    def __init__(self, polls=None, *, submit_fail_times: int = 0,
                 duplicate: bool = False) -> None:
        self.polls = list(polls or [])
        self.poll_calls: list[int] = []
        self.submits: list[dict] = []
        self.submit_fail_times = submit_fail_times
        self.duplicate = duplicate
        self.stop_event: threading.Event | None = None
        self.stop_after: int | None = None

    def poll_channel(self, wait_s: int = facts.CHANNEL_POLL_WAIT_S):
        if (self.stop_event is not None and self.stop_after is not None
                and len(self.poll_calls) >= self.stop_after):
            self.stop_event.set()
            return None
        self.poll_calls.append(wait_s)
        if not self.polls:
            return None
        item = self.polls.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    def submit_channel_result(self, payload):
        self.submits.append(payload)
        if self.submit_fail_times > 0:
            self.submit_fail_times -= 1
            raise NetworkError("mock submit failure", code=50903)
        return {"accepted": [] if self.duplicate else [payload["job_id"]],
                "duplicate": bool(self.duplicate)}


class FakeChat:
    """本机镜像调用替身：记录 (body, timeout)，返回可配 HttpResponse。"""

    def __init__(self, payload=None, *, status: int = 200, error=None) -> None:
        self.payload = payload if payload is not None else dict(DEFAULT_COMPLETION)
        self.status = status
        self.error = error
        self.calls: list[dict] = []

    def __call__(self, body, timeout):
        self.calls.append({"body": body, "timeout": timeout})
        if self.error is not None:
            raise self.error
        return HttpResponse(status=self.status, headers={},
                            body=json.dumps(self.payload, ensure_ascii=False).encode(),
                            url="local", elapsed_ms=3)


@pytest.fixture
def channel_mock():
    server = MockChannel().start()
    yield server
    server.stop()


def _client(paths, credentials, *, api=None, chat_call=None, config=None,
            port: int = 18999, sleep=None, clock=None) -> ChannelClient:
    credentials.set_node("node-1", "ck_" + "test_channel_key_0123456789abcdef")
    config = config or ClientConfig(gateway_url="http://127.0.0.1:1",
                                    mirror_port=port,
                                    extra={facts.CHANNEL_FLAG: True})
    return ChannelClient(paths, config, credentials, port=port, local_token=LOCAL_TOKEN,
                         api=api, chat_call=chat_call or FakeChat(),
                         now=clock, sleep=sleep)


def _run(client, api, *, stop_after: int, timeout: float = 5.0) -> threading.Event:
    """跑 run() 并在第 stop_after 次 poll 时置停止位（不真 sleep）。"""
    stop = threading.Event()
    api.stop_event = stop
    api.stop_after = stop_after
    thread = threading.Thread(target=client.run, args=(stop,), daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), "通道 run() 未在超时内退出"
    return stop


# ─────────────────────────────────────────────────────────── 开关
def test_flag_default_on_with_three_fields_and_kill_switch():
    """P4：默认**开**（否则云端派单必然 150 s 超时，E2E-04），但仍是真开关。"""
    assert channel_enabled(None) is False              # 没有配置 = 没有通道
    assert channel_enabled(ClientConfig()) is True      # 发布默认值本身就是开
    spec = facts.FEATURE_FLAGS[facts.CHANNEL_FLAG]
    assert spec["default"] is True
    assert spec["owner"] == "client-seat"
    assert spec["expire_at"] == "2027-06-30"
    assert "停长轮询" in str(spec["rollback_rule"])
    assert spec.get("description")
    assert "desc" not in spec
    off = ClientConfig(extra={"feature_flags": {facts.CHANNEL_FLAG: False}})
    assert channel_enabled(off) is False                # kill switch 生效


def test_server_requirement_turns_channel_on_but_never_overrides_kill_switch():
    """P4 落点 B：心跳 "channel_required" 让老配置也开通道；本地显式关闭仍然优先。"""
    # 老配置（0.2.3 口径：显式写 false）→ 服务端要求也**不能**把它打开
    off = ClientConfig(extra={"feature_flags": {facts.CHANNEL_FLAG: False}})
    assert channel_enabled(off, required=True) is False
    # 没写过这个键（升上来的老库 / 全新安装）→ 服务端要求即开
    assert channel_enabled(ClientConfig(), required=True) is True
    # 显式写 true 时 required 不改变结论
    on = ClientConfig(extra={"feature_flags": {facts.CHANNEL_FLAG: True}})
    assert channel_enabled(on, required=False) is True
    assert channel_enabled(on, required=True) is True


# ─────────────────────────────────────────────────────────── poll 循环
def test_204_keeps_polling_without_submit(paths, credentials):
    api = FakeApi([None, None])
    client = _client(paths, credentials, api=api)
    _run(client, api, stop_after=2)
    assert api.poll_calls == [facts.CHANNEL_POLL_WAIT_S] * 2
    assert api.submits == []


def test_stop_event_already_set_exits_without_polling(paths, credentials):
    api = FakeApi()
    client = _client(paths, credentials, api=api)
    stop = threading.Event()
    stop.set()
    client.run(stop)
    assert api.poll_calls == []


def test_poll_401_stops_channel(paths, credentials, events):
    api = FakeApi([AuthError("凭据失效", code=40101)])
    client = _client(paths, credentials, api=api)
    _run(client, api, stop_after=5)          # 只要退出得比 5 次早即可
    assert len(api.poll_calls) == 1          # 401 不再 poll
    assert [item["event"] for item in events].count("channel.auth_failed") == 1
    assert [item["event"] for item in events].count("channel.poll_failed") == 0


def test_poll_403_stops_channel(paths, credentials, events):
    api = FakeApi([ForbiddenError("被冻结", code=40305)])
    client = _client(paths, credentials, api=api)
    _run(client, api, stop_after=5)
    assert len(api.poll_calls) == 1
    failed = [item for item in events if item["event"] == "channel.auth_failed"]
    assert failed and failed[0]["code"] == 40305


def test_poll_401_retries_with_rotated_api_key(paths, credentials, events):
    class RotatingApi:
        client_key = "ck_old_0123456789abcdef"

        def __init__(self) -> None:
            self.poll_calls: list[str] = []
            self.submits: list[dict] = []
            self.stop_event: threading.Event | None = None

        def poll_channel(self, wait_s: int = facts.CHANNEL_POLL_WAIT_S):
            self.poll_calls.append(self.client_key)
            if len(self.poll_calls) == 1:
                self.client_key = "ck_new_0123456789abcdef"
                raise AuthError("旧 key 在途 401", code=40101)
            assert self.stop_event is not None
            self.stop_event.set()
            return None

        def submit_channel_result(self, payload):
            self.submits.append(payload)
            return {"accepted": [payload["job_id"]], "duplicate": False}

    api = RotatingApi()
    client = _client(paths, credentials, api=api)
    stop = threading.Event()
    api.stop_event = stop
    thread = threading.Thread(target=client.run, args=(stop,), daemon=True)
    thread.start()
    thread.join(5)
    assert not thread.is_alive()
    assert api.poll_calls == ["ck_old_0123456789abcdef", "ck_new_0123456789abcdef"]
    assert [e["event"] for e in events].count("channel.auth_failed") == 0
    assert [e["event"] for e in events].count("channel.auth_retry") == 1


def test_poll_401_uses_rotated_credential_store_key(paths, credentials, events):
    class RotatingCredsApi:
        client_key = "ck_old_0123456789abcdef"

        def __init__(self, creds) -> None:
            self.credential_store = creds
            self.poll_calls: list[str] = []
            self.stop_event: threading.Event | None = None

        def poll_channel(self, wait_s: int = facts.CHANNEL_POLL_WAIT_S):
            self.poll_calls.append(self.client_key)
            if len(self.poll_calls) == 1:
                self.credential_store.set_node("node-1", "ck_new_0123456789abcdef")
                raise AuthError("旧 key 在途 401", code=40101)
            assert self.stop_event is not None
            self.stop_event.set()
            return None

        def submit_channel_result(self, payload):
            return {"accepted": [payload["job_id"]], "duplicate": False}

    api = RotatingCredsApi(credentials)
    client = _client(paths, credentials, api=api)
    stop = threading.Event()
    api.stop_event = stop
    thread = threading.Thread(target=client.run, args=(stop,), daemon=True)
    thread.start()
    thread.join(5)
    assert not thread.is_alive()
    assert api.poll_calls == ["ck_old_0123456789abcdef", "ck_new_0123456789abcdef"]
    assert api.client_key == "ck_new_0123456789abcdef"


def test_polled_job_discarded_when_stop_event_set(paths, credentials, events):
    class StopOnPollApi:
        client_key = "ck_0123456789abcdef"

        def __init__(self) -> None:
            self.stop_event: threading.Event | None = None
            self.submits: list[dict] = []

        def poll_channel(self, wait_s: int = facts.CHANNEL_POLL_WAIT_S):
            assert self.stop_event is not None
            self.stop_event.set()
            return dict(JOB)

        def submit_channel_result(self, payload):
            self.submits.append(payload)
            return {"accepted": [payload["job_id"]], "duplicate": False}

    api = StopOnPollApi()
    chat = FakeChat()
    client = _client(paths, credentials, api=api, chat_call=chat)
    stop = threading.Event()
    api.stop_event = stop
    client.run(stop)
    assert chat.calls == []
    assert api.submits == []
    assert [e["event"] for e in events].count("channel.job_discarded") == 1
    assert [e["event"] for e in events].count("channel.job_received") == 0


def test_poll_401_records_failed_key_for_watchdog(paths, credentials, events):
    class FixedKeyApi:
        def __init__(self, key: str) -> None:
            self.client_key = key

        def poll_channel(self, wait_s: int = facts.CHANNEL_POLL_WAIT_S):
            raise AuthError("凭据失效", code=40101)

        def submit_channel_result(self, payload):
            return {"accepted": [payload["job_id"]], "duplicate": False}

    client = _client(paths, credentials, api=FixedKeyApi("placeholder"))
    key = credentials.client_key()
    assert key
    client.api = FixedKeyApi(key)
    client.run(threading.Event())
    assert client.auth_failed_key() == key
    assert [e["event"] for e in events].count("channel.auth_failed") == 1


def test_poll_errors_backoff_1_5_30(paths, credentials, events):
    delays: list[float] = []
    api = FakeApi([NetworkError("net", code=50903)] * 4)
    client = _client(paths, credentials, api=api, sleep=delays.append)
    _run(client, api, stop_after=4)
    assert delays == [1.0, 5.0, 30.0, 30.0]
    assert len(api.poll_calls) == 4
    assert [item["event"] for item in events].count("channel.poll_failed") == 4


# ─────────────────────────────────────────────────────────── job 执行 / 映射
def test_job_success_maps_contract_fields(paths, credentials, clock, events):
    api = FakeApi([JOB])
    chat = FakeChat()
    client = _client(paths, credentials, api=api, chat_call=chat, clock=clock)
    _run(client, api, stop_after=1)
    assert len(chat.calls) == 1
    body = chat.calls[0]["body"]
    assert body["model"] == "mock-model"
    assert body["messages"] == MESSAGES
    assert body["max_tokens"] == 16 and body["temperature"] == 0.3
    assert body["stop"] == ["\n\n"] and body["stream"] is False
    assert len(api.submits) == 1
    result = api.submits[0]
    # 契约口径：status=completed + tokens_in/out + usage_source，无 succeeded/node_id/usage 嵌套
    assert result["job_id"] == "job-1"
    assert result["status"] == "completed"
    assert result["content"] == "你好"
    assert result["finish_reason"] == "stop"
    assert result["tokens_in"] == 7 and result["tokens_out"] == 2
    assert result["usage_source"] == "actual"
    assert isinstance(result["latency_ms"], int) and result["latency_ms"] >= 0
    assert set(result) == WIRE_COMPLETED
    assert not (set(result) & LEGACY_FIELDS)
    assert client.snapshot()["jobs_done"] == 1

def test_job_body_only_whitelisted_fields(paths, credentials):
    job = json.loads(json.dumps(JOB))
    job["requests"].update({"foo": "bar", "stream": True, "extra_hint": {"x": 1}})
    job["requests"]["messages"] = MESSAGES
    api = FakeApi([job])
    chat = FakeChat()
    client = _client(paths, credentials, api=api, chat_call=chat)
    _run(client, api, stop_after=1)
    body = chat.calls[0]["body"]
    assert "foo" not in body and "extra_hint" not in body
    assert body["stream"] is False
    assert set(body) <= {"model", "messages", "max_tokens", "temperature", "stop", "stream"}


def test_local_4xx_maps_to_failed_with_error_code(paths, credentials):
    api = FakeApi([JOB])
    chat = FakeChat(status=402)
    client = _client(paths, credentials, api=api, chat_call=chat)
    _run(client, api, stop_after=1)
    result = api.submits[0]
    assert result["status"] == "failed"
    assert result["error_code"] == "40201"          # 字符串，不是整数
    assert result["error_class"] == "quota_exceeded"
    assert set(result) == WIRE_FAILED
    assert not (set(result) & LEGACY_FIELDS)
    assert "content" not in result

def test_local_5xx_maps_to_upstream_error(paths, credentials):
    api = FakeApi([JOB])
    client = _client(paths, credentials, api=api, chat_call=FakeChat(status=500))
    _run(client, api, stop_after=1)
    result = api.submits[0]
    assert result["status"] == "failed"
    assert result["error_code"] == "50903"
    assert result["error_class"] == "upstream_error"

def test_local_timeout_maps_to_504(paths, credentials):
    api = FakeApi([JOB])
    error = NetworkError("local timeout", code=50902, reason="timeout")
    client = _client(paths, credentials, api=api,
                     chat_call=FakeChat(error=error))
    _run(client, api, stop_after=1)
    result = api.submits[0]
    assert result["status"] == "failed"
    assert result["error_code"] == "50902"
    assert result["error_class"] == "upstream_timeout"

def test_invalid_job_submits_failed_without_chat(paths, credentials):
    api = FakeApi([{"job_id": "job-bad"}])          # 缺 request/requests
    chat = FakeChat()
    client = _client(paths, credentials, api=api, chat_call=chat)
    _run(client, api, stop_after=1)
    assert chat.calls == []
    assert api.submits[0]["job_id"] == "job-bad"
    assert api.submits[0]["status"] == "failed"
    assert api.submits[0]["error_code"] == "40001"
    assert api.submits[0]["error_class"] == "invalid_job"

def test_job_timeout_clamped_to_upper_and_lower_bounds(paths, credentials):
    huge = json.loads(json.dumps(JOB))
    huge["job_id"] = "job-huge"
    huge["timeout_s"] = 99999
    tiny = json.loads(json.dumps(JOB))
    tiny["job_id"] = "job-tiny"
    tiny["timeout_s"] = 0.2
    api = FakeApi([huge, tiny])
    chat = FakeChat()
    client = _client(paths, credentials, api=api, chat_call=chat)
    _run(client, api, stop_after=2)
    assert chat.calls[0]["timeout"] == facts.CHANNEL_JOB_TIMEOUT_MAX_S
    assert chat.calls[1]["timeout"] == facts.CHANNEL_JOB_TIMEOUT_MIN_S
    assert parse_job(huge).timeout_s == facts.CHANNEL_JOB_TIMEOUT_MAX_S


# ─────────────────────────────────────────────────────────── 回传（幂等）
def test_submit_retries_once_with_same_idempotency(paths, credentials, events):
    api = FakeApi([JOB], submit_fail_times=1)
    client = _client(paths, credentials, api=api, sleep=lambda seconds: None)
    _run(client, api, stop_after=1)
    assert len(api.submits) == 2
    assert {item["job_id"] for item in api.submits} == {"job-1"}
    submitted = [item for item in events if item["event"] == "channel.result_submitted"]
    assert len(submitted) == 1 and submitted[0]["duplicate"] is False


def test_submit_duplicate_is_reported(paths, credentials, events):
    api = FakeApi([JOB], duplicate=True)
    client = _client(paths, credentials, api=api)
    _run(client, api, stop_after=1)
    submitted = [item for item in events if item["event"] == "channel.result_submitted"]
    assert submitted and submitted[0]["duplicate"] is True


def test_submit_gives_up_after_attempts(paths, credentials, events):
    api = FakeApi([JOB], submit_fail_times=99)
    client = _client(paths, credentials, api=api, sleep=lambda seconds: None)
    _run(client, api, stop_after=1)
    assert len(api.submits) == facts.CHANNEL_RESULT_ATTEMPTS
    failed = [item for item in events if item["event"] == "channel.result_failed"]
    assert failed and failed[0]["attempts"] == facts.CHANNEL_RESULT_ATTEMPTS


# ─────────────────────────────────────────────────────────── 日志脱敏
def test_events_never_log_body_or_token(paths, credentials, events):
    api = FakeApi([JOB, JOB])
    client = _client(paths, credentials, api=api)
    _run(client, api, stop_after=2)
    dumped = json.dumps(events, ensure_ascii=False)
    assert SECRET_TEXT not in dumped
    assert LOCAL_TOKEN not in dumped
    keys = {key for item in events for key in item}
    assert not keys & {"messages", "content", "prompt", "token", "local_token"}
    received = [item for item in events if item["event"] == "channel.job_received"]
    assert received and received[0]["job_id"] == "job-1"
    assert received[0]["model"] == "mock-model"


# ─────────────────────────────────────────────────────────── api.py 层
class FakeHttp:
    """HttpClient 替身：记录 method/url/headers/body/timeout，返回脚本化响应。"""

    def __init__(self, response: HttpResponse) -> None:
        self.response = response
        self.calls: list[dict] = []

    def request(self, method, url, *, headers=None, json_body=None, body=None,
                timeout=None):
        self.calls.append({"method": method, "url": url, "headers": dict(headers or {}),
                           "json_body": json_body, "timeout": timeout})
        return self.response


def test_api_poll_channel_204_returns_none_and_sends_key():
    http = FakeHttp(HttpResponse(status=204, headers={}, body=b"", url="", elapsed_ms=1))
    api = NodeApi("https://gateway.test", client_key="ck_test_0123456789abcdef",
                  http=http)
    assert api.poll_channel(7) is None
    call = http.calls[0]
    assert call["url"].endswith(facts.CHANNEL_POLL_PATH)
    assert call["json_body"] == {"wait_s": 7}
    assert call["timeout"] == facts.CHANNEL_POLL_TIMEOUT_S
    from djb_node import protocol
    assert call["headers"][protocol.NODE_KEY_HEADER] == "ck_test_0123456789abcdef"
    assert call["headers"][protocol.PROTOCOL_HEADER] == facts.PROTOCOL_VERSION


def test_api_poll_channel_raises_on_401():
    body = json.dumps({"error": {"type": "authentication_error", "code": 40101,
                                 "message": "bad key", "request_id": "r"}}).encode()
    http = FakeHttp(HttpResponse(status=401, headers={}, body=body, url="", elapsed_ms=1))
    api = NodeApi("https://gateway.test", client_key="ck_test", http=http)
    with pytest.raises(AuthError):
        api.poll_channel(1)


def test_api_submit_channel_result_uses_job_id_as_idempotency_key():
    body = json.dumps({"accepted": ["job-1"], "duplicate": False}).encode()
    http = FakeHttp(HttpResponse(status=200, headers={}, body=body, url="", elapsed_ms=1))
    api = NodeApi("https://gateway.test", client_key="ck_test", http=http)
    result = api.submit_channel_result({"job_id": "job-1", "status": "completed"})
    assert result["accepted"] == ["job-1"]
    from djb_node import protocol
    call = http.calls[0]
    assert call["url"].endswith(facts.CHANNEL_RESULT_PATH)
    assert call["headers"][protocol.IDEMPOTENCY_HEADER] == "job-1"
    assert call["timeout"] == facts.CHANNEL_RESULT_TIMEOUT_S


# ─────────────────────────────────────────────────────────── 真实回环集成
def test_integration_poll_job_local_chat_and_submit(paths, credentials, channel_mock):
    credentials.set_node("node-1", "ck_" + "test_channel_key_0123456789abcdef")
    channel_mock.poll_script = [JOB]
    channel_mock.poll_default = None
    config = ClientConfig(gateway_url=channel_mock.base_url,
                          mirror_port=channel_mock.port,
                          extra={facts.CHANNEL_FLAG: True})
    client = ChannelClient(paths, config, credentials, port=channel_mock.port,
                           local_token=LOCAL_TOKEN,
                           http=HttpClient(timeout=5.0), now=utcnow, sleep=None)
    stop = threading.Event()
    thread = threading.Thread(target=client.run, args=(stop,), daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not channel_mock.results:
        time.sleep(0.02)
    stop.set()
    thread.join(5)
    assert channel_mock.results, "结果没有回传到平台端点"
    result = channel_mock.results[0]
    assert result["job_id"] == "job-1" and result["status"] == "completed"
    assert result["content"] == "你好"
    assert result["tokens_in"] == 7 and result["tokens_out"] == 2
    assert result["usage_source"] == "actual"
    assert set(result) <= WIRE_COMPLETED
    # 本机镜像调用带 Bearer 一次性令牌，body 里没有平台注入字段
    assert channel_mock.chat_auth[0] == "Bearer " + LOCAL_TOKEN
    assert channel_mock.chat_requests[0]["stream"] is False
    # 平台侧收到的头里带客户端密钥 + 幂等键
    from djb_node import protocol
    assert channel_mock.result_headers[0][protocol.IDEMPOTENCY_HEADER.lower()] == "job-1"
    assert channel_mock.poll_headers[0][protocol.NODE_KEY_HEADER.lower()].startswith("ck_")


# ─────────────────────────────────────────────────────────── daemon 线程起停
class StubChannel:
    """daemon 接线用替身：只等停止位，不真 poll。"""

    instances: list["StubChannel"] = []

    def __init__(self, paths, config, credentials, **kwargs) -> None:
        self.kwargs = kwargs
        self.stop_event: threading.Event | None = None
        StubChannel.instances.append(self)

    def snapshot(self):
        return {"state": "polling", "jobs_done": 0, "jobs_failed": 0,
                "last_job_id": None, "last_error": None}

    def run(self, stop_event):
        self.stop_event = stop_event
        stop_event.wait(30)


@pytest.fixture
def daemon_env(paths, store, credentials):
    from tests.test_daemon import _daemon
    from tests.mock_m02 import MockServer

    server = MockServer().start()
    yield paths, store, credentials, server, _daemon
    server.stop()


def test_daemon_starts_channel_thread_when_flag_enabled(daemon_env, monkeypatch):
    paths, store, credentials, mock, make_daemon = daemon_env
    from djb_node import daemon as daemon_module

    StubChannel.instances = []
    monkeypatch.setattr(daemon_module, "ChannelClient", StubChannel)
    config = ClientConfig(gateway_url=mock.base_url, mirror_port=1717,
                          extra={facts.CHANNEL_FLAG: True})
    daemon = make_daemon(paths, store, credentials, mock, config=config)
    daemon.start()
    thread = daemon._channel_thread
    try:
        assert len(StubChannel.instances) == 1
        stub = StubChannel.instances[0]
        assert stub.kwargs["local_token"] == "t" * 40
        assert stub.kwargs["port"] == daemon.server.port
        assert thread is not None and thread.is_alive()
        status = daemon.status()
        assert status["channel"]["enabled"] is True
        assert status["channel"]["running"] is True
        assert status["channel"]["port"] == daemon.server.port
        assert status["flags"][facts.CHANNEL_FLAG]["enabled"] is True
    finally:
        daemon.stop()
    assert thread is not None and not thread.is_alive()
    assert daemon._channel_thread is None
    assert daemon.status()["channel"]["running"] is False


def _stop_channel_thread(daemon) -> None:
    """把默认开启的通道线程收干净（用例里不 join 会不会影响下一条用例）。"""
    try:
        daemon._stop_channel()
    except Exception:                                  # pragma: no cover - 防御
        pass


def test_daemon_starts_channel_by_default(daemon_env, monkeypatch):
    """P4：发布默认配置下通道**起来**（修前这里是「默认不起」）。"""
    paths, store, credentials, mock, make_daemon = daemon_env
    from djb_node import daemon as daemon_module

    StubChannel.instances = []
    monkeypatch.setattr(daemon_module, "ChannelClient", StubChannel)
    daemon = make_daemon(paths, store, credentials, mock)
    daemon.start()
    try:
        assert len(StubChannel.instances) == 1
        assert daemon._channel is not None
        status = daemon.status()
        assert status["channel"]["enabled"] is True
        assert status["channel"]["wanted"] is True
        assert status["channel"]["required"] is False
        assert status["flags"][facts.CHANNEL_FLAG]["enabled"] is True
    finally:
        _stop_channel_thread(daemon)
        daemon.stop()


def test_daemon_has_no_channel_when_explicitly_disabled(daemon_env, monkeypatch):
    """Kill switch 仍然有效：显式写盘 false ⇒ 不建线程、不起通道（回滚路径）。"""
    paths, store, credentials, mock, make_daemon = daemon_env
    from djb_node import daemon as daemon_module

    StubChannel.instances = []
    monkeypatch.setattr(daemon_module, "ChannelClient", StubChannel)
    daemon = make_daemon(paths, store, credentials, mock)
    daemon.config.extra = {**dict(daemon.config.extra or {}),
                           "feature_flags": {facts.CHANNEL_FLAG: False}}
    daemon.start()
    try:
        assert StubChannel.instances == []
        assert daemon._channel is None and daemon._channel_thread is None
        status = daemon.status()
        assert status["channel"]["enabled"] is False
        assert status["channel"]["running"] is False
        assert status["channel"]["jobs_done"] == 0
        assert status["flags"][facts.CHANNEL_FLAG]["enabled"] is False
    finally:
        daemon.stop()


def test_daemon_status_exposes_channel_wait_and_state(daemon_env, monkeypatch):
    paths, store, credentials, mock, make_daemon = daemon_env
    from djb_node import daemon as daemon_module

    StubChannel.instances = []
    monkeypatch.setattr(daemon_module, "ChannelClient", StubChannel)
    config = ClientConfig(gateway_url=mock.base_url, mirror_port=1717,
                          extra={facts.CHANNEL_FLAG: True})
    daemon = make_daemon(paths, store, credentials, mock, config=config)
    daemon.start()
    try:
        channel = daemon.status()["channel"]
        assert channel["wait_s"] == facts.CHANNEL_POLL_WAIT_S
        assert channel["state"] in facts.CHANNEL_STATUS_KINDS
        assert channel["jobs_failed"] == 0
        assert channel["last_job_id"] is None
    finally:
        daemon.stop()


class _DeadOnceChannel:
    instances: list["_DeadOnceChannel"] = []

    def __init__(self, paths, config, credentials, **kwargs) -> None:
        self.kwargs = kwargs
        self.stop_event: threading.Event | None = None
        _DeadOnceChannel.instances.append(self)

    def snapshot(self):
        return {"state": "polling", "jobs_done": 0, "jobs_failed": 0,
                "last_job_id": None, "last_error": None}

    def run(self, stop_event):
        self.stop_event = stop_event
        if len(_DeadOnceChannel.instances) == 1:
            return
        stop_event.wait(30)


class _BlockingChannel:
    instances: list["_BlockingChannel"] = []

    def __init__(self, paths, config, credentials, **kwargs) -> None:
        self.config = config
        self.kwargs = kwargs
        self.stop_event: threading.Event | None = None
        self.release = threading.Event()
        _BlockingChannel.instances.append(self)

    def snapshot(self):
        return {"state": "polling", "jobs_done": 0, "jobs_failed": 0,
                "last_job_id": None, "last_error": None}

    def run(self, stop_event):
        self.stop_event = stop_event
        if len(_BlockingChannel.instances) == 1:
            self.release.wait(5)
        else:
            stop_event.wait(30)


class _AuthFailChannel:
    instances: list["_AuthFailChannel"] = []
    fail_key: str | None = None

    def __init__(self, paths, config, credentials, **kwargs) -> None:
        self.config = config
        self.api = kwargs.get("api")
        self.stop_event: threading.Event | None = None
        self._auth_failed_key: str | None = None
        _AuthFailChannel.instances.append(self)

    def snapshot(self):
        return {"state": "stopping", "jobs_done": 0, "jobs_failed": 0,
                "last_job_id": None, "last_error": "AuthError"}

    def auth_failed_key(self):
        return self._auth_failed_key

    def run(self, stop_event):
        self.stop_event = stop_event
        key = getattr(self.api, "client_key", None)
        if key == _AuthFailChannel.fail_key:
            self._auth_failed_key = key
            return
        stop_event.wait(30)


def test_daemon_tick_watchdog_restarts_dead_channel(daemon_env, monkeypatch):
    paths, store, credentials, mock, make_daemon = daemon_env
    from djb_node import daemon as daemon_module

    _DeadOnceChannel.instances = []
    monkeypatch.setattr(daemon_module, "ChannelClient", _DeadOnceChannel)
    daemon = make_daemon(paths, store, credentials, mock)
    daemon.start()
    first_thread = daemon._channel_thread
    assert first_thread is not None
    first_thread.join(2.0)
    try:
        assert not first_thread.is_alive()
        result = daemon.reload_config()
        assert result["ok"] is True and result["changed"] == []
        assert not first_thread.is_alive()          # 无变更 reload 本身不重启
        daemon.tick(daemon._now())                  # watchdog 在下一 tick 自愈
        assert len(_DeadOnceChannel.instances) == 2
        thread = daemon._channel_thread
        assert thread is not None and thread.is_alive()
    finally:
        daemon.stop()


def test_daemon_stop_timeout_keeps_single_channel_and_tick_recovers(
        daemon_env, monkeypatch):
    paths, store, credentials, mock, make_daemon = daemon_env
    from djb_node import daemon as daemon_module

    _BlockingChannel.instances = []
    monkeypatch.setattr(daemon_module, "ChannelClient", _BlockingChannel)
    monkeypatch.setattr(facts, "CHANNEL_STOP_JOIN_S", 0.02)
    daemon = make_daemon(paths, store, credentials, mock)
    daemon.start()
    first = _BlockingChannel.instances[0]
    first_thread = daemon._channel_thread
    assert first_thread is not None and first_thread.is_alive()
    try:
        started = time.monotonic()
        daemon._stop_channel()
        assert time.monotonic() - started < 0.5
        assert first_thread.is_alive()
        assert daemon._channel_thread is first_thread     # 保留旧引用，不置 None
        daemon._start_channel()
        assert len(_BlockingChannel.instances) == 1       # 旧线程退出前不双启
        first.release.set()
        first_thread.join(2.0)
        assert not first_thread.is_alive()
        daemon.tick(daemon._now())
        assert len(_BlockingChannel.instances) == 2
        assert daemon._channel_thread is not None and daemon._channel_thread.is_alive()
    finally:
        first.release.set()
        daemon.stop()


def test_watchdog_without_client_key_does_not_start_or_retry(
        daemon_env, clock, monkeypatch, events):
    paths, store, credentials, mock, make_daemon = daemon_env
    from djb_node import daemon as daemon_module

    StubChannel.instances = []
    monkeypatch.setattr(daemon_module, "ChannelClient", StubChannel)
    config = ClientConfig(gateway_url=mock.base_url, mirror_port=1717,
                          extra={facts.CHANNEL_FLAG: True,
                                 facts.PROBE_FLAG_PERIODIC: False})
    daemon = make_daemon(paths, store, credentials, mock, config=config,
                         clock=clock)
    monkeypatch.setattr(daemon, "_register", lambda: False)
    monkeypatch.setattr(daemon, "_heartbeat", lambda *a, **k: None)
    monkeypatch.setattr(daemon, "_fetch_policy", lambda *a, **k: None)
    monkeypatch.setattr(daemon, "_flush_receipts", lambda *a, **k: None)
    daemon._started = True
    try:
        assert not credentials.client_key()
        daemon._start_channel()
        for _ in range(5):
            clock.advance(1)
            daemon.tick(clock())
        assert StubChannel.instances == []
        assert daemon._channel_thread is None
        assert [e["event"] for e in events].count("channel.thread_started") == 0
    finally:
        daemon._stop_channel()


def test_watchdog_backs_off_same_key_auth_failure_and_recovers_on_rotation(
        daemon_env, clock, monkeypatch, events):
    from tests.mock_m02 import CLIENT_KEY
    paths, store, credentials, mock, make_daemon = daemon_env
    from djb_node import daemon as daemon_module

    _AuthFailChannel.instances = []
    _AuthFailChannel.fail_key = CLIENT_KEY
    monkeypatch.setattr(daemon_module, "ChannelClient", _AuthFailChannel)
    config = ClientConfig(gateway_url=mock.base_url, mirror_port=1717,
                          extra={facts.CHANNEL_FLAG: True,
                                 facts.PROBE_FLAG_PERIODIC: False})
    daemon = make_daemon(paths, store, credentials, mock, config=config,
                         clock=clock)
    daemon.start()
    first_thread = daemon._channel_thread
    assert first_thread is not None
    first_thread.join(2.0)
    capture = Capture()
    logger = logging_setup.get_logger()
    logger.addHandler(capture)
    try:
        assert len(_AuthFailChannel.instances) == 1
        assert not first_thread.is_alive()
        monkeypatch.setattr(daemon, "_heartbeat", lambda *a, **k: None)
        monkeypatch.setattr(daemon, "_fetch_policy", lambda *a, **k: None)
        monkeypatch.setattr(daemon, "_flush_receipts", lambda *a, **k: None)
        for _ in range(5):
            clock.advance(1)
            daemon.tick(clock())
        assert len(_AuthFailChannel.instances) == 1
        assert [e["event"] for e in capture.items].count(
            "channel.watchdog_backoff") == 1
        clock.advance(30)
        daemon.tick(clock())
        assert len(_AuthFailChannel.instances) == 2
        second_thread = daemon._channel_thread
        assert second_thread is not None
        second_thread.join(2.0)
        assert not second_thread.is_alive()
        clock.advance(1)
        daemon.tick(clock())
        assert len(_AuthFailChannel.instances) == 2
        assert [e["event"] for e in capture.items].count(
            "channel.watchdog_backoff") == 2
        rotated = "ck_" + "rotated_watchdog_key_0123456789"
        credentials.set_node("node-1", rotated)
        clock.advance(1)
        daemon.tick(clock())
        assert len(_AuthFailChannel.instances) == 3
        assert _AuthFailChannel.instances[2].api.client_key == rotated
        assert daemon._channel_thread is not None and daemon._channel_thread.is_alive()
        assert [e["event"] for e in capture.items].count(
            "channel.watchdog_backoff") == 2
    finally:
        logger.removeHandler(capture)
        daemon.stop()


# ─────────────────────────────────────────────────────────── wire 契约（C10a 1.2.9）
def _completed_result(paths, credentials, chat) -> dict:
    api = FakeApi([JOB])
    client = _client(paths, credentials, api=api, chat_call=chat)
    _run(client, api, stop_after=1)
    return api.submits[0]


def test_wire_completed_payload_is_json_and_matches_contract(paths, credentials):
    result = _completed_result(paths, credentials, FakeChat())
    wire = json.loads(json.dumps(result, ensure_ascii=False))   # 真发出去的样子
    assert set(wire) == WIRE_COMPLETED
    assert wire["status"] == "completed"
    assert wire["usage_source"] in ("actual", "estimated")
    assert isinstance(wire["tokens_in"], int) and isinstance(wire["tokens_out"], int)
    assert not (set(wire) & LEGACY_FIELDS)


# ───────────────────────────────────────────── P4 落点 B：心跳协商 channel_required
def test_heartbeat_channel_required_is_ignored_when_payload_is_not_bool(daemon_env,
                                                                      monkeypatch):
    """加性字段：缺字段 / 字符串 / null 一律忽略（老云端不发也不能改变行为）。"""
    paths, store, credentials, mock, make_daemon = daemon_env
    from djb_node import daemon as daemon_module

    monkeypatch.setattr(daemon_module, "ChannelClient", StubChannel)
    daemon = make_daemon(paths, store, credentials, mock)
    daemon.start()
    try:
        daemon._stop_channel()
        for payload in ({}, {"channel_required": None}, {"channel_required": "true"},
                        {"channel_required": 1}):
            daemon._apply_channel_required(payload, daemon._now())
            assert daemon._channel_required is False
        assert store.get_kv(facts.CHANNEL_REQUIRED_KV) is None
    finally:
        daemon.stop()


def test_heartbeat_channel_required_is_persisted_and_survives_restart(daemon_env,
                                                                     monkeypatch):
    """要求落盘到 store kv：重启后服务端的要求依然成立（否则又回到 E2E-04）。"""
    paths, store, credentials, mock, make_daemon = daemon_env
    from djb_node import daemon as daemon_module

    StubChannel.instances = []
    monkeypatch.setattr(daemon_module, "ChannelClient", StubChannel)
    daemon = make_daemon(paths, store, credentials, mock)
    daemon.start()
    try:
        daemon._apply_channel_required({"channel_required": True}, daemon._now())
        assert daemon._channel_required is True
        assert store.get_kv(facts.CHANNEL_REQUIRED_KV)["required"] is True
        assert daemon.status()["channel"]["required"] is True
        assert daemon.status()["channel"]["wanted"] is True
    finally:
        _stop_channel_thread(daemon)
        daemon.stop()
    # 新进程（= 重启）从 kv 读回要求，不需要再等一次心跳
    again = make_daemon(paths, store, credentials, mock)
    assert again._channel_required is True
    assert again._channel_wanted() is True


def test_heartbeat_channel_required_does_not_override_explicit_disable(daemon_env,
                                                                      monkeypatch):
    """Kill switch 优先：本地显式关闭时，服务端要求也不会把通道拉起来（回滚必须可靠）。"""
    paths, store, credentials, mock, make_daemon = daemon_env
    from djb_node import daemon as daemon_module

    StubChannel.instances = []
    monkeypatch.setattr(daemon_module, "ChannelClient", StubChannel)
    daemon = make_daemon(paths, store, credentials, mock)
    daemon.config.extra = {**dict(daemon.config.extra or {}),
                           "feature_flags": {facts.CHANNEL_FLAG: False}}
    daemon.start()
    try:
        assert StubChannel.instances == []
        daemon._apply_channel_required({"channel_required": True}, daemon._now())
        assert daemon._channel_required is True      # 要求本身记下来（如实上报）
        assert StubChannel.instances == []           # 但不覆盖本地关闭
        status = daemon.status()["channel"]
        assert status["required"] is True and status["wanted"] is False
    finally:
        daemon.stop()


def test_wire_failed_payload_matches_contract(paths, credentials):
    api = FakeApi([JOB])
    client = _client(paths, credentials, api=api, chat_call=FakeChat(status=429))
    _run(client, api, stop_after=1)
    wire = json.loads(json.dumps(api.submits[0], ensure_ascii=False))
    assert set(wire) == WIRE_FAILED
    assert wire["status"] == "failed"
    assert wire["error_code"] == "42901" and isinstance(wire["error_code"], str)
    assert not (set(wire) & LEGACY_FIELDS)
    assert "content" not in wire


def test_usage_absent_marks_estimated_without_null_tokens(paths, credentials):
    chat = FakeChat({"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]})
    result = _completed_result(paths, credentials, chat)
    assert result["usage_source"] == "estimated"
    # spec 里 tokens_in/out 是 integer：缺失时**不发**（发 null 会破坏类型），平台取到空值
    assert "tokens_in" not in result and "tokens_out" not in result
    assert set(result) == WIRE_COMPLETED - {"tokens_in", "tokens_out"}


def test_parse_job_accepts_envelope_request_and_flat_shapes():
    request_job = {"job": {"job_id": "j1", "kind": "chat.completions",
                           "request_id": "req-1", "lease_expires_at": "2026-10-24T00:05:00Z",
                           "request": {"model": "m1", "messages": MESSAGES,
                                       "max_tokens": 8, "timeout_s": 42}},
                   "server_time": "2026-10-24T00:00:00Z"}
    parsed = parse_job(request_job)
    assert parsed.job_id == "j1" and parsed.model == "m1"
    assert parsed.messages == MESSAGES and parsed.max_tokens == 8
    assert parsed.timeout_s == 42                        # request 内的 timeout_s 也认
    legacy = parse_job({"job_id": "j2", "requests": {"model": "m2", "messages": MESSAGES}})
    assert legacy.job_id == "j2" and legacy.model == "m2"
    flat = parse_job({"job_id": "j3", "kind": "chat.completions", "model": "m3",
                      "messages": MESSAGES, "timeout_s": 5,
                      "lease_expires_at": "2026-10-24T00:05:00Z"})
    assert flat is not None and flat.job_id == "j3" and flat.model == "m3"
    assert flat.timeout_s == 5
    assert not hasattr(flat, "lease_expires_at")          # 租约只属平台侧，客户端忽略


# ───────────────────────────────────── djb_effort → reasoning_effort（默认关；开关双端）
def test_djb_effort_parsed_and_whitelisted():
    job = parse_job({"job_id": "e1", "request": {"model": "m", "messages": MESSAGES,
                                                 "djb_effort": "low"}})
    assert job is not None and job.djb_effort == "low"
    # 非法值 / auto / 缺省 → None（不改前行为）
    for bad in ("auto", "ultra", "", None, 5):
        parsed = parse_job({"job_id": "e2", "request": {"model": "m", "messages": MESSAGES,
                                                        "djb_effort": bad}})
        assert parsed is not None and parsed.djb_effort is None, bad


def test_body_maps_effort_only_when_enabled():
    job = parse_job({"job_id": "e3", "request": {"model": "m", "messages": MESSAGES,
                                                 "djb_effort": "high"}})
    assert job is not None
    # 开关关：不出现 reasoning_effort（与改前逐字节一致）
    assert "reasoning_effort" not in job.body()
    assert "reasoning_effort" not in job.body(reasoning_effort_enabled=False)
    # 开关开：四档 1:1 映射
    assert job.body(reasoning_effort_enabled=True)["reasoning_effort"] == "high"
    # 没有 djb_effort 时开关开也不加字段
    plain = parse_job({"job_id": "e4", "request": {"model": "m", "messages": MESSAGES}})
    assert plain is not None
    assert "reasoning_effort" not in plain.body(reasoning_effort_enabled=True)


def test_djb_effort_not_in_whitelist_leak(paths, credentials):
    job = json.loads(json.dumps(JOB))
    job["requests"].update({"djb_effort": "medium"})
    job["requests"]["messages"] = MESSAGES
    api = FakeApi([job])
    chat = FakeChat()
    client = _client(paths, credentials, api=api, chat_call=chat)
    _run(client, api, stop_after=1)
    # 默认关：djb_effort 只进 ChannelJob，不进上游 body
    assert "djb_effort" not in chat.calls[0]["body"]
    assert "reasoning_effort" not in chat.calls[0]["body"]


# ─────────────────────────────────────────────────────────── 缓存 token（TOKENPLAN v1）
def test_cache_usage_normalises_openai_anthropic_deepseek():
    from djb_node.channel import _cache_from_usage

    assert _cache_from_usage({"prompt_tokens_details": {"cached_tokens": 800}},
                             1000) == (800, 200, 0)
    assert _cache_from_usage({"input_tokens": 1000, "cache_read_input_tokens": 500,
                              "cache_creation_input_tokens": 200}, 1000) == (500, 1000, 200)
    assert _cache_from_usage({"prompt_cache_hit_tokens": 300,
                              "prompt_cache_miss_tokens": 700}, 1000) == (300, 700, 0)
    assert _cache_from_usage({"prompt_tokens": 1000}, 1000) is None
