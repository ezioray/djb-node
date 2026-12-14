# SPDX-License-Identifier: Apache-2.0
"""本机状态库（SQLite；M15 §5：state.db / upstreams / receipts 本地，无服务端表）。

三条硬规则：

1. **PRAGMA user_version 只前进**：库版本高于本进程 -> 拒绝运行（降级安装拒绝），
   低于本进程 -> 前向迁移；不做逆向迁移。
2. **收据只存密封串**：receipts.sealed 是 crypto.seal 的结果；明文只在内存里，
   不落库、不落日志（INV-02 / §5 保留 ≤24 h）。
3. **凭据不进库**：client_key / 签名密钥只在 0600 文件（secure.py），库里只有
   credential_ref（本地引用名）。
"""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

from . import facts
from .errors import StoreDowngradeError, StoreNotInitializedError, UsageError
from . import plan_router
from .util import iso, new_install_id, new_request_id, parse_iso, sha256_hex, utcnow

SCHEMA_VERSION = 4

_PLAN_SCHEMA_SQL: tuple[str, ...] = (
    # v4：多 plan 组 + 组级共享预算（日/月 minor 上限，NULL = 不限）。
    # 金额一律 minor（USD x 100 整数，不用浮点）；unknown_usage_count 记录「上游没回
    # usage」的成功请求数（这类请求不记金额、不记 token，只计数，便于事后核对）。
    # spent_tokens_* / unknown_usage_count 是**给定列之外的纯增量列**（都有默认值）。
    """
    CREATE TABLE IF NOT EXISTS plan_groups (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL UNIQUE,
        budget_usd_minor_day INTEGER,
        budget_usd_minor_month INTEGER,
        spent_usd_minor_day INTEGER NOT NULL DEFAULT 0,
        spent_usd_minor_month INTEGER NOT NULL DEFAULT 0,
        day_key TEXT,
        month_key TEXT,
        priority INTEGER NOT NULL DEFAULT 100,
        enabled INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        spent_tokens_day INTEGER NOT NULL DEFAULT 0,
        spent_tokens_month INTEGER NOT NULL DEFAULT 0,
        unknown_usage_count INTEGER NOT NULL DEFAULT 0,
        allow_model_downgrade INTEGER NOT NULL DEFAULT 0,
        model_fallbacks TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS plan_group_members (
        group_id TEXT NOT NULL,
        upstream_id TEXT NOT NULL,
        priority INTEGER NOT NULL DEFAULT 100,
        weight INTEGER NOT NULL DEFAULT 1,
        enabled INTEGER NOT NULL DEFAULT 1,
        PRIMARY KEY (group_id, upstream_id)
    )
    """,
)

_UNSET: Any = object()
#: 公开别名：调用方（CLI）用 ``store.UNSET`` 表示「这个参数不改」
UNSET: Any = _UNSET
"""区分「参数没传」与「显式传 None（= 不限）」（预算设置用）。"""

#: v4 的纯增量列（老库缺列时补；已存在则跳过 —— 迁移幂等）
_PLAN_ADDED_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("plan_groups", "spent_tokens_day", "INTEGER NOT NULL DEFAULT 0"),
    ("plan_groups", "spent_tokens_month", "INTEGER NOT NULL DEFAULT 0"),
    ("plan_groups", "unknown_usage_count", "INTEGER NOT NULL DEFAULT 0"),
    ("plan_groups", "allow_model_downgrade", "INTEGER NOT NULL DEFAULT 0"),
    ("plan_groups", "model_fallbacks", "TEXT NOT NULL DEFAULT ''"),
)

_SCHEMA_SQL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS install (
        singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
        install_id_hash TEXT NOT NULL,
        version TEXT NOT NULL,
        channel TEXT NOT NULL,
        bucket INTEGER NOT NULL,
        os TEXT NOT NULL,
        arch TEXT NOT NULL,
        installed_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS profile (
        singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
        preset TEXT NOT NULL,
        daily_tokens INTEGER NOT NULL,
        weekly_tokens INTEGER NOT NULL,
        monthly_tokens INTEGER NOT NULL,
        concurrent INTEGER NOT NULL,
        schedule TEXT NOT NULL,
        default_tier TEXT NOT NULL,
        cpu_pct INTEGER NOT NULL,
        gpu_pct INTEGER NOT NULL,
        mem_pct INTEGER NOT NULL,
        yield_enabled INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS upstreams (
        id TEXT PRIMARY KEY,
        access_type TEXT NOT NULL,
        base_url TEXT NOT NULL,
        models TEXT NOT NULL,
        credential_ref TEXT,
        state TEXT NOT NULL,
        last_probe_at TEXT,
        protocol TEXT,
        upstream_kind TEXT,
        created_at TEXT NOT NULL,
        enabled INTEGER NOT NULL DEFAULT 1
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS policy (
        singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
        policy_version TEXT NOT NULL,
        protocol_version TEXT NOT NULL,
        digest TEXT NOT NULL,
        issued_at TEXT,
        expires_at TEXT,
        quotas TEXT NOT NULL,
        directives TEXT NOT NULL,
        settings TEXT NOT NULL,
        verify_state TEXT NOT NULL,
        fetched_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS announcements (
        seq INTEGER PRIMARY KEY,
        kind TEXT,
        access TEXT,
        model TEXT,
        max_qps REAL,
        ask_price TEXT,
        unit TEXT,
        resource_level TEXT,
        expires_at TEXT,
        raw TEXT NOT NULL,
        recorded_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS receipts (
        receipt_id TEXT PRIMARY KEY,
        sealed TEXT NOT NULL,
        buffered_at TEXT NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0,
        next_attempt_at TEXT,
        last_error TEXT,
        acked INTEGER NOT NULL DEFAULT 0
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS usage_windows (
        window_key TEXT NOT NULL,
        window_start TEXT NOT NULL,
        tokens INTEGER NOT NULL DEFAULT 0,
        requests INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (window_key, window_start)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS update_state (
        singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
        current_version TEXT,
        next_version TEXT,
        bucket INTEGER,
        rollback_to TEXT,
        verify_state TEXT,
        channel TEXT,
        checked_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS env_state (
        singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
        detected_at TEXT,
        authorized_at TEXT,
        plan TEXT,
        report TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS kv (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
) + _PLAN_SCHEMA_SQL


@dataclass
class InstallRecord:
    install_id_hash: str
    version: str
    channel: str
    bucket: int
    os: str
    arch: str
    installed_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "install_id_hash": self.install_id_hash,
            "version": self.version,
            "channel": self.channel,
            "bucket": self.bucket,
            "os": self.os,
            "arch": self.arch,
            "installed_at": self.installed_at,
        }


@dataclass
class ProfileRecord:
    preset: str = facts.DEFAULT_PRESET
    daily_tokens: int = facts.DEFAULT_DAILY_TOKENS
    weekly_tokens: int = 0          # 0 = 未启用（spec 只给 daily 默认值，见 README CR-M15-04）
    monthly_tokens: int = 0
    concurrent: int = facts.DEFAULT_CONCURRENT
    schedule: list[dict[str, Any]] = field(default_factory=list)
    default_tier: str = "realtime"
    cpu_pct: int = facts.DEFAULT_CPU_PCT
    gpu_pct: int = facts.DEFAULT_GPU_PCT
    mem_pct: int = facts.DEFAULT_MEM_PCT
    yield_enabled: bool = facts.DEFAULT_YIELD_ENABLED

    def to_dict(self) -> dict[str, Any]:
        return {
            "preset": self.preset,
            "limits": {
                "daily_tokens": self.daily_tokens,
                "weekly_tokens": self.weekly_tokens,
                "monthly_tokens": self.monthly_tokens,
                "concurrent": self.concurrent,
            },
            "schedule": list(self.schedule),
            "default_tier": self.default_tier,
            "resources": {"cpu_pct": self.cpu_pct, "gpu_pct": self.gpu_pct,
                          "mem_pct": self.mem_pct},
            "yield_enabled": bool(self.yield_enabled),
        }


@dataclass
class UpstreamRecord:
    id: str
    access_type: str
    base_url: str
    models: list[dict[str, Any]]
    credential_ref: str | None
    state: str
    last_probe_at: str | None
    protocol: str
    created_at: str
    enabled: bool
    upstream_kind: str | None = None        # M17 §4.1；NULL=未标注

    def model_ids(self) -> list[str]:
        return [str(item.get("id")) for item in self.models if item.get("id")]

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "access_type": self.access_type,
            "base_url": self.base_url,
            "models": list(self.models),
            "credential_ref": self.credential_ref,
            "state": self.state,
            "last_probe_at": self.last_probe_at,
            "protocol": self.protocol,
            # P2 顺手修（2026-11-06）：漏了这个字段 ⇒ `djb upstream list` 的 JSON 与
            # 文本都看不到 `third_party_relay`，中转站接进来"跟企业网关没区别"。
            # 只加字段（值可为 None），不重排、不改既有键。
            "upstream_kind": self.upstream_kind,
            "created_at": self.created_at,
            "enabled": bool(self.enabled),
        }


@dataclass
class PolicyRecord:
    policy_version: str
    protocol_version: str
    digest: str
    issued_at: str | None
    expires_at: str | None
    quotas: list[dict[str, Any]]
    directives: list[str]
    settings: dict[str, Any]
    verify_state: str
    fetched_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "policy_version": self.policy_version,
            "protocol_version": self.protocol_version,
            "digest": self.digest,
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
            "quotas": list(self.quotas),
            "directives": list(self.directives),
            "settings": dict(self.settings),
            "verify_state": self.verify_state,
            "fetched_at": self.fetched_at,
        }

    def is_fresh(self, now: datetime | None = None) -> bool:
        moment = now or utcnow()
        expiry = parse_iso(self.expires_at)
        if expiry is None:
            return False
        return moment < expiry

    def is_expired(self, now: datetime | None = None) -> bool:
        return not self.is_fresh(now)


@dataclass
class ReceiptRow:
    receipt_id: str
    sealed: str
    buffered_at: str
    attempts: int
    next_attempt_at: str | None
    last_error: str | None
    stale: bool = False
    #: 0.7.4：云端已受理（ack）后保留本地密封副本，供「校验收据」对账；
    #: 不计入 pending / 24h / 退避。旧 0.7.3 客户端忽略该增量列，可安全回滚。
    acked: bool = False


@dataclass
class UpdateRecord:
    current_version: str | None = None
    next_version: str | None = None
    bucket: int = 0
    rollback_to: str | None = None
    verify_state: str = "unchecked"
    channel: str = facts.DEFAULT_UPDATE_CHANNEL
    checked_at: str | None = None


class Store:
    def __init__(self, path: str, *, now=utcnow) -> None:
        self.path = os.path.abspath(path)
        self._now = now
        self._connection: sqlite3.Connection | None = None

    # ─────────────────────────────────────────────────────── 连接 / schema
    def connect(self) -> sqlite3.Connection:
        if self._connection is not None:
            return self._connection
        if not os.path.exists(self.path):
            raise StoreNotInitializedError("本机状态库不存在：先执行 djb init")
        # daemon 的主循环与 Unix 控制套接字线程共用一个 Store（同一文件、WAL），
        # 因此关掉 sqlite3 的线程归属检查；SQLite 本身按串行化模式编译。
        connection = sqlite3.connect(self.path, timeout=10.0, check_same_thread=False)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=5000")
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if version > SCHEMA_VERSION:
            connection.close()
            raise StoreDowngradeError(
                "本地状态库版本 " + str(version) + " 高于本客户端支持的 "
                + str(SCHEMA_VERSION) + "：拒绝降级运行（请升级客户端）")
        if version < SCHEMA_VERSION:
            with connection:
                if version < 1:
                    for statement in _SCHEMA_SQL:
                        connection.execute(statement)
                _apply_schema_upgrades(connection, version)
                connection.execute("PRAGMA user_version=" + str(SCHEMA_VERSION))
        else:
            # v4 内的纯增量列（0.7.4 收据 ack 保留）：不改 user_version，旧客户端可回滚。
            with connection:
                _apply_receipt_ack_upgrade(connection)
        self._connection = connection
        return connection

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    def __enter__(self) -> "Store":
        self.connect()
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        connection = self.connect()
        try:
            with connection:
                yield connection
        finally:
            pass

    # ─────────────────────────────────────────────────────── 初始化
    @classmethod
    def create(cls, path: str, *, version: str = facts.CLIENT_VERSION,
               channel: str = facts.DEFAULT_UPDATE_CHANNEL,
               os_name: str = facts.PLATFORM, arch: str | None = None,
               install_id: str | None = None, now=utcnow) -> "Store":
        """建库（幂等）：已存在直接打开并建缺失表。"""
        directory = os.path.dirname(os.path.abspath(path)) or "."
        os.makedirs(directory, mode=0o700, exist_ok=True)
        connection = sqlite3.connect(path, timeout=10.0, check_same_thread=False)
        try:
            connection.execute("PRAGMA journal_mode=WAL")
            version_before = int(connection.execute("PRAGMA user_version").fetchone()[0])
            if version_before > SCHEMA_VERSION:
                raise StoreDowngradeError(
                    "本地状态库版本高于本客户端：" + str(version_before) + " > "
                    + str(SCHEMA_VERSION))
            with connection:
                for statement in _SCHEMA_SQL:
                    connection.execute(statement)
                _apply_schema_upgrades(connection, version_before)
                connection.execute("PRAGMA user_version=" + str(SCHEMA_VERSION))
                exists = connection.execute(
                    "SELECT COUNT(*) FROM install").fetchone()[0]
                if not exists:
                    install_id = install_id or new_install_id()
                    bucket = bucket_for(install_id)
                    connection.execute(
                        "INSERT INTO install (singleton, install_id_hash, version, channel,"
                        " bucket, os, arch, installed_at) VALUES (1,?,?,?,?,?,?,?)",
                        (sha256_hex(install_id), version, channel, bucket, os_name,
                         arch or _arch(), iso(now())))
                profile_exists = connection.execute(
                    "SELECT COUNT(*) FROM profile").fetchone()[0]
                if not profile_exists:
                    connection.execute(
                        "INSERT INTO profile (singleton, preset, daily_tokens, weekly_tokens,"
                        " monthly_tokens, concurrent, schedule, default_tier, cpu_pct, gpu_pct,"
                        " mem_pct, yield_enabled) VALUES (1,?,?,?,?,?,?,?,?,?,?,?)",
                        (facts.DEFAULT_PRESET, facts.DEFAULT_DAILY_TOKENS, 0, 0,
                         facts.DEFAULT_CONCURRENT, "[]", "realtime", facts.DEFAULT_CPU_PCT,
                         facts.DEFAULT_GPU_PCT, facts.DEFAULT_MEM_PCT, 1))
        finally:
            connection.close()
        try:
            os.chmod(path, 0o600)
        except OSError:                                        # pragma: no cover
            pass
        return cls(path, now=now)

    def is_initialized(self) -> bool:
        try:
            row = self.connect().execute("SELECT COUNT(*) FROM install").fetchone()
        except StoreNotInitializedError:
            return False
        return bool(row and row[0])

    # ─────────────────────────────────────────────────────── install
    def install(self) -> InstallRecord:
        row = self.connect().execute("SELECT * FROM install WHERE singleton = 1").fetchone()
        if row is None:
            raise StoreNotInitializedError("安装记录缺失：先执行 djb init")
        return InstallRecord(
            install_id_hash=row["install_id_hash"], version=row["version"],
            channel=row["channel"], bucket=int(row["bucket"]), os=row["os"],
            arch=row["arch"], installed_at=row["installed_at"])

    def update_install(self, **fields: Any) -> InstallRecord:
        allowed = {"version", "channel", "bucket", "os", "arch"}
        pairs = {key: value for key, value in fields.items() if key in allowed}
        if pairs:
            assignments = ", ".join(key + " = ?" for key in pairs)
            with self._conn() as connection:
                connection.execute("UPDATE install SET " + assignments + " WHERE singleton = 1",
                                   tuple(pairs.values()))
        return self.install()

    # ─────────────────────────────────────────────────────── profile
    def profile(self) -> ProfileRecord:
        row = self.connect().execute("SELECT * FROM profile WHERE singleton = 1").fetchone()
        if row is None:
            return ProfileRecord()
        try:
            schedule = json.loads(row["schedule"] or "[]")
        except ValueError:
            schedule = []
        if not isinstance(schedule, list):
            schedule = []
        return ProfileRecord(
            preset=row["preset"], daily_tokens=int(row["daily_tokens"]),
            weekly_tokens=int(row["weekly_tokens"]), monthly_tokens=int(row["monthly_tokens"]),
            concurrent=int(row["concurrent"]), schedule=schedule,
            default_tier=row["default_tier"], cpu_pct=int(row["cpu_pct"]),
            gpu_pct=int(row["gpu_pct"]), mem_pct=int(row["mem_pct"]),
            yield_enabled=bool(row["yield_enabled"]))

    def save_profile(self, profile: ProfileRecord) -> ProfileRecord:
        with self._conn() as connection:
            connection.execute(
                "INSERT INTO profile (singleton, preset, daily_tokens, weekly_tokens,"
                " monthly_tokens, concurrent, schedule, default_tier, cpu_pct, gpu_pct,"
                " mem_pct, yield_enabled) VALUES (1,?,?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(singleton) DO UPDATE SET preset=excluded.preset,"
                " daily_tokens=excluded.daily_tokens, weekly_tokens=excluded.weekly_tokens,"
                " monthly_tokens=excluded.monthly_tokens, concurrent=excluded.concurrent,"
                " schedule=excluded.schedule, default_tier=excluded.default_tier,"
                " cpu_pct=excluded.cpu_pct, gpu_pct=excluded.gpu_pct,"
                " mem_pct=excluded.mem_pct, yield_enabled=excluded.yield_enabled",
                (profile.preset, profile.daily_tokens, profile.weekly_tokens,
                 profile.monthly_tokens, profile.concurrent,
                 json.dumps(profile.schedule, ensure_ascii=False), profile.default_tier,
                 profile.cpu_pct, profile.gpu_pct, profile.mem_pct,
                 1 if profile.yield_enabled else 0))
        return self.profile()

    # ─────────────────────────────────────────────────────── upstreams
    def add_upstream(self, *, upstream_id: str, access_type: str, base_url: str,
                     models: list[dict[str, Any]], credential_ref: str | None,
                     protocol: str = facts.DEFAULT_UPSTREAM_PROTOCOL,
                     upstream_kind: str | None = None,
                     state: str = "declared", created_at: str | None = None) -> UpstreamRecord:
        moment = created_at or iso(self._now())
        with self._conn() as connection:
            connection.execute(
                "INSERT INTO upstreams (id, access_type, base_url, models, credential_ref,"
                " state, last_probe_at, protocol, upstream_kind, created_at, enabled)"
                " VALUES (?,?,?,?,?,?,NULL,?,?,?,1)",
                (upstream_id, access_type, base_url,
                 json.dumps(models, ensure_ascii=False), credential_ref, state, protocol,
                 upstream_kind, moment))
        return self.upstream(upstream_id)

    def upstream(self, upstream_id: str) -> UpstreamRecord:
        row = self.connect().execute(
            "SELECT * FROM upstreams WHERE id = ?", (upstream_id,)).fetchone()
        if row is None:
            from .errors import UsageError
            raise UsageError("上游不存在：" + upstream_id)
        return _row_to_upstream(row)

    def upstreams(self) -> list[UpstreamRecord]:
        rows = self.connect().execute(
            "SELECT * FROM upstreams ORDER BY created_at, id").fetchall()
        return [_row_to_upstream(row) for row in rows]

    def update_upstream(self, upstream_id: str, **fields: Any) -> UpstreamRecord:
        allowed = {"access_type", "base_url", "credential_ref", "state",
                   "last_probe_at", "protocol", "enabled"}
        pairs: dict[str, Any] = {}
        for key, value in fields.items():
            if key not in allowed:
                continue
            if key == "models":
                continue
            if key == "enabled":
                pairs[key] = 1 if value else 0
            else:
                pairs[key] = value
        if "models" in fields:
            pairs["models"] = json.dumps(fields["models"], ensure_ascii=False)
        if pairs:
            assignments = ", ".join(key + " = ?" for key in pairs)
            with self._conn() as connection:
                connection.execute(
                    "UPDATE upstreams SET " + assignments + " WHERE id = ?",
                    tuple(pairs.values()) + (upstream_id,))
        return self.upstream(upstream_id)

    def delete_upstream(self, upstream_id: str) -> bool:
        with self._conn() as connection:
            cursor = connection.execute("DELETE FROM upstreams WHERE id = ?", (upstream_id,))
        return bool(cursor.rowcount)

    def set_model_enabled(self, upstream_id: str, model_id: str, enabled: bool) -> UpstreamRecord:
        record = self.upstream(upstream_id)
        models = []
        found = False
        for item in record.models:
            item = dict(item)
            if str(item.get("id")) == model_id:
                item["enabled"] = bool(enabled)
                found = True
            models.append(item)
        if not found:
            from .errors import UsageError
            raise UsageError("模型不在该上游的清单里：" + model_id)
        return self.update_upstream(upstream_id, models=models)

    def set_model_price(self, upstream_id: str, model_id: str, min_price: str) -> UpstreamRecord:
        record = self.upstream(upstream_id)
        models = []
        found = False
        for item in record.models:
            item = dict(item)
            if str(item.get("id")) == model_id:
                item["min_price"] = str(min_price)
                item["min_price_unit"] = facts.DEFAULT_MIN_PRICE_UNIT
                found = True
            models.append(item)
        if not found:
            from .errors import UsageError
            raise UsageError("模型不在该上游的清单里：" + model_id)
        return self.update_upstream(upstream_id, models=models)

    # ─────────────────────────────────────────────────────── plan 组（schema v4）
    def plan_groups(self) -> list[dict[str, Any]]:
        """全部组（按 priority, name 升序）+ 组内成员（按 priority, upstream_id 升序）。

        形状直接就是 ``plan_router.pick_target`` 的入参；``spent_*`` / ``day_key`` /
        ``month_key`` 是**库里原样**的值：跨窗口的归零由路由侧 ``_window_spent``
        归一化、由 ``add_plan_spend`` 在写入侧落库。成员的 ``models`` 取所属上游当前
        启用的模型（逗号串，原样透传）。
        """
        connection = self.connect()
        rows = connection.execute(
            "SELECT * FROM plan_groups ORDER BY priority, name").fetchall()
        models = _upstream_models_map(connection)
        members: dict[str, list[dict[str, Any]]] = {}
        for row in connection.execute(
                "SELECT * FROM plan_group_members ORDER BY priority, upstream_id"):
            members.setdefault(str(row["group_id"]), []).append(
                _row_to_plan_member(row, models.get(str(row["upstream_id"]), "")))
        return [_row_to_plan_group(row, members.get(str(row["id"]), [])) for row in rows]

    def plan_group(self, name_or_id: str) -> dict[str, Any]:
        """按**名字或 id** 取组（CLI 的 --group 两种都接受）；不存在抛 UsageError。"""
        key = str(name_or_id or "").strip()
        if not key:
            raise UsageError("组名不能为空")
        connection = self.connect()
        row = connection.execute(
            "SELECT * FROM plan_groups WHERE name = ? OR id = ?", (key, key)).fetchone()
        if row is None:
            raise UsageError("plan 组不存在：" + key)
        models = _upstream_models_map(connection)
        members = [_row_to_plan_member(item, models.get(str(item["upstream_id"]), ""))
                   for item in connection.execute(
                       "SELECT * FROM plan_group_members WHERE group_id = ?"
                       " ORDER BY priority, upstream_id", (str(row["id"]),))]
        return _row_to_plan_group(row, members)

    def add_plan_group(self, *, name: str, budget_day_minor: int | None = None,
                       budget_month_minor: int | None = None,
                       priority: int = 100, enabled: bool = True,
                       allow_model_downgrade: bool = False,
                       model_fallbacks: Any = (),
                       now: datetime | None = None) -> dict[str, Any]:
        """建组（名字唯一）；金额一律 minor（整数），``None`` = 不限。"""
        moment = iso(now or self._now())
        clean = _validate_plan_name(name)
        identifier = "pg_" + new_request_id()
        with self._conn() as connection:
            try:
                connection.execute(
                    "INSERT INTO plan_groups (id, name, budget_usd_minor_day,"
                    " budget_usd_minor_month, spent_usd_minor_day, spent_usd_minor_month,"
                    " day_key, month_key, priority, enabled, created_at, updated_at,"
                    " allow_model_downgrade, model_fallbacks)"
                    " VALUES (?,?,?,?,0,0,NULL,NULL,?,?,?,?,?,?)",
                    (identifier, clean, _validate_optional_minor(budget_day_minor),
                     _validate_optional_minor(budget_month_minor),
                     _validate_priority(priority), 1 if enabled else 0, moment, moment,
                     1 if allow_model_downgrade else 0,
                     ",".join(_validate_model_list(model_fallbacks))))
            except sqlite3.IntegrityError:
                raise UsageError("plan 组已存在：" + clean)
        return self.plan_group(identifier)

    def set_plan_budget(self, name_or_id: str, *, day_minor: Any = _UNSET,
                        month_minor: Any = _UNSET,
                        allow_model_downgrade: Any = _UNSET,
                        model_fallbacks: Any = _UNSET,
                        now: datetime | None = None) -> dict[str, Any]:
        """设置日/月预算；不传的字段保持原值，显式传 ``None`` = 取消上限。"""
        group = self.plan_group(name_or_id)
        pairs: dict[str, Any] = {}
        if day_minor is not _UNSET:
            pairs["budget_usd_minor_day"] = _validate_optional_minor(day_minor)
        if month_minor is not _UNSET:
            pairs["budget_usd_minor_month"] = _validate_optional_minor(month_minor)
        if allow_model_downgrade is not _UNSET:
            pairs["allow_model_downgrade"] = 1 if allow_model_downgrade else 0
        if model_fallbacks is not _UNSET:
            pairs["model_fallbacks"] = ",".join(_validate_model_list(model_fallbacks))
        if not pairs:
            return group
        pairs["updated_at"] = iso(now or self._now())
        assignments = ", ".join(key + " = ?" for key in pairs)
        with self._conn() as connection:
            connection.execute("UPDATE plan_groups SET " + assignments + " WHERE id = ?",
                               tuple(pairs.values()) + (group["id"],))
        return self.plan_group(group["id"])

    def set_plan_group_enabled(self, name_or_id: str, enabled: bool, *,
                               now: datetime | None = None) -> dict[str, Any]:
        group = self.plan_group(name_or_id)
        with self._conn() as connection:
            connection.execute(
                "UPDATE plan_groups SET enabled = ?, updated_at = ? WHERE id = ?",
                (1 if enabled else 0, iso(now or self._now()), group["id"]))
        return self.plan_group(group["id"])

    def add_plan_group_member(self, name_or_id: str, *, upstream_id: str,
                              priority: int = 100, weight: int = 1,
                              enabled: bool = True,
                              now: datetime | None = None) -> dict[str, Any]:
        """加成员（同组同上游幂等 upsert：改 priority/weight/enabled）。"""
        group = self.plan_group(name_or_id)
        upstream = str(upstream_id or "").strip()
        if not upstream:
            raise UsageError("上游 id 不能为空")
        self.upstream(upstream)                        # 不存在直接抛 UsageError
        with self._conn() as connection:
            connection.execute(
                "INSERT INTO plan_group_members (group_id, upstream_id, priority, weight,"
                " enabled) VALUES (?,?,?,?,?) ON CONFLICT(group_id, upstream_id) DO UPDATE SET"
                " priority=excluded.priority, weight=excluded.weight,"
                " enabled=excluded.enabled",
                (group["id"], upstream, _validate_priority(priority),
                 _validate_weight(weight), 1 if enabled else 0))
            connection.execute("UPDATE plan_groups SET updated_at = ? WHERE id = ?",
                               (iso(now or self._now()), group["id"]))
        return self.plan_group(group["id"])

    def remove_plan_group_member(self, name_or_id: str, upstream_id: str, *,
                                 now: datetime | None = None) -> bool:
        group = self.plan_group(name_or_id)
        with self._conn() as connection:
            cursor = connection.execute(
                "DELETE FROM plan_group_members WHERE group_id = ? AND upstream_id = ?",
                (group["id"], str(upstream_id or "").strip()))
            connection.execute("UPDATE plan_groups SET updated_at = ? WHERE id = ?",
                               (iso(now or self._now()), group["id"]))
        return bool(cursor.rowcount)

    def remove_plan_group(self, name_or_id: str) -> bool:
        """删组（连同成员）；**不碰** upstreams / 凭据 / 用量窗口。"""
        group = self.plan_group(name_or_id)
        with self._conn() as connection:
            connection.execute("DELETE FROM plan_group_members WHERE group_id = ?",
                               (group["id"],))
            cursor = connection.execute("DELETE FROM plan_groups WHERE id = ?",
                                        (group["id"],))
        return bool(cursor.rowcount)

    def add_plan_spend(self, name_or_id: str, *, tokens: int | None,
                       cost_minor: int | None = None,
                       now: datetime | None = None) -> dict[str, Any]:
        """把一次**成功**请求的用量记到组预算上（单条 UPDATE，原子）。

        * ``tokens`` 为 ``None``：上游没回 usage → 只把 ``unknown_usage_count`` +1，
          不记金额、不记 token（任务单 C 的口径）；
        * ``cost_minor`` 为 ``None``：拿不到单价 → 只记 token，不记金额；
        * ``day_key`` / ``month_key`` 变了 → 对应窗口的 ``spent_*`` 先归零再累加
          （在同一句 SQL 里用 CASE 完成，不存在读-改-写竞态窗口）。
        """
        group = self.plan_group(name_or_id)
        moment = now or self._now()
        today = plan_router.day_key(moment)
        this_month = plan_router.month_key(moment)
        token_value = 0 if tokens is None else max(0, int(tokens))
        cost_value = 0 if cost_minor is None else max(0, int(cost_minor))
        unknown = 1 if tokens is None else 0
        with self._conn() as connection:
            connection.execute(
                "UPDATE plan_groups SET"
                " spent_usd_minor_day = (CASE WHEN day_key = :today"
                "   THEN spent_usd_minor_day ELSE 0 END) + :cost,"
                " spent_usd_minor_month = (CASE WHEN month_key = :month"
                "   THEN spent_usd_minor_month ELSE 0 END) + :cost,"
                " spent_tokens_day = (CASE WHEN day_key = :today"
                "   THEN spent_tokens_day ELSE 0 END) + :tokens,"
                " spent_tokens_month = (CASE WHEN month_key = :month"
                "   THEN spent_tokens_month ELSE 0 END) + :tokens,"
                " unknown_usage_count = unknown_usage_count + :unknown,"
                " day_key = :today, month_key = :month, updated_at = :now"
                " WHERE id = :id",
                {"today": today, "month": this_month, "cost": cost_value,
                 "tokens": token_value, "unknown": unknown,
                 "now": iso(moment), "id": group["id"]})
        return self.plan_group(group["id"])

    # ─────────────────────────────────────────────────────── policy
    def save_policy(self, record: PolicyRecord) -> PolicyRecord:
        with self._conn() as connection:
            connection.execute(
                "INSERT INTO policy (singleton, policy_version, protocol_version, digest,"
                " issued_at, expires_at, quotas, directives, settings, verify_state, fetched_at)"
                " VALUES (1,?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(singleton) DO UPDATE SET policy_version=excluded.policy_version,"
                " protocol_version=excluded.protocol_version, digest=excluded.digest,"
                " issued_at=excluded.issued_at, expires_at=excluded.expires_at,"
                " quotas=excluded.quotas, directives=excluded.directives,"
                " settings=excluded.settings, verify_state=excluded.verify_state,"
                " fetched_at=excluded.fetched_at",
                (record.policy_version, record.protocol_version, record.digest,
                 record.issued_at, record.expires_at,
                 json.dumps(record.quotas, ensure_ascii=False),
                 json.dumps(record.directives, ensure_ascii=False),
                 json.dumps(record.settings, ensure_ascii=False),
                 record.verify_state, record.fetched_at))
        return self.policy_or_raise()

    def policy(self) -> PolicyRecord | None:
        row = self.connect().execute(
            "SELECT * FROM policy WHERE singleton = 1").fetchone()
        return _row_to_policy(row) if row is not None else None

    def policy_or_raise(self) -> PolicyRecord:
        record = self.policy()
        if record is None:
            from .errors import PolicyError
            raise PolicyError("策略快照不存在：等待服务端下发（当前为保守模式）")
        return record

    def clear_policy(self) -> None:
        with self._conn() as connection:
            connection.execute("DELETE FROM policy WHERE singleton = 1")

    # ─────────────────────────────────────────────────────── announcements
    def record_announcement(self, seq: int, entry: dict[str, Any]) -> bool:
        """按 seq 幂等（重复心跳 / 重放不产生重复公告）。"""
        with self._conn() as connection:
            cursor = connection.execute(
                "INSERT OR IGNORE INTO announcements (seq, kind, access, model, max_qps,"
                " ask_price, unit, resource_level, expires_at, raw, recorded_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (int(seq), entry.get("kind"), entry.get("access"), entry.get("model"),
                 entry.get("max_qps"), entry.get("ask_price"), entry.get("unit"),
                 entry.get("resource_level"), entry.get("expires_at"),
                 json.dumps(entry, ensure_ascii=False), iso(self._now())))
        return bool(cursor.rowcount)

    def announcements(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = self.connect().execute(
            "SELECT * FROM announcements ORDER BY seq DESC LIMIT ?", (int(limit),)).fetchall()
        return [dict(row) for row in rows]

    # ─────────────────────────────────────────────────────── receipts
    def add_receipt(self, receipt_id: str, sealed: str, *, buffered_at: str | None = None,
                    attempts: int = 0, next_attempt_at: str | None = None) -> bool:
        with self._conn() as connection:
            cursor = connection.execute(
                "INSERT OR IGNORE INTO receipts (receipt_id, sealed, buffered_at, attempts,"
                " next_attempt_at, last_error) VALUES (?,?,?,?,?,NULL)",
                (receipt_id, sealed, buffered_at or iso(self._now()), int(attempts),
                 next_attempt_at))
        return bool(cursor.rowcount)

    def receipts(self, limit: int = 500) -> list[ReceiptRow]:
        rows = self.connect().execute(
            "SELECT * FROM receipts ORDER BY buffered_at, receipt_id LIMIT ?",
            (int(limit),)).fetchall()
        return [_row_to_receipt(row) for row in rows]

    def receipt(self, receipt_id: str) -> ReceiptRow | None:
        """按收据号直查（含已 ack 的本地副本；不依赖 ``limit`` 扫描窗口）。"""
        row = self.connect().execute(
            "SELECT * FROM receipts WHERE receipt_id = ?", (str(receipt_id),)).fetchone()
        return _row_to_receipt(row) if row is not None else None

    def recent_receipts(self, limit: int = 200) -> list[ReceiptRow]:
        """最近 ``limit`` 条本机收据（按 buffered_at 倒序，含已 ack 本地副本）。

        与 ``receipts()`` 的升序/旧行优先语义互补；供桌面最近收据与本地回退列表使用，
        避免保留 acked 行后旧行把新行挤出窗口。
        """
        rows = self.connect().execute(
            "SELECT * FROM receipts ORDER BY buffered_at DESC, receipt_id DESC LIMIT ?",
            (int(limit),)).fetchall()
        return [_row_to_receipt(row) for row in rows]

    def pending_receipts(self, now: datetime | None = None, limit: int = 500) -> list[ReceiptRow]:
        moment = iso(now or self._now())
        rows = self.connect().execute(
            "SELECT * FROM receipts WHERE acked = 0"
            " AND (next_attempt_at IS NULL OR next_attempt_at <= ?)"
            " ORDER BY buffered_at, receipt_id LIMIT ?", (moment, int(limit))).fetchall()
        return [_row_to_receipt(row) for row in rows]

    def delete_receipt(self, receipt_id: str) -> bool:
        with self._conn() as connection:
            cursor = connection.execute("DELETE FROM receipts WHERE receipt_id = ?",
                                        (receipt_id,))
        return bool(cursor.rowcount)

    def mark_receipt_retry(self, receipt_id: str, *, attempts: int,
                           next_attempt_at: str | None, last_error: str | None) -> None:
        with self._conn() as connection:
            connection.execute(
                "UPDATE receipts SET attempts = ?, next_attempt_at = ?, last_error = ?"
                " WHERE receipt_id = ? AND acked = 0",
                (int(attempts), next_attempt_at, (last_error or "")[:200], receipt_id))

    def ack_receipt(self, receipt_id: str) -> bool:
        """云端已受理：保留密文本地副本（供校验收据对账），移出待发缓冲。"""
        with self._conn() as connection:
            cursor = connection.execute(
                "UPDATE receipts SET acked = 1, next_attempt_at = NULL, last_error = NULL"
                " WHERE receipt_id = ? AND acked = 0", (receipt_id,))
        return bool(cursor.rowcount)

    def receipt_count(self, *, include_acked: bool = False) -> int:
        sql = ("SELECT COUNT(*) FROM receipts" if include_acked
               else "SELECT COUNT(*) FROM receipts WHERE acked = 0")
        return int(self.connect().execute(sql).fetchone()[0])

    def pending_receipt_count(self) -> int:
        return self.receipt_count(include_acked=False)

    def oldest_receipt_at(self) -> str | None:
        row = self.connect().execute(
            "SELECT MIN(buffered_at) FROM receipts WHERE acked = 0").fetchone()
        return row[0] if row and row[0] else None

    def stale_receipt_count(self) -> int:
        return int(self.connect().execute(
            "SELECT COUNT(*) FROM receipts WHERE stale = 1 AND acked = 0").fetchone()[0])

    def mark_receipts_stale(self, cutoff: datetime) -> list[str]:
        """超 24 h 的收据**不丢弃**，标 stale 并计入诊断（Lead 2026-10-24 裁决 CR-2）。"""
        limit = iso(cutoff)
        rows = self.connect().execute(
            "SELECT receipt_id FROM receipts WHERE buffered_at < ? AND stale = 0"
            " AND acked = 0",
            (limit,)).fetchall()
        ids = [str(row[0]) for row in rows]
        if ids:
            with self._conn() as connection:
                connection.executemany(
                    "UPDATE receipts SET stale = 1 WHERE receipt_id = ?",
                    [(item,) for item in ids])
        return ids

    def purge_receipts_older_than(self, cutoff: datetime) -> list[str]:
        """丢弃超期**未 ack** 收据（INV-07）；已 ack 的本地副本保留供对账（0.7.4）。"""
        limit = iso(cutoff)
        rows = self.connect().execute(
            "SELECT receipt_id FROM receipts WHERE buffered_at < ? AND acked = 0",
            (limit,)).fetchall()
        ids = [str(row[0]) for row in rows]
        if ids:
            with self._conn() as connection:
                connection.executemany("DELETE FROM receipts WHERE receipt_id = ?",
                                       [(item,) for item in ids])
        return ids

    def purge_acked_receipts(self, cutoff: datetime) -> list[str]:
        """清理超过保留期的**已 ack** 本地密文副本（只删 acked=1，不碰 pending/账本）。

        0.7.4 起 ack 不再删除本地副本；不设保留期会让 receipts 表无限增长，并拖慢
        本机校验/重试查询。保留期只影响本地可校验副本，云端收据列表不受影响。
        """
        limit = iso(cutoff)
        rows = self.connect().execute(
            "SELECT receipt_id FROM receipts WHERE buffered_at < ? AND acked = 1",
            (limit,)).fetchall()
        ids = [str(row[0]) for row in rows]
        if ids:
            with self._conn() as connection:
                connection.executemany("DELETE FROM receipts WHERE receipt_id = ?",
                                       [(item,) for item in ids])
        return ids

    # ─────────────────────────────────────────────────────── 用量窗口
    def add_usage(self, window_key: str, window_start: str, tokens: int,
                  requests: int = 1) -> None:
        with self._conn() as connection:
            connection.execute(
                "INSERT INTO usage_windows (window_key, window_start, tokens, requests)"
                " VALUES (?,?,?,?) ON CONFLICT(window_key, window_start) DO UPDATE SET"
                " tokens = tokens + excluded.tokens, requests = requests + excluded.requests",
                (window_key, window_start, int(tokens), int(requests)))

    def usage_total(self, window_key: str, *, since: str | None = None) -> int:
        if since:
            row = self.connect().execute(
                "SELECT COALESCE(SUM(tokens), 0) FROM usage_windows"
                " WHERE window_key = ? AND window_start >= ?", (window_key, since)).fetchone()
        else:
            row = self.connect().execute(
                "SELECT COALESCE(SUM(tokens), 0) FROM usage_windows WHERE window_key = ?",
                (window_key,)).fetchone()
        return int(row[0] or 0)

    def usage_window(self, window_key: str, window_start: str) -> tuple[int, int]:
        row = self.connect().execute(
            "SELECT tokens, requests FROM usage_windows WHERE window_key = ? AND window_start = ?",
            (window_key, window_start)).fetchone()
        if row is None:
            return 0, 0
        return int(row["tokens"]), int(row["requests"])

    def prune_usage(self, older_than: str) -> int:
        with self._conn() as connection:
            cursor = connection.execute(
                "DELETE FROM usage_windows WHERE window_start < ?", (older_than,))
        return int(cursor.rowcount or 0)

    # ─────────────────────────────────────────────────────── 更新状态
    def update_state(self) -> UpdateRecord:
        row = self.connect().execute(
            "SELECT * FROM update_state WHERE singleton = 1").fetchone()
        if row is None:
            return UpdateRecord()
        return UpdateRecord(
            current_version=row["current_version"], next_version=row["next_version"],
            bucket=int(row["bucket"] or 0), rollback_to=row["rollback_to"],
            verify_state=row["verify_state"] or "unchecked",
            channel=row["channel"] or facts.DEFAULT_UPDATE_CHANNEL,
            checked_at=row["checked_at"])

    def save_update_state(self, record: UpdateRecord) -> UpdateRecord:
        with self._conn() as connection:
            connection.execute(
                "INSERT INTO update_state (singleton, current_version, next_version, bucket,"
                " rollback_to, verify_state, channel, checked_at) VALUES (1,?,?,?,?,?,?,?)"
                " ON CONFLICT(singleton) DO UPDATE SET current_version=excluded.current_version,"
                " next_version=excluded.next_version, bucket=excluded.bucket,"
                " rollback_to=excluded.rollback_to, verify_state=excluded.verify_state,"
                " channel=excluded.channel, checked_at=excluded.checked_at",
                (record.current_version, record.next_version, int(record.bucket),
                 record.rollback_to, record.verify_state, record.channel, record.checked_at))
        return self.update_state()

    # ─────────────────────────────────────────────────────── 环境检测授权
    def env_state(self) -> dict[str, Any]:
        row = self.connect().execute(
            "SELECT * FROM env_state WHERE singleton = 1").fetchone()
        if row is None:
            return {}
        return {
            "detected_at": row["detected_at"],
            "authorized_at": row["authorized_at"],
            "plan": json.loads(row["plan"] or "[]"),
            "report": json.loads(row["report"] or "{}"),
        }

    def save_env_state(self, *, detected_at: str | None, authorized_at: str | None,
                       plan: list[dict[str, Any]], report: dict[str, Any]) -> None:
        with self._conn() as connection:
            connection.execute(
                "INSERT INTO env_state (singleton, detected_at, authorized_at, plan, report)"
                " VALUES (1,?,?,?,?) ON CONFLICT(singleton) DO UPDATE SET"
                " detected_at=excluded.detected_at, authorized_at=excluded.authorized_at,"
                " plan=excluded.plan, report=excluded.report",
                (detected_at, authorized_at,
                 json.dumps(plan, ensure_ascii=False), json.dumps(report, ensure_ascii=False)))

    # ─────────────────────────────────────────────────────── kv
    def get_kv(self, key: str, default: Any = None) -> Any:
        row = self.connect().execute(
            "SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        if row is None:
            return default
        try:
            return json.loads(row["value"])
        except ValueError:
            return default

    def set_kv(self, key: str, value: Any) -> None:
        with self._conn() as connection:
            connection.execute(
                "INSERT INTO kv (key, value) VALUES (?,?)"
                " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value, ensure_ascii=False)))

    def delete_kv(self, key: str) -> None:
        with self._conn() as connection:
            connection.execute("DELETE FROM kv WHERE key = ?", (key,))

    # ─────────────────────────────────────────────────────── 诊断
    def counts(self) -> dict[str, int]:
        connection = self.connect()
        return {
            "upstreams": int(connection.execute(
                "SELECT COUNT(*) FROM upstreams").fetchone()[0]),
            "receipts": int(connection.execute("SELECT COUNT(*) FROM receipts").fetchone()[0]),
            "announcements": int(connection.execute(
                "SELECT COUNT(*) FROM announcements").fetchone()[0]),
            "policy_snapshots": int(connection.execute(
                "SELECT COUNT(*) FROM policy").fetchone()[0]),
        }


def _validate_plan_name(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        raise UsageError("plan 组名不能为空")
    if len(text) > 64:
        raise UsageError("plan 组名太长（上限 64 字符）")
    if any(ch in text for ch in "\r\n\t\x00"):
        raise UsageError("plan 组名不能含控制字符")
    return text


def _validate_optional_minor(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise UsageError("预算金额必须是整数 minor（USD x 100）")
    if value < 0:
        raise UsageError("预算金额不能为负")
    return int(value)


def _validate_model_list(value: Any) -> list[str]:
    """降级链：逗号串或序列；去空、去重、保序。"""
    if value is None:
        return []
    items = value.split(",") if isinstance(value, str) else list(value)
    ordered: dict[str, None] = {}
    for item in items:
        text = str(item).strip()
        if not text:
            continue
        if len(text) > 200 or any(ch in text for ch in "\r\n\t\x00"):
            raise UsageError("模型名不合法：" + text[:32])
        ordered.setdefault(text, None)
    return list(ordered)


def _upstream_models_map(connection: sqlite3.Connection) -> dict[str, str]:
    """``upstream_id -> "m1,m2"``（只取启用的模型；解析失败按空处理）。"""
    mapping: dict[str, str] = {}
    for row in connection.execute("SELECT id, models FROM upstreams"):
        try:
            entries = json.loads(row["models"] or "[]")
        except (TypeError, ValueError):                       # pragma: no cover - 防御
            continue
        ids = [str(item.get("id")) for item in entries
               if isinstance(item, dict) and item.get("id")
               and item.get("enabled", True)]
        mapping[str(row["id"])] = ",".join(ids)
    return mapping


def _validate_priority(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise UsageError("priority 必须是整数")
    if value < 0 or value > 100000:
        raise UsageError("priority 超出范围（0–100000）")
    return int(value)


def _validate_weight(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise UsageError("weight 必须是整数")
    if value < 1 or value > 1000:
        raise UsageError("weight 超出范围（1–1000）")
    return int(value)


def _row_to_plan_member(row: sqlite3.Row, models: str = "") -> dict[str, Any]:
    """成员 -> ``plan_router`` 认的形状（``models`` 是逗号串，``""`` = 不支持任何模型）。"""
    return {"upstream_id": str(row["upstream_id"]), "models": models,
            "priority": int(row["priority"]), "weight": int(row["weight"]),
            "enabled": bool(row["enabled"])}


def _row_to_plan_group(row: sqlite3.Row, members: list[dict[str, Any]]) -> dict[str, Any]:
    """组 -> ``plan_router`` 认的 dict（比路由用到的字段多几个，供 CLI 显示）。"""
    keys = row.keys()

    def _column(name: str, fallback: Any) -> Any:
        return row[name] if name in keys else fallback

    fallbacks = str(_column("model_fallbacks", "") or "")
    return {
        "id": str(row["id"]), "name": str(row["name"]),
        "enabled": bool(row["enabled"]), "priority": int(row["priority"]),
        "budget_usd_minor_day": _column("budget_usd_minor_day", None),
        "budget_usd_minor_month": _column("budget_usd_minor_month", None),
        "spent_usd_minor_day": int(_column("spent_usd_minor_day", 0) or 0),
        "spent_usd_minor_month": int(_column("spent_usd_minor_month", 0) or 0),
        "day_key": _column("day_key", None), "month_key": _column("month_key", None),
        "spent_tokens_day": int(_column("spent_tokens_day", 0) or 0),
        "spent_tokens_month": int(_column("spent_tokens_month", 0) or 0),
        "unknown_usage_count": int(_column("unknown_usage_count", 0) or 0),
        "allow_model_downgrade": bool(_column("allow_model_downgrade", 0)),
        "model_fallbacks": [item.strip() for item in fallbacks.split(",") if item.strip()],
        "members": members,
    }


def _apply_schema_upgrades(connection: sqlite3.Connection, version: int) -> None:
    """schema 升级阶梯（v2 / v3 / v4）——**`connect()` 与 `create()` 共用这一份**。

    单独抽出来的原因（`D-NODE-STORE-CREATE`）：升级逻辑原来在两处各写一遍，v3 的
    ``upstreams.upstream_kind`` 只补在 `connect()` 里，`create()`（`djb init` 走这条）
    漏了却照样把 `user_version` 写成 4 ⇒ v2 及更老的库升完"版本是新的、列是旧的"，
    之后 `add_upstream()` 直接 `OperationalError: table upstreams has no column named
    upstream_kind`。要加新的升级步骤，**只改这里**，两条路径自动一致。

    幂等：每步都先 `_has_column` / `CREATE TABLE IF NOT EXISTS`，重复执行无副作用。
    """
    # 0.7.4 收据 ack 保留：纯增量列，独立于 user_version（v4 库打开时也补，旧客户端可回滚）。
    _apply_receipt_ack_upgrade(connection)
    if version < 3 and not _has_column(connection, "upstreams", "upstream_kind"):
        # v3：上游加类型标签（M17 §4.1 upstream_kind；NULL=未标注，旧行不回填）
        connection.execute("ALTER TABLE upstreams ADD COLUMN upstream_kind TEXT")
    if version < 2 and not _has_column(connection, "receipts", "stale"):
        # v2：收据增加 stale 标记（超 24 h 不丢弃，标 stale + 停接单，Lead 裁决 CR-2）
        connection.execute("ALTER TABLE receipts ADD COLUMN stale INTEGER"
                           " NOT NULL DEFAULT 0")
    if version < 4:
        # v4：多 plan 组（组内自动切换 + 组级共享预算）。只建新表 / 补增量列，
        # 不动任何老表、不回填老数据 —— 老库自动升，升完老数据照旧可用。
        _migrate_plan_schema(connection)


def _has_column(connection: sqlite3.Connection, table: str, column: str) -> bool:
    try:
        rows = connection.execute("PRAGMA table_info(" + table + ")").fetchall()
    except sqlite3.Error:                                  # pragma: no cover - 防御
        return False
    return any(str(row[1]) == column for row in rows)


def _apply_receipt_ack_upgrade(connection: sqlite3.Connection) -> None:
    """给 receipts 补 ``acked`` 列（幂等）：0.7.4 起 ack 不再删本地密文副本。

    不改 ``user_version``：旧 0.7.3 客户端 SELECT/INSERT 显式列名，忽略多出的列即可，
    升级后回滚旧版本不会触发拒绝降级。
    """
    info = connection.execute("PRAGMA table_info(receipts)").fetchall()
    if not info:                     # 极老/手工构造库可能还没 receipts 表：不凭空建
        return
    if not any(str(row[1]) == "acked" for row in info):
        connection.execute(
            "ALTER TABLE receipts ADD COLUMN acked INTEGER NOT NULL DEFAULT 0")


def _migrate_plan_schema(connection: sqlite3.Connection) -> None:
    """v3 → v4 迁移：只建 plan 组两张新表 + 补纯增量列（幂等，可重复执行）。

    不动任何老表结构、不回填、不删除：老库自动升，升完老数据照旧可读可用。
    """
    for statement in _PLAN_SCHEMA_SQL:
        connection.execute(statement)
    for table, column, ddl in _PLAN_ADDED_COLUMNS:
        if not _has_column(connection, table, column):
            connection.execute("ALTER TABLE " + table + " ADD COLUMN " + column + " " + ddl)


def bucket_for(install_id: str) -> int:
    """确定性分桶：sha256(install_id) 前 8 位十六进制 mod 100（0–99）。"""
    return int(sha256_hex(install_id)[:8], 16) % 100


def _row_to_upstream(row: sqlite3.Row) -> UpstreamRecord:
    try:
        models = json.loads(row["models"] or "[]")
    except ValueError:
        models = []
    if not isinstance(models, list):
        models = []
    return UpstreamRecord(
        id=row["id"], access_type=row["access_type"], base_url=row["base_url"],
        models=models, credential_ref=row["credential_ref"], state=row["state"],
        last_probe_at=row["last_probe_at"], protocol=row["protocol"] or "",
        created_at=row["created_at"], enabled=bool(row["enabled"]),
        upstream_kind=(row["upstream_kind"] if "upstream_kind" in row.keys() else None))


def _row_to_policy(row: sqlite3.Row) -> PolicyRecord:
    def _load(text: Any, fallback: Any) -> Any:
        try:
            value = json.loads(text or "")
        except ValueError:
            return fallback
        return value if isinstance(value, type(fallback)) else fallback

    return PolicyRecord(
        policy_version=row["policy_version"], protocol_version=row["protocol_version"],
        digest=row["digest"], issued_at=row["issued_at"], expires_at=row["expires_at"],
        quotas=_load(row["quotas"], []), directives=_load(row["directives"], []),
        settings=_load(row["settings"], {}), verify_state=row["verify_state"],
        fetched_at=row["fetched_at"])


def _row_to_receipt(row: sqlite3.Row) -> ReceiptRow:
    return ReceiptRow(receipt_id=row["receipt_id"], sealed=row["sealed"],
                      buffered_at=row["buffered_at"], attempts=int(row["attempts"]),
                      next_attempt_at=row["next_attempt_at"],
                      last_error=row["last_error"],
                      stale=bool(row["stale"]) if "stale" in row.keys() else False,
                      acked=bool(row["acked"]) if "acked" in row.keys() else False)


def _arch() -> str:
    import platform
    return platform.machine() or "unknown"


def utc_window_start(window_seconds: int, now: datetime | None = None) -> datetime:
    """按 window_seconds 对齐到 UTC 窗口起点（配额窗口唯一口径）。"""
    moment = (now or utcnow()).astimezone(timezone.utc)
    epoch = int(moment.timestamp())
    start = (epoch // int(window_seconds)) * int(window_seconds)
    return datetime.fromtimestamp(start, tz=timezone.utc)


def window_key(name: str, seconds: int) -> str:
    return str(name) + ":" + str(int(seconds))


def next_window_start(window_seconds: int, now: datetime | None = None) -> datetime:
    return utc_window_start(window_seconds, now) + timedelta(seconds=int(window_seconds))
