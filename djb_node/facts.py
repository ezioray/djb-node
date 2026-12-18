# SPDX-License-Identifier: Apache-2.0
"""M15 · 常量（唯一来源；业务代码不得再写字面量）。

口径来源：

* 03-facts §11（Owner M15）：阶段 / 自动更新分桶与观测窗 / A2 五字段 / 不做清单。
* M15 §8.1：client.* 配置键的默认值与范围（仅本地展示，不覆盖服务端 policy）。
* M15 §8.2：本模块常量（回环端点、心跳上限、缓冲 24 h、让路 10 s、资源上限、日志 7 天、
  支持矩阵、验收线）。
* 契约（版本见 `openapi.yaml` 的 `info.version`，本文件不写死）/ 04-api-contracts：
  协议版本、头名、错误码段、收据签名（CR-2 已裁决
  hmac-sha256 + 6 字段顺序 + 原样字符串）。
* M02 CR-6（已裁决）：A2 五字段以产品 §5.4.1 为准
  endpoint / model / credential_ref / concurrency_limit / receipt_sample。
"""

import os

# ─────────────────────────────────────────────────────────── 模块 / 版本
MODULE_ID = "M15"
#: 对外申报的客户端版本 = 包版本（单一事实来源）。
#: 修前这里硬编码 "0.1.0"，而 ``djb --version`` 打的是 ``__version__``=0.2.0：
#: 用户看到的版本、云端心跳里的版本、安装记录里的版本会各说各话（M10「版本如实」）。
def _package_version() -> str:
    try:
        from . import __version__ as version       # 包自身，不会循环导入
        return str(version)
    except Exception:                              # pragma: no cover - 极端打包场景
        return "0.0.0"


CLIENT_VERSION = _package_version()
PROTOCOL_VERSION = "1.0.0"
# 契约版本**不在本仓另立常量**：唯一来源 = spec/openapi.yaml 的 info.version。
# （本行原有一个手写的契约版本常量，与契约文档不一致且零引用；按"真源只能有一处"删除，不留备份值。）


def _detect_platform() -> str:
    """当前 OS 的平台标识（linux / darwin / windows / other）。

    M10 三端：原来这里硬编码 `"linux"`，导致 `update.select_artifact` /
    `store.update_install` 在 Windows / macOS 上按 linux 选包（更新永远「没有匹配的
    安装包」）。平台判定只读 `sys.platform` 等，不产生副作用；判定失败保持 linux
    （S1 行为不变）。
    """
    try:
        from .platform import get_platform
        return get_platform().os
    except Exception:                                    # pragma: no cover - 极端环境
        return "linux"


PLATFORM = _detect_platform()
USER_AGENT = "djb-node/" + CLIENT_VERSION + " (" + PLATFORM + ")"

# ─────────────────────────────────────────────────────────── 对外地址
#: 网页端控制台地址（唯一来源）：桌面 / 托盘 / CLI 的「绑定网页端」提示都取这里，
#: 不在各模板里散写；换域名只改这一处。
#:
#: 2026-11-06：默认从 **产品域名** 取（与 :data:`djb_node.bootstrap.DEFAULT_GATEWAY_URL` 同源），
#: 自建/预发用 ``DJB_WEB_CONSOLE`` 覆盖。此前默认指到 RC 域名 ``djb.aitokenmall.ai``，
#: 客户在生产包里点「打开网页端」会落到预发站。
WEB_CONSOLE_URL = (os.environ.get("DJB_WEB_CONSOLE") or "").strip() or "https://tkbank.ai"

#: 网页控制台的「账户安全」页路径（2FA / TOTP enroll 与 confirm 都在这一页）。
#: 客户端不代理 2FA 绑定，只能把客户**送到这一页**（repos/djb-web/app/routes/consumer.py 的
#: security 路由）；路径只在这里出现一次，改版时不用满仓找字符串。
WEB_CONSOLE_SECURITY_PATH = "/console/security"

#: 下载页路径（``no_artifact`` 必须给客户一条**能点**的路，而不是只说「暂无安装包」）。
UPDATE_DOWNLOAD_PATH = "/download"

# ─────────────────────────────────────────────────────────── 状态机（M15 §3 / §5.9）
DAEMON_STATES: tuple[str, ...] = ("stopped", "starting", "online", "paused", "error", "updating")
"""daemon 运行态（M15 §3 状态机的运行侧投影）。"""

LIFECYCLE_STATES: tuple[str, ...] = (
    "not_installed", "installed", "unbound", "bound", "online", "retired")
"""安装 / 绑定生命周期（M15 §3「未安装 → 已安装 → 未绑定 → 已上线」）。"""

PAUSE_REASONS: tuple[str, ...] = (
    "user_paused", "yield_paused", "resource_limited", "quota_exhausted", "schedule_paused",
    "unbound", "conservative", "receipt_backlog", "upstream_invalid", "credential_invalid",
    "account_pending", "account_frozen", "retired", "update_failed")
"""暂停原因（INV-01：任何「不在赚」的状态都必须给出原因 + 下一步）。"""

RUNTIME_STATE_MAP: dict[str, str] = {
    "online": "online",
    "paused:user_paused": "user_paused",
    "paused:yield_paused": "yield_paused",
    "paused:resource_limited": "yield_paused",
    "paused:quota_exhausted": "quota_exhausted",
    "paused:schedule_paused": "quota_exhausted",
    "paused:unbound": "unbound",
    "paused:conservative": "error",
    "paused:receipt_backlog": "error",
    "paused:upstream_invalid": "error",
    "paused:credential_invalid": "error",
    # 等审核 ≠ 被封：原因分开（account_pending），但上报的 runtime_state 保持 "error"，
    # 不改变服务端已习惯的取值（接口只加不改）；pending 节点本来就会被云端 403 拒绝心跳。
    "paused:account_pending": "error",
    "paused:account_frozen": "error",
    "paused:retired": "error",
    "paused:update_failed": "error",
    "error": "error",
    "starting": "unbound",
    "updating": "error",
    "stopped": "unbound",
}
"""心跳 runtime_state 的约定值（spec 1.2.0 heartbeat；未知值服务端忽略不报错）。"""

# 允许的状态迁移（M15 §3）。不在表内的迁移一律拒绝（不静默）。
STATE_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "stopped": ("starting",),
    "starting": ("online", "paused", "error", "stopped"),
    "online": ("paused", "error", "updating", "stopped"),
    "paused": ("paused", "online", "starting", "error", "stopped", "updating"),
    "error": ("starting", "paused", "stopped"),
    "updating": ("online", "paused", "error"),
}

# ─────────────────────────────────────────────────────────── 本机回环端点（M15 §8.2）
MIRROR_HOST = "127.0.0.1"
"""INV-03：只绑回环。UNSPECIFIED(0.0.0.0) 是禁止值，server.py 会拒绝。"""
MIRROR_PORT = 1717
FORBIDDEN_BIND_HOSTS: tuple[str, ...] = ("0.0.0.0", "", "::", "*", "0:0:0:0:0:0:0:0")
LOCAL_TOKEN_ENV = "DJB_LOCAL_TOKEN"
LOCAL_TOKEN_MIN_BYTES = 32
LOCAL_API_PREFIX = "/v1"
LOCAL_ERROR_CODES = {
    "unauthorized": 40101,      # M15 §4.1（本机令牌无效；码值待 spec 登记，见 CR-M15-07）
    "invalid_request": 40001,
    "quota_exceeded": 40201,
    "rate_limited": 42901,
    "no_upstream": 50901,
    "upstream_timeout": 50902,
    "upstream_error": 50903,
}

# ─────────────────────────────────────────────────────────── 心跳 / 缓冲 / 让路（§8.2）
HEARTBEAT_DEFAULT_S = 30
HEARTBEAT_MAX_S = 60
HEARTBEAT_MIN_S = 5              # 服务端限流：每节点 5 s 一次（M02 facts，客户端不得抢跑）
HEARTBEAT_FAIL_CONSERVATIVE_AFTER = 3
RECEIPT_BUFFER_MAX_AGE_S = 24 * 3600
RECEIPT_ACKED_RETENTION_DAYS = 7
"""已 ack 本地密文副本保留天数（0.7.4）：超期由 daemon 清理；云端收据不受影响。"""
RECEIPT_BATCH_MAX = 500          # spec ReceiptBatchRequest.maxItems
RECEIPT_BATCH_MIN = 1
YIELD_DRAIN_MAX_S = 10           # 让路在途让出 ≤10 s
DEFAULT_CPU_PCT = 40
DEFAULT_GPU_PCT = 70
DEFAULT_MEM_PCT = 70
RESOURCE_CAPS: dict[str, tuple[int, int, int]] = {
    # key: (默认, 最小, 最大)；用户可调，但不得越过 spec 上限
    "cpu_pct": (DEFAULT_CPU_PCT, 5, 100),
    "gpu_pct": (DEFAULT_GPU_PCT, 10, 100),
    "mem_pct": (DEFAULT_MEM_PCT, 10, 100),
}
LIMIT_DIFF_ALERT_PCT = 1.0       # 本地执行 / 平台记账差异 >1% 告警
ENV_CHECK_BUDGET_S = 10
FIRST_RUN_BUDGET_S = 180

# ─────────────────────────────────────────────────────────── client.* 默认值（§8.1）
PRESETS: tuple[str, ...] = ("省心", "均衡", "全力以赴")
# TODO(preset-effect): 目前**没有任何消费方**（定义 1 处、消费 0 处），且「省心=2」与
# `DEFAULT_CONCURRENT = 3` 本就不一致——切档不会改并发/让路。等 daemon 侧开票接上
# （RC15-039 #17 复核 M7/S12），在那之前界面不许宣称"切档会改算力"。
PRESET_CONCURRENCY: dict[str, int] = {"省心": 2, "均衡": 3, "全力以赴": 8}
DEFAULT_PRESET = "省心"
DEFAULT_DAILY_TOKENS = 500_000
DAILY_TOKENS_MIN = 10_000
DAILY_TOKENS_MAX = 100_000_000
DEFAULT_CONCURRENT = 3
CONCURRENT_MIN = 1
CONCURRENT_MAX = 64
DEFAULT_YIELD_ENABLED = True
DEFAULT_UPDATE_CHANNEL = "stable"
UPDATE_CHANNELS: tuple[str, ...] = ("stable", "beta", "internal")
"""`internal` = 内部机频道（0.3.5 起）：可见 wave 0 制品，且接受任一频道清单（超集）。"""
DEFAULT_LOG_LEVEL = "info"
LOG_LEVELS: tuple[str, ...] = ("info", "debug")
PORT_MIN = 1024
PORT_MAX = 65535

# ─────────────────────────────────────────────────────────── 日志（§8.2）
LOG_RETENTION_DAYS = 7
LOG_MAX_BYTES = 5 * 1024 * 1024
#: 单实例护栏：同一个 home 只允许一个 daemon（``0``/``off`` 关掉 = 回旧行为）。
#: 2026-11-19 客户现场：GUI 与手动 ``start`` 同时跑起两个 daemon，两边都去注册、
#: 互相把 client_key 转掉。默认**开**（关掉是排障用的逃生门）。
DAEMON_SINGLE_INSTANCE_ENV = "DJB_DAEMON_SINGLE_INSTANCE"


def single_instance_enabled(raw: str | None = None) -> bool:
    """是否启用「一个 home 一个 daemon」护栏（未设 = 启用）。"""
    import os as _os
    value = _os.environ.get(DAEMON_SINGLE_INSTANCE_ENV) if raw is None else raw
    return str(value or "").strip().lower() not in ("0", "off", "false", "no", "none")


LOG_FILE = "djb.log"

#: daemon 的重定向输出文件名（``djb start`` / bootstrap 自愈 / uninstall 三处必须同一个名字）
DAEMON_OUT_NAME = "daemon.out"


# ─────────────────────────────────────────────────────────── 重试（M15 §7）
RETRY_DELAYS_S: tuple[int, ...] = (1, 5, 30, 300, 1800)
RETRY_MAX_ATTEMPTS = 8
CONSECUTIVE_FAILURES_CONSERVATIVE = 3

# ─────────────────────────────────────────────────────────── 收据签名（M05 §8.2 / CR-2）
RECEIPT_SIGNATURE_ALG = "hmac-sha256"
RECEIPT_SIGNATURE_PREFIX = RECEIPT_SIGNATURE_ALG + ":"
RECEIPT_CANONICAL_FIELDS: tuple[str, ...] = (
    "receipt_id", "task_id", "access", "usage_amount", "usage_unit", "price_amount")
RECEIPT_CANONICAL_SEPARATOR = "\n"
RECEIPT_SIG_HEX_LEN = 64
RECEIPT_KEY_MIN_BYTES = 32

# ─────────────────────────────────────────────────────────── 上游接入（M15 §1 / §8.2）
ACCESS_TYPES: tuple[str, ...] = ("A1", "A2", "B")
A2_FIVE_FIELDS: tuple[str, ...] = (
    "endpoint", "model", "credential_ref", "concurrency_limit", "receipt_sample")
"""M02 CR-6 裁决：A2 五字段以产品 §5.4.1 为准。"""
A2_PROMPT_SECTIONS: tuple[str, ...] = ("目标", "约束", "输入", "输出", "验收")
"""03-facts §11：A2 prompt 模板五字段（目标 / 约束 / 输入 / 输出 / 验收）。"""
UPSTREAM_STATES: tuple[str, ...] = ("declared", "probing", "verified", "rejected",
                                    "pending_declare")
DEFAULT_UPSTREAM_PROTOCOL = "openai-chat"
#: RC14 I：协议二选一（客户端下拉；切换**不改**已填链接）
UPSTREAM_PROTOCOLS: tuple[str, ...] = ("openai-chat", "anthropic-messages")
"""上游对话协议（``upstream_protocols.py`` 的实现口径）；默认 ``openai-chat``。"""
UPSTREAM_PROTOCOL_LABELS: dict[str, str] = {
    "openai-chat": "OpenAI 兼容（/v1/chat/completions）",
    "anthropic-messages": "Anthropic（/v1/messages）",
}
DEFAULT_MIN_PRICE_UNIT = "usd_per_1m_tokens"
TOKEN_RELAY_KIND = "token_relay"

# ─────────────────────────────────────────────────────────── 更新（03-facts §11 / §8.2）
UPDATE_BUCKET_WAVES: tuple[int, ...] = (1, 10, 50, 100)
"""分桶灰度百分比，下标 = wave 序号（wave 1 → 1%，wave 4 → 100%）。

0.3.5 起按硬约束阶梯 `1/10/50/100`；0.3.4 及更早的客户端常量是 `(5, 25, 100)`，
因此**本次 0.3.4 → 0.3.5 升级实际仍只能 5/25/100**（旧代码不认新常量），新阶梯从下一次升级生效。
见 `reports/RM-20261113/B-PREP/10-GRAY-LADDER.md` §2C。
"""
UPDATE_BUCKET_INTERNAL_CHANNEL = "internal"
"""wave 0 = 内部档：**仅**该更新频道可见（`DJB_UPDATE_CHANNEL=internal` 的内部机）；
`stable` / `beta` 命中的结果是 `not_in_wave_0`，等于永不进入内部档。"""
UPDATE_BUCKET_OBSERVE_S = 24 * 3600
UPDATE_KEEP_VERSIONS = 2
UPDATE_SIGNATURE_PREFIX = "hmac-sha256:"
"""旧口径（对称 HMAC）。**只允许 test-only mock 分支使用**（见 `UPDATE_MOCK_FLAG`）。"""
UPDATE_SIGNATURE_ALG = "hmac-sha256"
UPDATE_ED25519_PREFIX = "ed25519:"
UPDATE_SIGNATURE_ALG_ED25519 = "ed25519"

# G10：更新链路的**信任锚是内置公钥**（私钥只在发布侧 / E2E 的
# `~/.djb/secrets/e2e/update-signing.key` 0600，客户端永远不持有）。
# 原来 `UpdateManager.signing_key()` 会在本地随机自生成一把 HMAC 密钥并自动使用——
# 那等于「客户端自己造信任锚」，任何拿到本机文件的人都能签出「合法」更新（审计 P1-3）。
#
# RC8（2026-11-10）起信任锚从「单钥」升级为**钥环 + 双钥过渡 + 吊销**：
#   * 唯一信任来源是 `UPDATE_KEYRING`（**只放公钥**；私钥只在离线签名机/KMS，
#     不入仓、不进对话、不进诊断包）；
#   * `state="primary"` = 当前生产锚；`state="transition"` = 旧锚，只在
#     `UPDATE_TRANSITION_UNTIL`（含当日）之前被接受，过期是硬失败（不静默降级）；
#   * 轮换收尾 / 泄露处置：把 key_id 加进 `UPDATE_REVOKED_KEY_IDS` 即吊销（优先于 state）；
#   * `UPDATE_KEY_ID` / `UPDATE_PUBLIC_KEY_HEX` / `UPDATE_PUBLIC_KEY_FINGERPRINT` 只是
#     primary 的扁平视图（status / 诊断 / 老调用方兼容），**不要在别处另立信任锚**。
UPDATE_KEYRING: tuple[dict[str, str], ...] = (
    {
        "key_id": "djb-prod-2026-11-20",
        "pubkey_hex": "7d008ca092ba0eb22881c59cf293465b208f53e0ca2543e715ddb965dc1349b8",
        "state": "primary",
        "note": "生产主锚（owner 离线签名机生成；私钥不离开签名机）。"
                "公钥已注入，release gate READY（ops/release/update_anchor.py）；"
                "签名只由离线签名机执行，仓库内无私钥。",
    },
    {
        "key_id": "djb-e2e-2026-11-02",
        "pubkey_hex": "cecc3a253872f8e60b630d57d94e96433aecdfb227d49b74605cc5925e0add73",
        "state": "transition",
        "note": "旧 E2E 锚：私钥在 NAS 上，按**已泄露**处理。**默认已吊销**（见 "
                "UPDATE_REVOKED_KEY_IDS）；仅在 owner 书面 + incident 备案的应急场景，"
                "才允许临时把 UPDATE_TRANSITION_OVERRIDE 打开并把 key_id 从吊销表移除。",
    },
)
UPDATE_TRANSITION_UNTIL = "2026-11-24"
"""transition 锚的**硬上限**（UTC，含当日）：即使 owner 应急覆盖也不得越过这一天。"""
UPDATE_REVOKED_KEY_IDS: tuple[str, ...] = ("djb-e2e-2026-11-02",)
"""已吊销 key_id（优先于 state）。

RC8 安全裁决（lead 2026-11-10 B9）：旧 E2E 私钥在 NAS（已泄露态），**默认立即吊销**，
不做静默过渡。存量客户端的自动更新本来就被 dl 502 / 无签名阻断，手动安装包是主路径；
吊销后旧钥签的清单一律拒装（fail-closed，不会装坏包）。
"""
UPDATE_TRANSITION_OVERRIDE = False
"""**仅应急**：True 时允许已吊销的 transition 锚在 UPDATE_TRANSITION_UNTIL 之前临时可用。

开启条件（缺一不可）：owner 书面批准 + incident 备案 + 显式发布说明；
默认 False（= 默认吊销、旧钥一律拒）。任何把这里改成 True 的提交都必须同时改 EVIDENCE。
"""
UPDATE_KEY_ID = "djb-prod-2026-11-20"
"""primary 锚标识（写进 status / 诊断包便于对账）。"""
UPDATE_PUBLIC_KEY_HEX = "7d008ca092ba0eb22881c59cf293465b208f53e0ca2543e715ddb965dc1349b8"
"""primary 内置 Ed25519 公钥（32 字节 hex；owner 离线签名机生成）。公钥可入仓；私钥不入仓。"""
UPDATE_PUBLIC_KEY_FINGERPRINT = "d80ec52a2e80"
"""primary 公钥指纹 sha256(raw pubkey)[:12]，与 UPDATE_KEYRING 同步。"""
UPDATE_TEST_ENV = "DJB_ENV"
UPDATE_TEST_ENV_VALUE = "test"
"""test-only mock 验签的环境门：必须显式 `DJB_ENV=test`。"""
UPDATE_MOCK_KEY_ENV = "DJB_UPDATE_SIGNING_KEY"
"""test-only mock 的对称密钥（hex）。**不设默认值、不落盘、不自动生成**。"""
UPDATE_MOCK_FLAG = "client.update.mock_signature.enabled"
"""test-only mock 验签开关（登记项见本文件下方的 FEATURE_FLAGS；三字段齐全、默认关闭）。"""

# ─────────────────────────────────────────────────────────── 支持矩阵（§8.2）
MIN_UBUNTU = (22, 4)
MIN_DEBIAN = (12, 0)
MIN_KERNEL = (5, 10)
SUPPORTED_ARCHES: tuple[str, ...] = ("x86_64", "aarch64")

# ─────────────────────────────────────────────────────────── 策略（INV-06）
POLICY_DEFAULT_TTL_S = 3600
"""spec NodePolicy 无 expires_at（M15 §3 要求）；本地退化为 issued_at + TTL。见 CR-M15-05。"""
POLICY_MAX_CLOCK_SKEW_S = 300

# ─────────────────────────────────────────────────────────── 退出码（CLI 语义）
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_NOT_INSTALLED = 3
EXIT_NOT_RUNNING = 4
EXIT_AUTH = 5
EXIT_NETWORK = 6
EXIT_VERIFY = 7
EXIT_CONFLICT = 8

EXIT_CODE_HELP: dict[int, str] = {
    0: "成功",
    1: "未分类错误（详见 stderr / djb logs）",
    2: "命令用法错误",
    3: "未初始化 / 未安装（先 djb init）",
    4: "daemon 未运行",
    5: "凭据缺失 / 无效（先 djb auth）",
    6: "网络或上游不可达（可重试）",
    7: "校验失败（签名 / 哈希 / 策略）",
    8: "状态冲突（端口占用、状态迁移不允许等）",
}

# ─────────────────────────────────────────────────────────── 诊断包（§9 验收）
DIAGNOSE_BUNDLE_PREFIX = "djb-diagnose-"
DIAGNOSE_SCAN_PATTERNS: tuple[str, ...] = (
    r"sk-[A-Za-z0-9_\-]{16,}",
    r"DJB_[A-Z_]*KEY[=:][^\s\"']+",
    r"hmac-sha256:[0-9a-f]{64}",
    r"Bearer\s+[A-Za-z0-9._\-]{16,}",
)

# ─────────────────────────────────────────────────────────── token 计数（C8；PROBE §2）
# 现状：客户端只读上游 usage，缺失时平台 len//4 估算——中文低估约 4 倍
# （内部审计记录 §2.2，不随公开仓发布）。
# 本组常量是 tokens.py 的唯一来源；业务代码不得再写字面量。
TOKENIZER_HEURISTIC_ID = "heuristic:v1"
"""没有可用分词器时的启发式估算器标识（estimated=True）。"""
TOKENIZER_TIKTOKEN_PREFIX = "tiktoken:"
"""已安装 tiktoken（optional extra `tokens`）时的 tokenizer_id 前缀：prefix + encoding 名。"""
TOKEN_CHAT_MESSAGE_OVERHEAD = 4
"""chat template 粗略开销：每条消息固定 +4（role / 分隔控制符）。"""
TOKEN_CHAT_REPLY_PRIMING = 3
"""回复预备开销：assistant 起手控制符 +3（最后一次 template 收尾）。"""
TOKEN_IMAGE_PART_OVERHEAD = 85
"""多模态 image_url 片段按「低清图 85 token」估算（无本地解码能力，不猜测尺寸）。"""
TOKEN_HEURISTIC_ASCII_CHARS_PER_TOKEN = 4
"""启发式：ASCII 字母 / 数字 / 空白 ≈ 4 字符 1 token（英文经验值）。"""
TOKEN_HEURISTIC_ASCII_SYMBOL_CHARS_PER_TOKEN = 2
"""启发式：ASCII 标点 / 符号 ≈ 2 字符 1 token（BPE 对符号压缩差）。"""
TOKEN_HEURISTIC_CJK_TOKENS_PER_CHAR = 1
"""启发式：CJK（中日韩 + 全角）≈ 1 token / 字；校准依据 PROBE §2.2 的 4 倍低估。"""
TOKEN_HEURISTIC_OTHER_TOKENS_PER_CHAR = 1
"""启发式：其它非 ASCII（西里尔 / 重音拉丁 / emoji）≈ 1 token / 字（宁高不低）。"""
TOKEN_COMPARE_THRESHOLD_PCT = 1.0
"""本地 token 计数 vs 上游 usage 的告警阈值（%）：严格大于才记（对齐 LIMIT_DIFF_ALERT_PCT）。"""
TOKEN_OPENAI_MODEL_PREFIXES: tuple[str, ...] = (
    "gpt-", "chatgpt-", "o1", "o3", "o4", "text-embedding-", "davinci", "curie", "babbage",
)
"""视为 OpenAI 分词族（tiktoken 有意义的模型族）的模型名前缀。"""
TOKEN_TIKTOKEN_ENCODINGS: dict[str, str] = {
    # 顺序有意义：长前缀在前（gpt-4o 先于 gpt-4）
    "gpt-4o": "o200k_base",
    "gpt-4.1": "o200k_base",
    "gpt-4.5": "o200k_base",
    "chatgpt-4o": "o200k_base",
    "gpt-5": "o200k_base",
    "o1": "o200k_base",
    "o3": "o200k_base",
    "o4": "o200k_base",
    "text-embedding-3": "cl100k_base",
    "text-embedding-ada": "cl100k_base",
    "gpt-4": "cl100k_base",
    "gpt-3.5": "cl100k_base",
    "gpt-35": "cl100k_base",
    "davinci": "cl100k_base",
    "curie": "cl100k_base",
    "babbage": "cl100k_base",
}
"""模型名前缀 → tiktoken encoding 名（只覆盖已确认映射；未命中走 tiktoken 自带查表）。"""

# ─────────────────────────────────────────────────────────── M17 · supply-integrity（C11 relay / C12 attest）
# 口径来源：product/v4/modules/M17-supply-integrity.md §4（relay）、§5.1–5.3（L0–L5 / tokenizer）、
# §8（接口只加不改）、§9（开关三字段）。只加不改：本段不修改任何既有常量。
UPSTREAM_KINDS: tuple[str, ...] = (
    "official_api", "local_agent", "enterprise_gateway", "third_party_relay")
"""M17 §4.1：可选 upstream_kind（老服务端忽略未知值）。"""
RELAY_KIND = "third_party_relay"

RELAY_FRESH_S = 900
"""C9 接线：relay 发现结论的新鲜度窗口（秒），**本次刻意不动**（仍是 900）。

口径来源：`app/supply/facts.py` 的 verified_at 窗口。relay 以「最近一次成功发现」代替
L2 探针，过期即 ``max_qps=0``（保留条目，便于审计）。

**与 PROBE_FRESH_S 已不同源**（CHG-20261121-PROBE-DAILY）：日探针只改 L2/L3 周期探针，
relay 发现走的是 ``djb upstream discover``（CLI / 桌面手动触发），节奏没变，所以窗口
保持 900 s 才是对的；把它一起放大等于让「手动才发现一次」的中转站按 25 h 继续按旧结论
供容量 —— 方向是**更不安全**。若将来 relay 也改周期发现，两个常量必须一起裁决。
"""

RELAY_AUTH_SCHEMES: tuple[str, ...] = ("bearer", "x-api-key", "api-key", "custom")
"""M17 §4.3：auth_scheme；custom 必须显式给 header_name。"""
RELAY_AUTH_HEADER: dict[str, str] = {
    "bearer": "Authorization", "x-api-key": "X-Api-Key", "api-key": "Api-Key"}
RELAY_AUTH_PREFIX: dict[str, str] = {"bearer": "Bearer ", "x-api-key": "", "api-key": ""}
RELAY_FORBIDDEN_HEADERS: tuple[str, ...] = (
    "host", "authorization", "content-length", "transfer-encoding", "connection",
    "cookie", "set-cookie", "proxy-authorization", "proxy-authenticate", "upgrade",
    "te", "trailer")
"""extra_headers 永不可覆盖的传输/认证头（Host / Authorization 冲突一律拒绝）。"""
RELAY_EXTRA_HEADER_ALLOWLIST: tuple[str, ...] = (
    "x-title", "x-app", "x-app-name", "x-client", "x-client-name", "x-request-id",
    "x-api-version", "anthropic-version", "anthropic-beta", "openai-beta",
    "x-stainless-lang", "x-stainless-package-version")
"""M17 §4.3：extra_headers 白名单（小写比较，未列入即拒绝）。"""
RELAY_SECRET_QUERY_PARAMS: tuple[str, ...] = (
    "key", "api_key", "apikey", "api-key", "token", "access_token", "auth", "secret",
    "sig", "signature", "password", "passwd", "credential")
"""URL query 里出现这些参数名即视为「key 进 URL」→ 拒绝（M17 §4.3）。"""
RELAY_LOCAL_HOSTS: tuple[str, ...] = ("127.0.0.1", "::1", "localhost")
"""只对回环允许 http://；其余 relay 端点必须 https://。"""
RELAY_TIMEOUT_DEFAULTS: dict[str, float] = {"connect": 5.0, "first_byte": 30.0, "total": 120.0}
RELAY_TIMEOUT_MAX_S = 600.0
RELAY_MAX_EXTRA_HEADERS = 16
RELAY_HEADER_VALUE_MAX_LEN = 256
RELAY_PROFILE_KEY_PREFIX = "relay:"
RELAY_INDEX_KEY = "relay:index"
RELAY_PROFILE_SCHEMA = 1
RELAY_MODEL_STATES: tuple[str, ...] = ("mapped", "unmapped", "rejected")
"""unmapped = 未映射：不公告、不接单（M17 §4.4）。"""

RELAY_VENDOR_HINTS: dict[str, str] = {
    # 模型 id 前缀 → canonical vendor（最长前缀优先）。只用于「能归一就自动映射」。
    "gpt": "openai", "o1": "openai", "o3": "openai", "o4": "openai",
    "chatgpt": "openai", "text-embedding": "openai", "dall-e": "openai",
    "claude": "anthropic", "gemini": "google", "gemma": "google",
    "deepseek": "deepseek", "qwen": "qwen", "qwq": "qwen",
    "glm": "zhipu", "chatglm": "zhipu", "kimi": "moonshot", "moonshot": "moonshot",
    "llama": "meta", "mistral": "mistral", "mixtral": "mistral", "grok": "xai",
}
RELAY_CANONICAL_CANDIDATE_LIMIT = 5

# ── C12 attestation（§5.1–5.3）
ATTEST_LEVELS: tuple[str, ...] = ("L0", "L1", "L2", "L3", "L4", "L5")
ATTEST_LEVEL_NAMES: dict[str, str] = {
    "L0": "declared", "L1": "reachable", "L2": "inference",
    "L3": "tokenizer", "L4": "behavioral", "L5": "provider"}
ATTEST_LEVEL_METHOD: dict[str, str] = {
    "L1": "l1_models", "L2": "l2_inference", "L3": "l3_tokenizer",
    "L4": "behavioral", "L5": "provider"}
"""等级 → 证据方法（§4.5 / §5.2）。"""
ATTEST_LEVEL_TTL_S: dict[str, int] = {
    "L0": 0, "L1": 24 * 3600, "L2": 24 * 3600, "L3": 7 * 86400,
    "L4": 30 * 86400, "L5": 90 * 86400}
"""M17 §5.7：L1/L2 24h、L3 7d、L4 30d、L5 90d（可配，不硬编码在业务里）。"""
ATTEST_STATES: tuple[str, ...] = (
    "declared", "reachable", "inference", "tokenizer", "behavioral", "provider",
    "failed", "expired", "suspended")
ATTEST_BLOCKING_STATES: tuple[str, ...] = ("failed", "expired", "suspended")
"""这些状态下一律不公告、不接单（与等级无关）。"""
ATTEST_MIN_SERVICE_LEVEL = "L3"
"""§5.1：容量公告与调度只认 L3+；S2 付费流量最低门槛。"""
ATTEST_TRUST = "client_side_clue"
"""§1 / §11：客户端证据只作线索，不得自我宣称 verified。"""
ATTEST_TOKENIZER_TOLERANCE_PCT = 1.0
ATTEST_TOKENIZER_TOLERANCE_TOKENS = 1
"""§5.1 / §5.3：容差 ±1 token 或 1%，取较大者（整数化 = ceil）。"""
ATTEST_TOKENIZER_RESULTS: tuple[str, ...] = ("match", "mismatch", "unknown")
ATTEST_EVIDENCE_RESULTS: tuple[str, ...] = ("ok", "match", "mismatch", "unknown", "error")
ATTEST_EVIDENCE_MAX_KEPT = 20
ATTEST_NONCE_TTL_S = 24 * 3600
ATTEST_NONCE_MAX_ENTRIES = 4096
ATTEST_KEY_PREFIX = "attest:"
ATTEST_INDEX_KEY = "attest:index"
ATTEST_NONCE_KEY = "attest:nonces"
ATTEST_RECORD_SCHEMA = 1
ATTEST_TOKENIZER_HINTS: dict[str, str] = {
    # 本地已知 tokenizer 家族指纹（最长前缀优先）；拿不到就 unknown，不猜。
    "gpt-4o": "openai:o200k", "gpt-4.1": "openai:o200k", "o1": "openai:o200k",
    "o3": "openai:o200k", "o4": "openai:o200k",
    "gpt-4": "openai:cl100k", "gpt-3.5": "openai:cl100k",
    "claude": "anthropic:claude", "gemini": "google:sentencepiece",
    "deepseek": "deepseek:bbpe", "qwen": "qwen:bbpe", "glm": "zhipu:bbpe",
    "kimi": "moonshot:bbpe", "llama": "meta:llama3", "mistral": "mistral:tekken",
}
ATTEST_COUNTER_CANDIDATES: tuple[str, ...] = ("count_prompt_tokens", "count_tokens")
"""惰性 import djb_node.tokens（C8 写域）时尝试的函数名；缺失即降级 unknown。"""

# ─────────────────────────────────────────────────────────── 客户端模型探针（M17 §4.5 / C7）
PROBE_LEVELS: tuple[str, ...] = ("L1", "L2", "L3")
"""L1 = GET /models（upstream.probe_upstream）；L2 = 非流式 chat；L3 = 流式 chat + usage。"""
PROBE_DEFAULT_LEVEL = "L3"
"""默认做 L3（流式）；流式失败仍保留 L2 结论（降级不丢验证）。"""
PROBE_VERSION = "c7.1"
"""探针版本（本地字段；spec 1.2.7 未定义 probe_version，不上行）。"""
PROBE_PROMPT = "djb-probe"
"""合成 prompt：编译期常量，**不含任何用户正文**（M17 §10 / T9）。"""
PROBE_MAX_TOKENS = 1


def _float_env(name: str, default: float = 0.0, *, minimum: float = 0.1) -> float:
    """读浮点环境变量：缺省/非法/低于下限一律回退 ``default``（不抛、不静默变 0）。"""
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return float(default)
    try:
        value = float(str(raw).strip())
    except ValueError:
        return float(default)
    return value if value >= minimum else float(default)


PROBE_TIMEOUT_S = _float_env("DJB_NODE_PROBE_TIMEOUT_S", 20.0)
"""单次探针超时（秒）：**环境变量可配**，默认 20（P6）。

修前写死 5.0：本地 Ollama / llama.cpp 冷启动 20–60 s、thinking 模型 16–21 s
（实测 Windows ``qwen3:8b`` 非流式 21.3 s / 预驻留 16.1 s），5 s 内必然 timeout →
上游永远停在 ``rejected``，家庭/办公机供方在默认配置下**不可能通过验证**（E2E-11）。
回滚：``DJB_NODE_PROBE_TIMEOUT_S=5`` 即恢复旧超时，无需改代码。
"""
PROBE_FRESH_S = 25 * 3600
"""last_probe_at 新鲜窗口（秒）：超过即不进容量公告（默认 **25 h**）。

CHG-20261121-PROBE-DAILY（owner 2026-11-21 裁决「纯日探针 + 云端新鲜度放到 25h」）：
周期探针从「450 s × 全模型」改成「**每链接每天 1 次 × 1 个代表模型**」，两次探针之间的
间隔本身就是 24 h（见 :data:`PROBE_DAILY_INTERVAL_S`）。窗口若仍是 900 s，则每轮探针之后
15 分钟容量必然归零 —— 那不是「探针失败」而是「采样节奏」，等于把日探针做成全天 0 容量。

**与云端对齐**：``repos/djb-cloud/app/supply/facts.py`` 的 ``PROBE_FRESH_S`` 同值 90000，
两侧同口径（云端不认得客户端常量，改动必须成对发布；只改一侧 = 半窗口掉档）。
**已接受的风险**（owner 明示）：容量最多**陈旧 24 h** —— 上游在两次探针之间坏掉，
云端与本地都会继续按上一次结论公告/报价，直到下一轮探针才降档。
新鲜度 ≠ 证据：模型能否公告仍要 ``inference_ok is True``（L2 真通过过）。
回滚：改回 ``15 * 60`` 并把云端同值改回 900（见 CHG 票 §5）。
"""
PROBE_BACKOFF_DEFAULT_S = 900
"""云端 429 未给 Retry-After 时的退避秒数（事故 02-INCIDENT-PROBE-BURN）。

为什么不猜更小：探针花费在**本地**（节点自己打上游），429 说明云端已经不想再收这张
上游的回执；继续探就是纯烧钱。15 min 与一个新鲜窗口同量级，既不烧钱也不会把
"云端临时抖动"拖成一天不探。
"""
PROBE_BACKOFF_MAX_S = 3600
"""退避上限（秒）：Retry-After 再长也每小时最多试一次，免得一次误判把探针钉死全天。"""
PROBE_DAILY_INTERVAL_S = 24 * 3600
"""日探针基准间隔（秒）：一个链接一天一轮。

CHG-20261121-PROBE-DAILY 的核心常数。为什么是「日」：官方特供客户端用同一把上游 key
做 L2 探针（``max_tokens=1``，但按**请求**计额度），450 s × 全模型 ≈ 2 000–2 400 请求/天，
把测试额度打空之后上游对推理统一 401（`changes/CHG-20261121-PROBE-QUOTA-BURN.md`）。
日探针把上限压到「链接数 × 1 请求/天」（含一次失败重试也 ≤ 链接数 × 2）。

**不变式**：``PROBE_DAILY_INTERVAL_S + PROBE_DAILY_JITTER_S < PROBE_FRESH_S``
（24 h + 30 min < 25 h）—— 任何一轮失败/重启都不会让下一轮落在新鲜窗之外，
容量只会「下降」不会「静默归零」。
"""
PROBE_DAILY_JITTER_S = 30 * 60
"""日探针时刻的**稳定抖动**上限（秒）：首启时刻 + 0–30 min 的哈希抖动 = 该链接此后固定的
每天探针时刻（「当天固定、下一天同一时刻」）。

为什么要抖动：全量客户端若都按「首启那一刻」整齐划一地探，同一把上游 key 会在同一分钟
被打成尖峰。抖动由 ``probe.daily_offset_s()`` 从稳定材料（链接 id 集合）派生的 sha256 决定，
**不是**每轮重新随机 —— 同日重试/重启都不换时刻（票面不变量）。
"""
PROBE_DAILY_MIN_GAP_S = 20 * 3600
"""两次**计划轮**之间的最小间隔（秒）：防止「刚探完又排一个当日槽」造成一天两轮。

只作用于**今天的槽位还没到**的首启场景：槽位 = 首启时刻 + 抖动，可能只差几分钟，
本下限把下一次计划轮推到次日同一时刻，当日实际只发生一次计划轮。今天的槽位**已经
过去**时（失败重试 / 晚点重启补探）**不再适用**——下一轮就是明天的同一槽位（固定
日锚点），否则重试后会被再推一天（REL066-I3 漂移）。日重试/backlog 续跑不受本值约束
（它们按 ``PROBE_DAILY_MAX_ATTEMPTS`` 限次）。
"""
PROBE_DAILY_MAX_ATTEMPTS = 2
"""单个链接**每天**最多几轮：1 次计划轮 + 1 次重试（票面「当日重试不超过 1 次」）。

重试既覆盖「探针失败」（延迟 :data:`PROBE_DAILY_RETRY_DELAY_S`），也覆盖「单轮预算没收完」
（延迟 :data:`PROBE_BACKLOG_RETRY_S`）—— 两者共用同一个当日额度，否则预算不足会退化成
5 s 一轮的空转（那正是要消灭的额度燃烧模式）。额度用尽 ⇒ 等次日槽位。
"""
PROBE_DAILY_PLAN_KEY = "probe_daily"
"""日探针计划在本机 store kv 里的键名（daemon 唯一读写方）。

内容：``{"next_at", "slot_offset_s", "day", "attempts", "last_at", "last_reason",
"next_kind", "last_failed", "last_backlog"}``。落盘的意义：``next_at`` 跨重启仍有效
（重启不重复探、不换时刻）。**只加字段不改既有键**：旧版本读到未知键会忽略。
"""
PROBE_MODEL_MAX_AGE_S = 7 * 86400
"""**单个模型**自身快照的最长采信年龄（秒）= 7 天（lead 2026-11-21 复核补充）。

日探针每链接每天只探 1 个代表模型 ⇒ 一个链接若有 N 个 enabled 模型，某个模型平均 N 天
才被实探一次。`upstream.covered()` 允许「模型没被实探、但上游本轮通过」时继续采信
模型自己的上一次结论（与云端 ``verified_at`` 按上游展开同口径）；本常量是这条继承的
**上限**：模型自己的 ``last_probe_at`` 超过 7 天后，即使上游天天通过也不再公告/报价。

为什么必须有上限：没有它，一个**已经坏掉但没轮到**的模型会被「上游健康」永久带住，
用户看到的是「可公告」，实际打过去 4xx —— 陈旧结论伪装成新鲜证据。
为什么是 7 天：≥ 一个每周巡检周期；把「日频采样」的代价（7 天内一定轮到每个模型）
与额度预算放在同一张牌上（链接数 × 1 请求/天）。**这是 owner 接受的代价**：
7 天内没轮到的模型自然掉容量（见 CHG-20261121-PROBE-DAILY §3 风险条）。
"""

PROBE_DAILY_RETRY_DELAY_S = _float_env("DJB_NODE_PROBE_DAILY_RETRY_DELAY_S", 3600.0,
                                       minimum=300.0)
"""当日失败重试的延迟（秒），默认 **1 h**，下限 5 min。

硬约束「失败不缩到分钟级」：修前的指数退避在 450 s 周期下会退到 1200/2400 s 反复重试，
一轮失败立刻变成本小时的多次请求。日探针口径下**一天只补一次**、且至少隔 5 min
（``DJB_NODE_PROBE_DAILY_RETRY_DELAY_S`` 低于 300 直接回落默认值，防止把额度重新烧起来）。
"""
PROBE_PERIODIC_DEFAULT_S = PROBE_DAILY_INTERVAL_S
"""周期复探的**基础**间隔（秒）= 一天（``PROBE_DAILY_INTERVAL_S``）。

CHG-20261121-PROBE-DAILY 起语义从「新鲜度一半（450 s）」改成「一天一次」。名字保留：
``djb status`` / 离线状态下 `probe.interval_s` 读的就是它（见 ``cli._offline_status``），
改名会让旧渲染层整行消失（ROUND3 真机取证的坑），值才是要改的东西。
回滚：改回 ``PROBE_FRESH_S // 2`` 并恢复 ``probe.periodic_interval_s`` 的退避曲线。
"""
PROBE_PERIODIC_MAX_S = 6 * 3600
"""**历史遗留**：指数退避的原始上界（6 h）。

CHG-20261121-PROBE-DAILY 起 ``probe.periodic_interval_s`` 不再做退避（日探针只有「今天」和
「明天」两个答案），本值仅供旧读方 / 回滚路径参考，不再参与调度计算。
"""
PROBE_PERIODIC_CAP_S = PROBE_DAILY_INTERVAL_S
"""周期复探的**硬上界**（D-R3-02 的显示不变式：渲染出的周期不得越过它）。

CHG-20261121-PROBE-DAILY 起与 ``PROBE_PERIODIC_DEFAULT_S`` 同为一天：日探针没有
「比一天更密」的合法档位，cap 若还停在 450 s 就会渲染成「每 24 小时 ≤ 每 7.5 分钟」，
上限看起来像个笑话。仍守住老不变式的形状（``interval ≤ cap``），只是量级跟着周期走。

修前的历史（保留作背景）：上界曾是 ``PROBE_PERIODIC_MAX_S``(6 h)，一次失败退避到
1200 s 就越过 900 s 的新鲜度窗口 ⇒ 每周期固定掉 5 分钟容量。回滚：两值一起改回
``PROBE_FRESH_S // 2``。
"""
PROBE_MODELS_PER_STEP = 8
"""**历史遗留**：修前「每多 8 个模型，周期复探间隔再加一档」。

CHG-20261121-PROBE-DAILY 起日探针间隔恒为一天（``probe.periodic_interval_s`` 不再读它）：
模型数带来的稀疏度改由「每轮只探 1 个代表模型 + 跨天轮换」承担。保留常量只为不打断
旧读方 / 回滚路径。
"""
PROBE_MAX_BACKOFF_SHIFT = 5
"""失败退避计数上限（``daemon._probe_failures`` 的封顶值 = 2**5 = 32 倍）。

日探针下间隔不再按失败翻倍，但**计数本身还在**（``status.probe.failures`` 与看板要看
「连续失败几轮」）；封顶只是防止计数器无限增长。"""
PROBE_PASS_BUDGET_S = _float_env("DJB_NODE_PROBE_PASS_BUDGET_S", 20.0, minimum=5.0)
"""单轮探针预算（秒）：启动校验与周期复探共用，超出即把剩余模型留到下一轮。

0.3.8（RC14 复盘 P0-2）：原值 10s 是死值。真机 L3 一轮 5 个模型实测 2 分 37 秒 ~ 6 分 06 秒
（2026-11-15 生产 journal），预算内**永远**探不完，尾部模型被打成 ``not_probed``，0.3.4 的
``all()`` 因此每轮 false、``verified_at`` 永不刷新。现在可配（env）且默认 20s，
配合 :data:`PROBE_PERIODIC_LEVEL`（周期只跑 L2）一轮可在预算内跑完。
"""

PROBE_PASS_BUDGET_MAX_S = float(HEARTBEAT_DEFAULT_S)
"""单轮预算硬上限（秒）＝一个心跳周期。

探针在 daemon 主循环里**内联**执行，预算超过一个心跳周期会让节点 presence 掉档
（云端 ``STALE_AFTER_S=45``、``OFFLINE_AFTER_CYCLES=3`` ⇒ 90s 判 offline）。
要跑「一次 600s 全量 L3」必须先把探针移出主循环（独立线程/子进程），不要直接调大预算。
"""


PROBE_MIN_MODEL_TIMEOUT_S = _float_env("DJB_NODE_PROBE_MIN_MODEL_TIMEOUT_S", 2.0,
                                      minimum=1.0)
"""单个模型的**最小预算切片**（秒）：单轮预算按「剩余模型数」切分时给每个模型保底这么多。

0.3.9 / D-RCA P1-a：0.3.8 把完整的 ``PROBE_TIMEOUT_S``(20s) 原样传给**每个**
``probe_model``，只在每个模型开始前看一次 deadline，没有 ``min(timeout, remaining)``:
一个慢模型可以吃掉整轮预算（5 个模型最坏约 100 s > 30 s 心跳上限），慢模型排第一时
其余模型全部 ``not_probed``（2026-11-16 现场 qwen 恰在列表末尾，**没饿死是运气**）。
现在每个模型最多拿 ``remaining_s / remaining_models``，且不低于本值：L2 健康响应远小于
2 s，确实需要更久的模型只丢自己这一行并进入 backlog，不再吃掉别人的预算。

默认 2.0 s（下限 1.0 s：再小会把正常的网络抖动判成 timeout）。
回滚：``DJB_NODE_PROBE_MIN_MODEL_TIMEOUT_S=20``（= ``PROBE_TIMEOUT_S``）即让切片退化成
「每个模型都能拿满整轮预算」的旧行为，无需改代码。
"""


def probe_pass_budget_s(pass_budget: float | None = None) -> float:
    """实际生效的单轮探针预算（秒）：**不得超过一个心跳周期**。

    探针内联在 daemon 主循环里，预算超过一个心跳周期会让节点 presence 掉档
    （云端 ``STALE_AFTER_S=45``、``OFFLINE_AFTER_CYCLES=3`` ⇒ 90s 判 offline）。
    要跑「一次 600s 全量 L3」必须先把探针移出主循环（独立线程/子进程），不要直接调大预算。
    """
    value = float(PROBE_PASS_BUDGET_S if pass_budget is None else pass_budget)
    return max(1.0, min(value, PROBE_PASS_BUDGET_MAX_S))


PROBE_PERIODIC_LEVEL = "L2"
"""周期复探/启动校验的探针档位：只做推理级（L2），不重复流式与用量校验（L3）。

为什么：L3 每个模型要 3 次 HTTP（L2 推理 + 流式 + usage），5 个模型真机实测 2.5–6 min，
而云端门控只认 ``model_checks[].ok``（推理是否通过）。把 L3 留给 ``djb upstream probe``
（人工/CLI）与 ``PROBE_DEFAULT_LEVEL``，周期健康检查就能在一轮预算内覆盖全部模型。
"""

PROBE_NOT_PROBED = "not_probed"
"""预算内没来得及探的模型：不算失败，但不进容量公告。"""

PROBE_TOLERATED_ERROR_CLASSES: tuple[str, ...] = (PROBE_NOT_PROBED, "model_not_listed")
"""daemon 判定「真实失败」时要排除的错误类（0.3.8 / RC14 复盘 P0-2）。

* ``not_probed``：本轮预算没轮到（不是上游坏了）；
* ``model_not_listed``：该模型已从上游清单下架（W6 owner 裁决：停用/下架不该拖死整条上游）。

其余错误类（timeout / http_5xx / auth / model_error …）仍算真实失败 ⇒ rejected。
"""

PROBE_BACKLOG_RETRY_S = 5.0
"""还有模型因预算没探到（backlog）时，下一轮的间隔（秒）。

不按常规周期（half-fresh）等，而是很快续跑，几轮内把 backlog 清空；
清空后自动回到 ``periodic_interval_s``。"""

PROBE_REUSE_OK_S = _float_env("DJB_NODE_PROBE_REUSE_OK_S", 20.0, minimum=0.0)
"""**预算受限的轮次**里，刚探过且 ok 的模型可以直接复用结论、不必重探的时间窗（秒）。

0.3.9 / D-RCA P1-b：5s backlog 续跑是为了**补缺口**（``not_probed`` / 未覆盖 / 已知失败），
不是把 5 秒前刚验过的模型再跑一遍。没有这个复用窗，一轮 20s 预算里 4 个刚 ok 的模型
会把预算重新吃光，缺口（例如排最后的 qwen）依旧轮不到 —— 与 0.3.4 的 635s 逐模型 stale
是同一类「没轮到」的累积。

窗口必须**远小于** ``PROBE_FRESH_AFTER_S``(89700)：复用期间的 ok 行仍然进报价，
窗口一旦接近新鲜度窗口，就会把模型拖成逐模型 ``stale_probe``（0.3.4 事故模式 5 行→1 行）。
默认 20s（= 一个 ``PROBE_PASS_BUDGET_S``）：跨过一轮预算就没有复用价值了。

* 只在**有 deadline** 的轮次生效（周期/启动/预算受限）；手动 ``djb upstream probe``
  （``deadline=None``）永远实探，不拿旧结论糊弄人；
* 被复用的模型**不刷新** ``last_probe_at``（不伪造新鲜度），也不进 ``not_probed[]``。
回滚：``DJB_NODE_PROBE_REUSE_OK_S=0`` 即关闭复用（每轮所有模型都实探），无需改代码。
"""

# ─────────────────────────────────────────────────────────── 报价发布（CR-20261106-OFFICIAL-SUPPLY-01）
# 口径：`design/17-官方供给与价格配置-设计方案-v1.md` §15 + CR 第 3 节 P1/P2/P4/P6。
# 只加不改：本段不修改任何既有常量；`DEFAULT_MIN_PRICE_UNIT`（价格单位）语义不变。
CAPACITY_UNIT = "token"
"""容量公告与报价共用的**计量单位**（P6 单一口径；唯一出口 `upstream.capacity_unit()`）。

云端口径：种子示范 `unit="token"`（cloud `app/wiring/scheduling.py:63-65`），候选集按
`(node_id, access, unit)` 对齐报价与容量公告（`app/scheduling/matching.py:147`、
`app/scheduling/candidates.py:238`）。写成别的值 ⇒ 节点「看不见」，F5 直接 `no_quote`。

`DEFAULT_MIN_PRICE_UNIT`（`usd_per_1m_tokens`）是**价格**单位，只用于本地成本估算
（`daemon.plan_charge` / `plan_router.estimate_cost_minor`），**不再**写进容量公告的 `unit`。
"""

QUOTES_PERIOD_DEFAULT_S = 60
"""报价发布周期默认值（秒）：P=60 → TTL=120（见 `QUOTE_TTL_MULTIPLE`）。"""
QUOTES_PERIOD_MIN_S = 10
"""周期下限（秒）：比这更密只是空转（内容不变时云端原样复用、不续期）。"""
QUOTES_PERIOD_MAX_S = 43200
"""周期上限（12 h）：TTL = 2 × P 必须 ≤ 86400，否则云端 `quotes.register` 直接拒绝。"""
QUOTE_TTL_MULTIPLE = 2
"""TTL 必须 = 2 × 发布周期（P2）。

云端 `app/scheduling/quotes.py:127-135`：内容指纹相同就**原样返回、不延长**
`expires_at`。TTL 只比周期大一点点，就会出现「每到周期末尾节点掉出候选集」的空档；
TTL 远大于周期又会让停供后仍被调度（回滚不干净）。取 2 倍是唯一安全档。
"""
QUOTE_TTL_MAX_S = 86400
"""云端 `ttl_s` 硬上限（必须是 1–86400 的整数）。"""
QUOTE_CURRENCY = "USD"
"""报价币种（S1 仅 USD；云端 `check_currency` 对非 USD 直接拒绝，INV-13）。"""
QUOTES_STOP_JOIN_S = 5.0
"""停报价线程时 join 的上限（秒），与其它子系统同口径。"""

PROBE_FRESH_AFTER_S = PROBE_FRESH_S - 300
"""报价门控的探针新鲜窗口（秒）= ``PROBE_FRESH_S - 300`` = 89700（≈ 24 h 55 min）。

**比 `PROBE_FRESH_S` 更保守 300 s** 这条关系不变（修前是 900 / 600），只是两侧一起
随 CHG-20261121-PROBE-DAILY 放大到日频：云侧候选门控读 `app/supply/facts.py` 的
``verified_at`` 口径，客户端提前 300 s 就停止为该模型报价，避免「本地算新鲜、云侧已判过期」
的半窗口掉档（P4：探针失败即停发）。

**不能只放宽 `PROBE_FRESH_S`**：报价行由本窗口单独门控（`quotes.plan_quotes`），
日探针下若它还是 600 s，则每轮探针之后 10 分钟就停发报价 ⇒ 一天 99% 的时间 `rows=0`
（官方特供的「目录为空」就是这条链）。回滚：两值一起改回 900 / 600。
"""

# ─────────────────────────────────────────────────────────── 注册唯一键冲突（P5 一机一节点）
# CR-20261106-OFFICIAL-SUPPLY-01 §3-P5：节点身份 = (platform, hardware_fingerprint)，
# 一台机器只跑一个节点。服务端在「同指纹已注册且已绑定账户、本次又没带有效密钥」时返回
# 40903（cloud `app/supply/models.py::register` 三条路径的第 3 条，INV-01 防凭据接管）。
# 客户端今天把 409 一律当「状态冲突」交给人看，没有告诉用户「你已经有一台同名机器/一个节点」。
REGISTER_CONFLICT_CODE = 40903
"""云端「硬件指纹已被占用」的冲突码（同指纹已绑定账户且未带有效密钥）。"""

REGISTER_CONFLICT_HINT = (
    "这台机器的硬件指纹已在服务端注册过（一台机器只跑一个节点）。"
    "处理：① 原机还留着密钥 → 直接 `djb auth --set-key -` 复用，**不要**重复注册；"
    "② 密钥丢了 → 先登录网页端「共享算力 → 节点与绑定」对这台机器的节点解绑"
    "（命令行 --unbind/--bind 都要本机密钥，密钥丢了用不了），再重启客户端重新注册，"
    "然后用绑定码 `djb auth --bind <码>` 重新归属；"
    "③ 确实要多个节点 → 加机器，别在同一台机器上再起一个 daemon（两个实例会互相顶掉同一份节点身份）。"
    "网页端：" + WEB_CONSOLE_URL
)

# ─────────────────────────────────────────────────────────── 特性开关（默认关闭 + 三字段）
# 口径（Lead 集成）：FEATURE_FLAGS 是共享登记表；本卡只追加 client.token.compare.enabled。
# 条目形状统一为 default / owner / expire_at / rollback_rule / description。
# 求值逻辑唯一实现在 config.feature_flag（C7）；facts 这里只存元数据，不做解析。
TOKEN_COMPARE_FLAG = "client.token.compare.enabled"
"""真实请求路径「本地计数 vs 上游 usage」差异检测开关（默认关闭，见 FEATURE_FLAGS）。"""
TOKEN_COMPARE_FLAG_META: dict[str, object] = {
    "default": False,
    "owner": "client-seat",
    "expire_at": "2027-06-30",
    "rollback_rule": "关闭后只记录上游 usage、不做本地比较",
    "description": "真实请求路径做本地 token 计数与上游 usage 的差异检测（>1% 记 token_mismatch）",
}
FEATURE_FLAGS: dict[str, dict[str, object]] = {}
"""特性开关登记表：每个开关必须带 default（默认关闭）/ owner / expire_at / rollback_rule /
description。C7 也向本表追加条目，合并时由 Lead 统一为一个 dict。"""
FEATURE_FLAGS[TOKEN_COMPARE_FLAG] = TOKEN_COMPARE_FLAG_META

# ── M17 §9 开关（Lead 合并：与 C8 共用同一个 FEATURE_FLAGS 登记表）
FEATURE_FLAGS["client.relay.enabled"] = {
    "owner": "client-seat",
    "expire_at": "2027-06-30",
    "rollback_rule": "关闭 → 隐藏 relay 接入；已有配置只读、不删除",
    "default": False,
    "description": "第三方中转站接入（M17 §4 / C11），默认关闭",
}
FEATURE_FLAGS["supply.attestation.enabled"] = {
    "owner": "platform",
    "expire_at": "2027-06-30",
    "rollback_rule": "关闭 → 回退 L2 可达性判定；已有路由/账本不变；已存证明保留只读",
    "default": False,
    "description": "模型身份证明（M17 §5 / C12 客户端侧线索采集），默认关闭",
}
# ── RC14 C 设备码自动绑定（默认关闭：关 → 只显示「高级 → 手输绑定码」老入口，
# 云端 N1–N4 端点保留但客户端不调用，可随时下线，无状态依赖）
FEATURE_FLAGS["client.binding.device_flow.enabled"] = {
    # 2026-11-18：三端（契约/云端/网页）设备授权流已全部上线，0.3.12 起默认开启。
    # 回滚=置 false：客户端只显示「粘贴绑定码」老入口，云端端点保留但无调用。
    "default": True,
    "owner": "lead",
    "expire_at": "2027-03-31",
    "rollback_rule": "置 false → 只显示「粘贴绑定码」老入口；N1–N4 端点保留但客户端不调用，"
                     "云端可随时下线（无状态依赖）",
    "description": "设备码自动绑定（POST /node/binding/device + poll，网页 /activate 确认；RC14 C）",
}
DEVICE_FLOW_FLAG = "client.binding.device_flow.enabled"
DEVICE_FLOW_PATHS = ("/api/v1/node/binding/device", "/api/v1/node/binding/device/poll")

# ── RC14 B 首启引导（默认关闭：关 → 不渲染引导视图，onboarding.json 保留但不读，
# 零数据迁移；QA 截图基线不受影响）
FEATURE_FLAGS["client.onboarding.enabled"] = {
    "default": False,
    "owner": "lead",                     # 设计 §5.4 原表：lead（待指定到人）
    "expire_at": "2027-03-31",
    "rollback_rule": "置 false 重启客户端 → 不渲染引导视图；desktop/onboarding.json 保留但"
                     "不读，零数据迁移（可用 djb onboarding --reset 清状态）",
    "description": "首启引导（3 步 + 完成页，每步可跳过；RC14 B）",
}
ONBOARDING_FLAG = "client.onboarding.enabled"

# ── TOKENPLAN v1（2026-12-11 · R3）：三价报价 / 五步向导的客户端回滚开关
# 0.7.6（REL-20261218-RM-088）起 `client.tokenplan_ui_v2` 默认开（owner 2026-12-18
# 01:09/01:19 更正 + 01:33 授权；登记 tests/feature_flag_policy.py DEFAULT_ON_APPROVED）。
# `client.price_vector` 仍默认关（计费口径切换未获 owner 明确批准）。
# 开关只影响**本机界面与上行字段**，不改云端契约、不迁移本机数据、不写账本。
FEATURE_FLAGS["client.tokenplan_ui_v2"] = {
    "default": True,
    "owner": "lead",
    "expire_at": "2027-03-31",
    "rollback_rule": "置 false 重启客户端 → 回到旧 Token Plan 单页（完整表格 + 旧按钮栏），"
                     "本机数据零迁移；云端契约与账本不受影响",
    "description": "共享 Token Plan 五步向导 + 每屏 1 主 1 次动作条（TOKENPLAN v1）",
}
TOKENPLAN_UI_FLAG = "client.tokenplan_ui_v2"

FEATURE_FLAGS["client.price_vector"] = {
    "default": False,
    "owner": "lead",
    "expire_at": "2027-03-31",
    "rollback_rule": "置 false 重启客户端 → 报价/上报只发 price_min 单价格，"
                     "三价字段不下行；云端按旧单价格路径计费（已发三价的历史行不回滚）",
    "description": "客户端三价报价与缓存 token 上报（TOKENPLAN v1）",
}
PRICE_VECTOR_FLAG = "client.price_vector"

# ── R2.4 桌面壳层（启动骨架 / 快照缓存；默认关闭，三字段齐全，到期强制关）
# 由 node-dev 在 lead 批准扩写域后从 desktop/client_flags.py **照抄**进唯一登记表
# （2026-11-24，CHG-20261123-R2-4）：原来的两份登记已合一，client_flags.py 只读本表。
# 两条都是**纯界面/本机缓存**开关：不影响契约、不影响云端、不写账本。
FEATURE_FLAGS["client.startup_skeleton"] = {
    # 0.7.8（CHG-20261219-02 §17.1）：owner 2026-12-19 01:52「按照推荐」→ 默认开，
    # 到期日续到 2027-03-31（原 2026-12-31）；三字段保持不变。
    "default": True,
    "owner": "ezio",
    "expire_at": "2027-03-31",
    "rollback_rule": "置 false 即回旧行为：首屏不画骨架，直接等第一次快照（0.5.10 行为）",
    "description": "启动先出壳+骨架（首屏 ≤1.5s），数据到了再填内容（R2.4 S1）",
}
STARTUP_SKELETON_FLAG = "client.startup_skeleton"

FEATURE_FLAGS["client.snapshot_cache"] = {
    # 0.7.8（CHG-20261219-02 §17.1）：默认开 + 到期日续到 2027-03-31（原 2026-12-31）。
    "default": True,
    "owner": "ezio",
    "expire_at": "2027-03-31",
    "rollback_rule": "置 false 即回旧行为：启动不读/不写快照缓存，每次启动都实时取数",
    "description": "启动用上次快照缓存先画（零网络首屏），随后后台刷新替换（R2.4 S3/S4）",
}
SNAPSHOT_CACHE_FLAG = "client.snapshot_cache"

# ── RC14 I/J / R8-F6 逐模型底价（默认关闭：只管 daemon 自动续报；三字段齐全、到期强制关）
#
# 语义（R8-F6，2026-11-24 owner 决策）：桌面「上报到云端（逐模型底价）」是**一次性**
# 动作（点击 + 确认），**不看**这个 flag；flag 只控制 daemon/CLI 的自动续报，以及自动环
# 是否读本机账本价（关 → 回落 ModelEntry.min_price 旧口径）。默认保持 False，未改默认值。
FEATURE_FLAGS["client.upstream.bid_report.enabled"] = {
    "default": False,
    "owner": "lead",                     # 设计 §5.4：竞价/上报类开关统一 owner=lead
    "expire_at": "2027-03-31",           # 与 §5.4 表的到期日一致
    "rollback_rule": "关闭 → 停止自动续报，报价回到 ModelEntry.min_price 旧口径"
                     "（本机账本只读保留，一次性上报仍可用）；"
                     "djb flags --disable client.upstream.bid_report.enabled 即刻生效",
    "description": "daemon 自动续报逐模型底价（一次性上报不受此开关限制）",
}
UPSTREAM_BID_FLAG = "client.upstream.bid_report.enabled"

#: 平台服务费（**报价口径**）：``fee_mode=add`` 时「客户实付 = 供方 ask × (1 + fee_bps/10000)」。
#: 1500 = 15%，与云端服务费率策略的默认值一致（云端上限 2000 = 20%）。
#:
#: 重要：**费率是服务端事实**（契约 `fee_bps` 由服务端在报价时快照，客户端不能自报）。
#: 这里的常量只用于「设价前的告知弹窗」与界面说明；成交时以服务端快照为准。
SERVICE_FEE_BPS = 1500
SERVICE_FEE_SOURCE = "service_policy_default"
#: 最近一次服务端报价快照（QuoteAck 的 fee_mode/fee_bps）在本机 kv 的落点（0.7.4）。
FEE_SNAPSHOT_KV = "billing/fee_snapshot"


def service_fee_percent(fee_bps: object = None) -> float:
    """费率百分比（默认 15.0）；有服务端快照时传快照 bps，界面别写死「15%」。"""
    return (SERVICE_FEE_BPS if fee_bps is None else int(fee_bps)) / 100.0


def customer_pay_text(ask: object, fee_bps: object = None) -> str:
    """给一个供方报价，算出「客户实付」的展示文本（两位小数，算不出就给「—」）。

    ``fee_bps`` 缺省用默认策略；传服务端快照 bps 时按快照算（多 0.01 舍入）。
    """
    try:
        from decimal import Decimal, ROUND_HALF_UP
        bps = SERVICE_FEE_BPS if fee_bps is None else int(fee_bps)
        base = Decimal(str(ask))
        paid = (base * (Decimal(10000 + bps) / Decimal(10000)))
        return str(paid.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    except Exception:                                     # pragma: no cover - 坏输入
        return "—"


def read_fee_snapshot(store: object) -> tuple[int, str, str]:
    """读本机缓存的服务端费率快照；读不到/坏值回退默认策略（返回 bps, mode, source）。"""
    default = (SERVICE_FEE_BPS, "add", SERVICE_FEE_SOURCE)
    if store is None:
        return default
    try:
        raw = store.get_kv(FEE_SNAPSHOT_KV, None)
    except Exception:
        return default
    if not isinstance(raw, dict):
        return default
    bps = raw.get("fee_bps")
    if isinstance(bps, bool) or not isinstance(bps, int) or not 0 <= bps <= 10000:
        return default
    mode = raw.get("fee_mode")
    mode = str(mode).strip().lower() if isinstance(mode, str) and mode.strip() else "add"
    source = raw.get("source")
    source = str(source) if isinstance(source, str) and source else "server_metadata"
    return int(bps), mode, source
UPSTREAM_BID_REPORT_PATHS: tuple[str, ...] = (
    "/api/v1/schedule/quotes",
)
"""逐模型底价实际上行的路径（R8-F6）。

ask-settings（``POST /api/v1/user/provider/ask-settings/{model}``）不在本单：一次性上报
走契约 1.17.0 已有的 ``schedule/quotes`` 逐条 POST；预览/UI 不再把它算作「将上报」。
"""

RELAY_FLAG = "client.relay.enabled"
ATTEST_FLAG = "supply.attestation.enabled"
FLAG_REQUIRED_FIELDS: tuple[str, ...] = ("owner", "expire_at", "rollback_rule", "default")

# ── C7 周期复探开关（与 C8/M17 共用同一 FEATURE_FLAGS 登记表）
# ROUND3 / C-01b（Lead 授权）：**0.2.5 起默认开启**。理由：周期复探关闭时探针一过期就掉容量，
# 而 status 仍显示「接单=是」——两侧都不说人话（P6/E2E-12 的同一类缺陷）。默认关闭是
# 「保守」但事实上让默认安装的供方 15 min 后必然 0 容量，只能靠人工 `djb upstream probe`。
# 显式关闭仍是**真开关**：config `feature_flags[<name>]=false`、或环境变量
# `DJB_FLAG_CLIENT_PROBE_PERIODIC_ENABLED=false`（见 config.feature_flag）都能一键停。
FEATURE_FLAGS["client.probe.periodic.enabled"] = {
    "default": True,
    "owner": "client-seat",
    "expire_at": "2027-06-30T00:00:00+08:00",
    "rollback_rule": "环境变量 DJB_FLAG_CLIENT_PROBE_PERIODIC_ENABLED=false 或配置 "
                     "feature_flags[\"client.probe.periodic.enabled\"]=false（djb flags --disable）"
                     "即停周期复探，只保留手动 probe（djb upstream probe），公告按已存 "
                     "last_probe_at 判新鲜；或 git revert 本提交",
    "description": "客户端周期复探（L2/L3），0.2.5 起默认开启（显式关闭仍生效）；2026-11-09 复核：续期至 2027-06-30（原 2026-12-15 会在 12-16 静默 fail-closed，见 reports/RLS-20261109-CLIENT-025/DECISION-PROBE-FLAG-RENEWAL.md）",
}
PROBE_FLAG_PERIODIC = "client.probe.periodic.enabled"

# ── 报价发布开关（CR-20261106-OFFICIAL-SUPPLY-01；默认关闭 + 三字段）
# 回滚路径就是这一条：置 false → daemon 报价环停发、CLI publish 拒发，
# 已发报价 ≤ TTL（2 × 周期）自然过期，无残留、无需迁移。
FEATURE_FLAGS["client.quotes.publish.enabled"] = {
    "default": False,
    "owner": "client-seat",
    "expire_at": "2027-06-30",
    "rollback_rule": "关闭 → 停发新报价（daemon 报价环不启动、CLI publish 拒发）；"
                     "已发报价 ≤ TTL 自然过期，不改账本、无残留",
    "description": "客户端周期报价发布（design/17 §15；TTL=2×周期），默认关闭",
}
QUOTES_FLAG = "client.quotes.publish.enabled"

# ─────────────────────────────────────────────────────────── C10c 出站长轮询通道
# 口径：客户端不开放入站端口，主动长轮询平台取 job → 调本机 127.0.0.1 镜像端点执行 →
# 回传结果。**0.2.4 起默认开启**（P4 / E2E-04：默认关闭时云端派单必然 150 s 超时 →
# 503，而客户端 status 还显示「接单=是」，两侧都不说人话）。
# 显式关闭仍然是**真开关**：本地显式写盘 false 优先于服务端 ``channel_required``（P4 落点 B），
# 所以 rollback_rule 里的命令在任何时候都能一键停通道。
FEATURE_FLAGS["client.channel.enabled"] = {
    "default": True,
    "owner": "client-seat",
    "expire_at": "2027-06-30",
    "rollback_rule": ("显式写盘 false 即停长轮询、退回无通道模式（已取 job 尽力回传后停止；"
                      "本地显式关闭优先于服务端 channel_required）。"
                      "回滚=djb flags --disable client.channel.enabled + 重启 daemon"),
    "description": ("客户端出站长轮询通道（C10c）：平台下发 job、本机执行、回传结果；"
                    "0.2.4 起默认开启（显式关闭仍生效）"),
}
CHANNEL_FLAG = "client.channel.enabled"
CHANNEL_POLL_PATH = "/api/v1/node/channel/poll"
"""平台长轮询端点（spec 侧由 C10a/b 落地；客户端只消费）。"""
CHANNEL_RESULT_PATH = "/api/v1/node/channel/result"
CHANNEL_POLL_WAIT_S = 25
"""长轮询 wait_s（服务端最多挂起该秒数；204 = 无 job）。"""
CHANNEL_POLL_TIMEOUT_S = 35
"""poll 的客户端超时：wait_s + 10s 网络余量。"""
CHANNEL_BACKOFF_S: tuple[int, ...] = (1, 5, 30)
"""poll 失败退避序列（秒）：用尽后停在最后一档，不退出。"""
CHANNEL_RESULT_TIMEOUT_S = 20
CHANNEL_RESULT_ATTEMPTS = 2
"""结果回传尝试次数（幂等键 = job_id；重复提交由服务端判 duplicate）。"""
CHANNEL_RESULT_RETRY_S = 1
CHANNEL_JOB_TIMEOUT_DEFAULT_S = 120
"""job 未给 timeout_s 时的默认上限。"""
CHANNEL_JOB_TIMEOUT_MAX_S = 300
"""本地执行上限：超过即截断（单在途，不能把 poll 主循环拖死）。"""
CHANNEL_JOB_TIMEOUT_MIN_S = 1
CHANNEL_BODY_FIELDS: tuple[str, ...] = ("model", "messages", "max_tokens", "temperature",
                                        "stop")
"""转发给本机镜像端点的字段白名单（不透传未知字段，避免把平台注入物带到上游）。"""
CHANNEL_STOP_JOIN_S = 5
"""daemon 停止时等待通道线程的秒数。"""
CHANNEL_STATUS_KINDS: tuple[str, ...] = ("idle", "polling", "executing", "stopping")
CHANNEL_REQUIRED_KV = "channel"
"""服务端通道协商（心跳 ``channel_required``）的落盘位置（store kv）：

写 ``{"required": bool, "at": iso}``。落盘而不是只留内存：进程重启后
服务端的要求依然成立，否则「服务端要通道 / 客户端重启就不开了」又回到 E2E-04。
"""

# ─────────────────────────────────────────────────────────── M18b 客户端模型 / tokenizer 同步
# 口径：客户端拉取服务端**签名 bundle**（版本 + payload_hash + TTL），校验后热应用本地
# 模型元数据；无法本地支持的 tokenizer → unsupported，**不伪造精确 tokenizer、不装依赖**。
# 失败一律保留旧版（M18 §5「签名失败/回退版本 → 保留旧版并上报 sync_rejected」）。
FEATURE_FLAGS["client.model_sync.enabled"] = {
    "default": False,
    "owner": "client-seat",
    "expire_at": "2027-06-30",
    "rollback_rule": "关闭后停拉取、保留已应用版本（本地 model_sync.json 只读不删）",
    "description": "客户端模型/tokenizer 同步（M18b）：拉签名 bundle、校验后热应用，默认关闭",
}
MODEL_SYNC_FLAG = "client.model_sync.enabled"

# ─────────────────────────────────────────────────────────── S3 客户端建议价同步
# 口径：供方接入页要显示“云端建议价/来源”，由 daemon 拉取 414 同形 payload 并缓存到本机；
# 桌面只读本机缓存（不发网络）。失败保留旧缓存，不影响接单。
FEATURE_FLAGS["client.pricing_sync.enabled"] = {
    # 0.7.8（CHG-20261219-02 §17.1 / 图 01·05）：默认开 → 云端建议价才显示（#5）。
    "default": True,
    "owner": "client-seat",
    "expire_at": "2027-06-30",
    "rollback_rule": "关闭后停拉取、保留本机已缓存建议价（不清 kv）",
    "description": "客户端建议价同步（S3）：拉 node/pricing/suggested，缓存来源与逐模型建议价",
}
PRICING_SYNC_FLAG = "client.pricing_sync.enabled"
PRICING_SYNC_PATH = "/api/v1/node/pricing/suggested"
PRICING_SYNC_KV = "rc14/pricing_source"
PRICING_SYNC_MODELS_KV = "rc14/suggested_prices"
PRICING_SYNC_INTERVAL_S = 10 * 60
PRICING_SYNC_TIMEOUT_S = 15
PRICING_SYNC_STOP_JOIN_S = 5
MODEL_CATALOG_PATH = "/api/v1/node/model-catalog"
MODEL_SYNC_STATE_PATH = "/api/v1/node/model-sync/state"
MODEL_SYNC_FILE = "model_sync.json"
"""本地已应用 bundle（原子写、0600；只存元数据，不存正文/凭据）。"""
MODEL_SYNC_SCHEMA = 1
MODEL_SYNC_INTERVAL_S = 15 * 60
"""周期拉取间隔（M18 §5：启动 + 每 15 min）。"""
MODEL_SYNC_BACKOFF_S: tuple[int, ...] = (60, 300, 900, 1800)
"""拉取失败退避（秒）：用尽停在最后一档，不退出、不影响接单。"""
MODEL_SYNC_TIMEOUT_S = 20
MODEL_SYNC_STATE_TIMEOUT_S = 15
MODEL_SYNC_STOP_JOIN_S = 5
MODEL_SYNC_FIELDS: tuple[str, ...] = ("vendor", "canonical", "aliases", "context_window",
                                      "tokenizer_family", "tokenizer_version",
                                      "tokenizer_hash", "effective_at")
"""bundle 里每个模型必须携带的字段（缺 canonical 的条目整条丢弃）。"""
MODEL_SYNC_KNOWN_TOKENIZERS: tuple[str, ...] = ("tiktoken", "openai", "cl100k_base",
                                               "o200k_base", "heuristic")
"""本地**有实现**的 tokenizer family（其余一律 unsupported，计数标 estimated）。"""
MODEL_SYNC_ERROR_CLASSES: tuple[str, ...] = (
    "version_invalid", "version_regression", "hash_mismatch", "expired",
    "signature_invalid", "payload_invalid", "not_modified", "fetch_failed",
)
MODEL_SYNC_DRIFT_FIELDS: tuple[str, ...] = ("tokenizer_family", "tokenizer_version",
                                            "tokenizer_hash", "context_window")
"""漂移只比这几项（其余字段变化不算漂移，避免噪声）。"""

# ─────────────────────────────────────────────────────────── C16 客户端消息中心
# 口径：服务端下发**站内信**（severity/category/template_key/payload），客户端本地存一份，
# 支持未读、已读、ack、离线补拉与离线读态重试；**只存元数据，不存正文/凭据**。
# 默认关闭；S2 测试网用环境变量 DJB_NOTIFY=1 显式激活（不做 GUI，只提供数据层）。
FEATURE_FLAGS["client.notifications.enabled"] = {
    "default": False,
    "owner": "client-seat",
    "expire_at": "2027-06-30",
    "rollback_rule": "关闭后停拉取、保留本地消息与待补发读态（本地只读不删）",
    "description": "客户端消息中心（C16）：拉取站内信、未读/已读/ack、离线补拉，默认关闭",
}
# M3：把机器画像（CPU/内存/磁盘/GPU/tokens-s）加性地带进心跳，供云端算力视图展示。
# 纯加性字段（cloud 侧忽略未知键），但**默认关**：先由 E2E 显式打开验证，再谈默认开。
MACHINE_PROFILE_FLAG = "client.machine_profile.report"
FEATURE_FLAGS[MACHINE_PROFILE_FLAG] = {
    "default": False,
    "owner": "client-seat",
    "expire_at": "2027-06-30",
    "rollback_rule": "关闭即心跳不再携带 machine 字段（云端忽略该字段，历史数据无需迁移）；"
                     "本地 djb machine / djb status / 诊断包展示不受影响",
    "description": "心跳上报机器画像（加性字段 machine：cpu/memory/disk/gpu/benchmark 摘要）",
}

# G10：更新验签的 test-only mock 分支（默认关闭；必须 DJB_ENV=test + 显式密钥）
FEATURE_FLAGS[UPDATE_MOCK_FLAG] = {
    "default": False,
    "owner": "client-seat",
    "expire_at": "2027-06-30",
    "rollback_rule": "关闭即回到内置公钥验签（唯一信任锚）；mock 不产生任何持久状态，"
                     "已安装版本与回滚点不变",
    "description": "自动更新验签的 test-only HMAC mock（必须同时满足 DJB_ENV=test + "
                   "显式 DJB_UPDATE_SIGNING_KEY）；默认关闭，生产永远走内置 Ed25519 公钥",
}

NOTIFICATIONS_FLAG = "client.notifications.enabled"
NOTIFICATIONS_ENV = "DJB_NOTIFY"
"""S2 测试网显式激活开关（值 "1" 生效；不改变 facts 里的默认关闭定义）。"""
NOTIFICATIONS_PATH = "/api/v1/node/notifications"
# G4：路径口径以 spec 1.2.13 / openapi.yaml 为准 —— `/api/v1/node/notifications/unread_count`
# 是**下划线**。原来写成 `unread-count`（连字符）→ 服务端 100% 404 → 未读角标永远像
# 「没有新消息」。同文件的 read / ack 两条路径本来就对得上，只有这一条是手写常量漏测。
NOTIFICATIONS_UNREAD_PATH = "/api/v1/node/notifications/unread_count"
NOTIFICATIONS_UNREAD_FIELDS: tuple[str, ...] = ("unread", "unread_count")
"""未读数响应字段（按优先级读取）。

spec `NodeNotificationUnread` 的 required 字段是 ``unread``（cloud 实际就回 `{"unread": n}`）；
``unread_count`` 作为 tolerant reader 的回退（早期客户端口径 / 旧网关）。两者都没有 → None，
**不猜 0**（猜 0 等于把「拿不到」伪装成「没有新消息」，正是 G4 的用户可感知症状）。
"""
NOTIFICATIONS_DB = "notifications.db"
"""本地消息库（独立 SQLite 文件，不动 state.db 的 schema 版本）。"""
NOTIFICATIONS_SCHEMA_VERSION = 1
NOTIFICATIONS_DEFAULT_LIMIT = 50
NOTIFICATIONS_MAX_LIMIT = 200
NOTIFICATIONS_SYNC_TIMEOUT_S = 20
NOTIFICATIONS_ACTION_TIMEOUT_S = 15
NOTIFICATIONS_INTERVAL_S = 15 * 60
"""周期同步间隔（启动即拉一次，之后每 15 min）。"""
NOTIFICATIONS_BACKOFF_S: tuple[int, ...] = (60, 300, 900, 1800)
NOTIFICATIONS_STOP_JOIN_S = 5
NOTIFICATIONS_RETENTION_DAYS = 180
"""本地保留天数（超过即 prune；服务端另有保留策略）。"""
NOTIFICATIONS_MAX_PENDING = 500
"""离线读态队列上限（超过丢最旧，避免无界增长）。"""
NOTIFICATIONS_SEVERITIES: tuple[str, ...] = ("P0", "P1", "P2")
NOTIFICATIONS_ACTIONS: tuple[str, ...] = ("read", "ack")

# UI-NODE: local tray control is opt-in; expiry enforced at every action boundary.
FEATURE_FLAGS["client.tray.control.enabled"] = {
    # 0.7.8（CHG-20261219-02 §17.1 / 图 10）：默认开 → 「暂停接单」主路径直接可点（#10）。
    "default": True,
    "owner": "client-seat",
    "expire_at": "2027-06-30",
    "rollback_rule": "关闭后托盘暂停/恢复退回命令指南；不改变 daemon 状态，不写离线偏好",
    "description": "托盘用户确认后暂停/恢复；先读状态、独立回读、到期强制关闭",
}

# IPC-WIN-001: opt-in local named-pipe transport; runtime checks enforce UTC expiry.
FEATURE_FLAGS["client.ipc.windows.enabled"] = {
    # 首发默认开启（决策人 2026-11-05 拍板；批准记录 ops/release/LAUNCH-ENV-CONSTRAINTS-2026-11-05.md §7）。
    # 这是对「特性开关默认关闭」的唯一显式例外：owner/expire_at/rollback_rule 三字段齐全，
    # 关掉即回到「控制不可用 + 可行动提示」，不退回 TCP、不改 daemon 运行偏好。
    "default": True,
    "owner": "client-seat",
    "expire_at": "2027-06-30",
    "rollback_rule": ("关闭Windows命名管道控制并显示不可用；不退TCP/不更改daemon运行偏好。回滚=成对改动：default→False 且 ipc_windows.py 的 tripwire 判据改回 `is not False`（只改一处=半截回滚：tripwire 会 fail closed，所有 Windows 控制用例会以「开关不可用」skip）"),
    "description": "Windows同SID/session/integrity安全命名管道；不解禁GUI托盘控制",
}

# ─────────────────────────────────────────────────────────── 多 plan 组（组内自动切换 + 组级预算）
# 口径：一条上游 = 一个 plan。多个 plan 先分组（组级共享预算，日/月上限，NULL=不限），
# 组按 priority 升序，组内按成员 priority 升序（同档按 weight 加权随机）依次尝试；
# 组预算耗尽 / 全部失败 → 用下一组。**默认关闭**；关闭时 /v1/chat/completions 走原来的
# 单上游 route() 路径，行为与接入前一致（plan_router 都不会被调用）。
FEATURE_FLAGS["plan.groups"] = {
    "default": False,
    "owner": "plan-groups",
    "expire_at": "2027-06-30",
    "rollback_rule": "关闭（默认即关）→ /v1/chat/completions 退回单上游 route() 路径，"
                     "plan_router 不被调用、不记账；plan_groups / plan_group_members 表与"
                     " spent_* / unknown_usage_count 数据只读保留，不删除、不改写；"
                     "本地库版本只前进（v4），回退安装旧客户端会被拒绝，故回滚动作只关开关",
    "description": "多 plan 组：组内按 priority 自动切换、组级共享日/月预算，默认关闭",
}
PLAN_GROUPS_FLAG = "plan.groups"

# ─────────────────────────────────────────────────────────── djb_effort → 上游思考强度
# 口径（INTEGRITY-REVIEW-20261117 §6 / CR-20261117-AUDIT-FOLLOWUP）：
# 平台 djb_effort（minimal/low/medium/high）此前只回显 X-DJB-Effort 诊断头，
# 不改上游生成参数（空转）。打开本开关后，通道 job 里的 djb_effort 会被映射成
# 上游 reasoning_effort（OpenAI 兼容系）真实生效。
# **默认关闭**；两端（cloud gateway.effort_upstream + 本开关）都打开才生效。
# Anthropic 线不做映射：thinking.budget_tokens 需要模型目录按 slug 下发的真实
# token 数（v0.3 Q9 欠账），没有目录就不编数（不虚标）。
FEATURE_FLAGS["upstream.reasoning_effort.enabled"] = {
    "default": False,
    "owner": "client-seat",
    "expire_at": "2027-06-30",
    "rollback_rule": ("djb flags --disable upstream.reasoning_effort.enabled + 重启 daemon"
                      " → 通道 job 不再向上游转发 reasoning_effort，body 与打开前逐字节"
                      "一致；平台侧 gateway.effort_upstream 关闭即可整体回滚，无数据残留"),
    "description": ("通道 job 的 djb_effort 映射为上游 reasoning_effort（OpenAI 兼容系），"
                    "默认关闭；Anthropic 线待模型目录（Q9）后接入"),
}
REASONING_EFFORT_FLAG = "upstream.reasoning_effort.enabled"
#: djb_effort 四档 → OpenAI reasoning_effort 合法值（1:1；auto 不映射）
EFFORT_TO_REASONING: dict[str, str] = {
    "minimal": "minimal", "low": "low", "medium": "medium", "high": "high",
}

# 注意：尝试次数上限与冷却秒数只在 djb_node/plan_router.py 里定义一份
# （MAX_ATTEMPTS / AUTH_COOLDOWN_S），这里不再复制，避免两处漂移。
