# SPDX-License-Identifier: Apache-2.0
"""逐模型底价（RC14 I/J）：本地账本 + 预览 + 上报闸门。

背景（报告 §I/J 的客户投诉）：一个 Key 后面挂着 20+ 个模型，客户端却只能给**整个上游**
一个价，而且 0 会被云端 ``SKIP_ZERO_PRICE`` 静默丢掉——客户填了 0 以为「白送能换量」，
结果模型根本没进报价。所以：

* 底价按**模型**存，最小 ``0.01``（0 在本地就拦下并说清原因，不发出去等云端静默丢弃）；
* 本地账本落在本机 sqlite 的 kv 表（**不含凭据**），键 ``rc14/model_bids``；

* R8-F6（2026-11-24）：**一次性上报**（桌面按钮）点击 + 确认后按本账本价逐模型
  ``POST /api/v1/schedule/quotes``（到期撤下、不自动续报），**不受** flag
  ``client.upstream.bid_report.enabled`` 限制——该 flag 只管 daemon 自动续报；
  flag **开**时 daemon/CLI 也读本账本价（与手动同源，避免两套价互相顶版本），
  flag **关**时维持 ``ModelEntry.min_price`` 的旧口径（rollback_rule 成立）。
* **自动续报**仍由 daemon 负责且默认关闭；两条路共用一本账本价，绝不假成功。
* ``preview()`` 给出「将上报什么」的确定性形状（契约字段名以 CHG §2 为准），
  便于客户核对，也便于测试断言「预览 == 本地账本」。
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping

from . import facts

#: 本地账本的 kv 键（值形状：``{"version": 1, "bids": {model: {"min_price": "0.35"}}}``）
BIDS_KV_KEY = "rc14/model_bids"
#: v2：逐模型三价（miss/hit/out）。v1 旧账本读时三价都映射成 min_price，写时升 v2；
#: 云端/旧客户端仍读 ``min_price``（= max(miss,out) 向上取整到分），降级不丢价。
BIDS_SCHEMA_VERSION = 2

#: 成交模式（原始设计）：设一个**最低价**，撮合到的最优价 ≥ 最低价就成交。
#: 账本里显式记下来，方便以后加别的模式（如封顶价 ``fixed``）而不改历史数据。
MODE_AUTO_BEST = "auto_best"
#: 缺 mode 的老账本按这个解释（向后兼容，不迁移数据）。
DEFAULT_MODE = MODE_AUTO_BEST

#: 最小申报价（USD / 百万 token）。``0`` 会被云端 ``SKIP_ZERO_PRICE`` 静默丢掉。
MIN_PRICE = Decimal("0.01")
#: 整数位上限（云端 ``ask_min`` 口径：整数 ≤ 7 位）
MAX_INT_DIGITS = 7
#: 单价格最多两位小数（旧 UI / 云端旧字段）
MAX_DECIMALS = 2
#: 三价最多六位小数（micro-USD / 1M）
MAX_MICRO_DECIMALS = 6

PRICE_RE = re.compile(r"^[0-9]+(\.[0-9]+)?$")
MODEL_ID_RE = re.compile(r"^[A-Za-z0-9._:/@+\-]{1,128}$")

ERROR_EMPTY = "填一个价格，或这行留空表示不提供"
ERROR_ZERO = "0 等于白送，至少填 0.01（云端会把 0 当「未申报」直接跳过）"
ERROR_FORMAT = "价格只能是数字，最多两位小数"
ERROR_TOO_BIG = "价格太大（整数最多 7 位）"
ERROR_MODEL = "模型 id 只能用字母数字和 ._:/@+-，例如 gpt-4o-mini"


def normalize_model(model: Any) -> str:
    """模型 id 规范化：去空白；非法就抛 ValueError（调用方转成可读文案）。"""
    text = str(model or "").strip()
    if not MODEL_ID_RE.match(text):
        raise ValueError(ERROR_MODEL)
    return text


def parse_price(text: Any) -> Decimal:
    """把用户输入的价格解析成 ``Decimal``（>0、≤2 位小数、整数 ≤7 位）。

    空串 = 「不提供这个模型」→ 抛 :class:`ValueError`，调用方据此**删除**该行，
    而不是写 0（写 0 只会在云端被静默丢掉，客户以为填了）。
    """
    raw = str(text or "").strip()
    if not raw:
        raise ValueError(ERROR_EMPTY)
    if not PRICE_RE.match(raw):
        raise ValueError(ERROR_FORMAT)
    whole, _, frac = raw.partition(".")
    if len(frac) > MAX_DECIMALS:
        raise ValueError(ERROR_FORMAT)
    if len(whole.lstrip("0") or "") > MAX_INT_DIGITS:
        raise ValueError(ERROR_TOO_BIG)
    try:
        value = Decimal(raw)
    except InvalidOperation:                                # pragma: no cover - 正则已挡
        raise ValueError(ERROR_FORMAT) from None
    if value <= 0:
        raise ValueError(ERROR_ZERO)
    if value < MIN_PRICE:
        raise ValueError(ERROR_ZERO)
    return value.quantize(MIN_PRICE)


def parse_micro_price(text: Any, *, field: str = "价格", allow_zero: bool = True) -> Decimal:
    """三价输入：十进制字符串，最多 6 位小数；默认允许 0（免费/未设置）。

    ``out`` 由调用方要求 >0；``miss``/``hit`` 可以为 0（免费缓存或免费输入），
    但仍必须是十进制字符串，不接受 float。
    """
    raw = str(text if text is not None else "").strip()
    if not raw:
        raise ValueError(ERROR_EMPTY)
    if not PRICE_RE.match(raw):
        raise ValueError(ERROR_FORMAT + "（最多六位小数）")
    whole, _, frac = raw.partition(".")
    if len(frac) > MAX_MICRO_DECIMALS:
        raise ValueError(ERROR_FORMAT + "（最多六位小数）")
    if len(whole.lstrip("0") or "") > MAX_INT_DIGITS:
        raise ValueError(ERROR_TOO_BIG)
    try:
        value = Decimal(raw)
    except InvalidOperation:                                # pragma: no cover - 正则已挡
        raise ValueError(ERROR_FORMAT) from None
    if value < 0:
        raise ValueError(ERROR_ZERO)
    if value == 0 and not allow_zero:
        raise ValueError(ERROR_ZERO)
    return value


def format_micro_price(value: Any) -> str:
    """三价展示/存储：去掉尾随 0，最多 6 位；坏值给「—」。"""
    if value in (None, ""):
        return "—"
    try:
        decimal = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return "—"
    text = format(decimal.normalize(), "f")
    return text if text else "0"


def _compat_min_price(miss: Decimal, out: Decimal) -> str:
    """旧字段 ``min_price``：max(miss,out) 向上取整到分（旧解析器只收 2 位小数）。"""
    value = max(miss, out)
    cents = value.quantize(Decimal("0.01"), rounding="ROUND_CEILING")
    if cents <= 0:
        cents = MIN_PRICE
    return format_price(cents)


def format_price(value: Any) -> str:
    """账本里的价格原样展示（``0.35`` 不带 ``0.350`` 这种噪声）；坏值给「—」，绝不补 0。"""
    if value in (None, "", 0):
        return "—" if value in (None, "") else "0"
    try:
        decimal = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return "—"
    text = format(decimal.normalize(), "f")
    return text if text else "—"


class BidBook:
    """逐模型底价的本地账本（唯一写入口；不含凭据，只在本机 sqlite）。"""

    def __init__(self, store: Any = None) -> None:
        self.store = store

    # ── 读
    def load(self) -> dict[str, dict[str, Any]]:
        if self.store is None:
            return {}
        raw = self.store.get_kv(BIDS_KV_KEY, None)
        if not isinstance(raw, Mapping):
            return {}
        bids = raw.get("bids")
        if not isinstance(bids, Mapping):
            return {}
        out: dict[str, dict[str, Any]] = {}
        for model, item in bids.items():
            if not isinstance(item, Mapping):
                continue
            try:
                price = parse_price(item.get("min_price"))
            except ValueError:
                continue                    # 坏数据不猜：宁可不展示，也不写一个假价
            out[str(model)] = {"min_price": format_price(price)}
        return out

    def load_vectors(self) -> dict[str, dict[str, str]]:
        """读三价（v2）；v1 旧行三价都等于 ``min_price``，不丢价。

        返回 ``{model: {price_in_cache_miss, price_in_cache_hit, price_out, min_price}}``。
        坏行跳过（不猜），与 :meth:`load` 同一条纪律。
        """
        if self.store is None:
            return {}
        raw = self.store.get_kv(BIDS_KV_KEY, None)
        bids = raw.get("bids") if isinstance(raw, Mapping) else None
        if not isinstance(bids, Mapping):
            return {}
        out: dict[str, dict[str, str]] = {}
        for model, item in bids.items():
            if not isinstance(item, Mapping):
                continue
            try:
                legacy = parse_price(item.get("min_price"))
                miss = parse_micro_price(item.get("price_in_cache_miss", legacy),
                                         field="price_in_cache_miss")
                hit = parse_micro_price(item.get("price_in_cache_hit", legacy),
                                        field="price_in_cache_hit")
                out_price = parse_micro_price(item.get("price_out", legacy),
                                              field="price_out", allow_zero=False)
                if hit > miss:
                    continue
            except ValueError:
                continue
            out[str(model)] = {
                "price_in_cache_miss": format_micro_price(miss),
                "price_in_cache_hit": format_micro_price(hit),
                "price_out": format_micro_price(out_price),
                "min_price": format_price(legacy),
            }
        return out

    def vector_prices(self) -> dict[str, dict[str, str]]:
        """给 ``quotes.plan_quotes`` 的三价覆盖表（不含 min_price 兼容字段）。"""
        return {model: {key: item[key] for key in
                        ("price_in_cache_miss", "price_in_cache_hit", "price_out")}
                for model, item in self.load_vectors().items()}

    def price_of(self, model: str) -> str:
        return str((self.load().get(str(model)) or {}).get("min_price") or "")

    def prices(self) -> dict[str, str]:
        """扁平价格覆盖表（``{model: "0.35"}``），给 ``quotes.plan_quotes(prices=…)``。"""
        return {str(model): str(item["min_price"])
                for model, item in self.load().items()}

    def mode_of(self, model: str) -> str:
        """这一行的成交模式；老账本没有 mode 就是 ``auto_best``。

        刻意**不放进** :meth:`load` 的返回形状：``load()`` 是对外契约（UI/测试都按
        ``{model: {"min_price": str}}`` 读），mode 是后加的旁路信息，从原始 kv 读。
        """
        if self.store is None:
            return DEFAULT_MODE
        raw = self.store.get_kv(BIDS_KV_KEY, None)
        bids = raw.get("bids") if isinstance(raw, Mapping) else None
        item = bids.get(str(model)) if isinstance(bids, Mapping) else None
        if not isinstance(item, Mapping):
            return DEFAULT_MODE
        return str(item.get("mode") or DEFAULT_MODE)

    # ── 写
    def set_prices(self, model: str, miss: Any, hit: Any, out: Any) -> dict[str, str]:
        """设一行三价；返回落盘后的三价（字符串）。空字符串 = 移除这一行。

        ``out`` 必须 >0；``hit <= miss``；三者都允许 0（除 out）。``min_price``
        兼容字段 = max(miss,out) 向上取整到分，旧云端/旧账本仍能读。
        """
        model_id = normalize_model(model)
        texts = [str(miss if miss is not None else "").strip(),
                 str(hit if hit is not None else "").strip(),
                 str(out if out is not None else "").strip()]
        if not any(texts):
            self.remove(model_id)
            return {}
        # 抽屉允许 miss/hit 留空（= 0，表示免费/没有缓存价）；out 必填且 >0。
        miss_d = parse_micro_price(texts[0] or "0", field="price_in_cache_miss")
        hit_d = parse_micro_price(texts[1] or "0", field="price_in_cache_hit")
        out_d = parse_micro_price(texts[2], field="price_out", allow_zero=False)
        if hit_d > miss_d:
            raise ValueError("缓存命中价不能高于未命中价")
        item = {
            "price_in_cache_miss": format_micro_price(miss_d),
            "price_in_cache_hit": format_micro_price(hit_d),
            "price_out": format_micro_price(out_d),
            "min_price": _compat_min_price(miss_d, out_d),
            "mode": DEFAULT_MODE,
        }
        bids = self.load_vectors()
        bids[model_id] = item
        self._save_vectors(bids)
        return {key: item[key] for key in ("price_in_cache_miss", "price_in_cache_hit",
                                           "price_out")}

    def set_price(self, model: str, text: Any) -> str:
        """设单价格（旧入口）：三价都写同一个值；空串 = 移除这一行。"""
        model_id = normalize_model(model)
        raw = str(text or "").strip()
        if not raw:
            self.remove(model_id)
            return ""
        price = parse_price(raw)
        written = self.set_prices(model_id, price, price, price)
        return written["price_out"]

    def remove(self, model: str) -> bool:
        model_id = str(model or "").strip()
        bids = self.load()
        existed = bids.pop(model_id, None) is not None
        if existed:
            self._save(bids)
        return existed

    def clear(self) -> None:
        self._save({})

    def _save_vectors(self, bids: Mapping[str, Mapping[str, Any]]) -> None:
        if self.store is None:
            raise RuntimeError("本机数据库不可用（没有 store）：底价无法保存")

        def _price(item: Mapping[str, Any], key: str) -> str:
            # 0 是合法三价（免费缓存/免费输入），不能用 ``or`` 把它吞成 legacy 价。
            value = item.get(key)
            if value is None or str(value).strip() == "":
                value = item["min_price"]
            return str(value)

        self.store.set_kv(BIDS_KV_KEY, {
            "version": BIDS_SCHEMA_VERSION,
            "bids": {str(model): {
                "min_price": str(item["min_price"]),
                "price_in_cache_miss": _price(item, "price_in_cache_miss"),
                "price_in_cache_hit": _price(item, "price_in_cache_hit"),
                "price_out": _price(item, "price_out"),
                "mode": str(item.get("mode") or DEFAULT_MODE),
            } for model, item in bids.items()},
        })

    def _save(self, bids: Mapping[str, Mapping[str, Any]]) -> None:
        """旧入口：只给 min_price 时三价写同值。"""
        self._save_vectors({model: {"min_price": str(item["min_price"]),
                                    "mode": str(item.get("mode") or DEFAULT_MODE)}
                            for model, item in bids.items()})

    # ── 预览与上报
    def report_payload(self, *, upstream_id: str = "",
                       include_vectors: bool = True) -> dict[str, Any]:
        """「将上报什么」的确定性形状（契约字段名以 CHG §2 / P9 为准）。

        ``models[]`` 每项 ``{model, min_price}``；``min_price`` 用字符串（钱不用 float 传）。
        没有底价时给空数组 + ``reason``，让 UI 说「还没有可上报的底价」，而不是发个空包。
        """
        bids = self.load_vectors()
        # 旧字段 models 保持 v1 形状（min_price），新字段 price_vectors 承载三价：
        # 这样旧测试/旧预览消费方逐字兼容，新上报器按 price_vectors 发三价。
        models = [{"model": model, "min_price": str(item["min_price"])}
                  for model, item in sorted(bids.items())]
        price_vectors = [{"model": model,
                          "price_in_cache_miss": str(item["price_in_cache_miss"]),
                          "price_in_cache_hit": str(item["price_in_cache_hit"]),
                          "price_out": str(item["price_out"])}
                         for model, item in sorted(bids.items())]
        payload: dict[str, Any] = {
            "schema": BIDS_SCHEMA_VERSION,
            "upstream_id": str(upstream_id or ""),
            "unit": "usd_per_mtok",
            "models": models,
            "paths": list(facts.UPSTREAM_BID_REPORT_PATHS),
        }
        if include_vectors:
            payload["price_vectors"] = price_vectors
        if not models:
            payload["reason"] = "no_bid"
        return payload


def report_enabled(config: Any) -> bool:
    """**自动续报**闸门（默认关闭）：flag 三字段齐全、到期强制关，求值走 config.feature_flag。

    R8-F6 决策：一次性上报**不读**这个 flag（那是显式点击 + 确认的一次性动作）；
    它只决定 daemon/CLI 的自动环是否开启、以及自动环是否读本账本价。默认值保持
    `False`，不因本次功能调整。
    """
    from .config import feature_flag

    return bool(feature_flag(config, facts.UPSTREAM_BID_FLAG))


def report_blocker(config: Any) -> str:
    """配置级阻断文案（空串 = 可以发起一次性上报）。

    一次性上报已不再受自动续报 flag 约束（R8-F6），因此这里通常为空；
    「未绑定 / 没有底价 / 正在上报」这些**实时**阻断由视图层按当前快照给具体原因。
    保留本函数是为了调用方接口稳定（datasource 的底价区块仍读它）。
    """
    if config is None:
        return "本机配置读不到：无法确认网关地址（底价只保存在本机，未上报）"
    return ""


def auto_report_prices(store: Any, config: Any) -> dict[str, str] | None:
    """**自动续报**用的价格覆盖：flag 开 → 本机账本价；flag 关 → None（回落上游价）。

    只该被 daemon 报价环和 CLI ``quotes`` 调用。桌面的一次性上报**永远**用账本价
    （它本身就是「上报逐模型底价」），不经过这个函数，也不看 flag。
    账本读不到时返回 None（宁可回到旧口径，也不让报价环整轮失败）。
    """
    if not report_enabled(config):
        return None
    try:
        return BidBook(store).prices()
    except Exception:                                   # 库坏了：回落上游价，不拖垮报价
        return None
