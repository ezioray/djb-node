# SPDX-License-Identifier: Apache-2.0
"""CL-P1-07 / CL-P2-02（0.6.3）：本地 EIP-55 校验（纯标准库 Keccak-256）。

真机事故：客户把大小写混错的 Polygon 地址粘进来，客户端只查 ``0x`` + 40 hex，
于是「保存成功 → 提交云端 → 云端 400」，客户以为是网络问题反复重试。0.6.3 起在
本机就把 checksum 错的地址拦下（Agent A.3 / A.4）。

不依赖第三方加密包：NAS 的 venv 里没有 ``Crypto`` / ``eth_utils`` / ``sha3``，
所以这里用纯 Python Keccak 并钉住公开测试向量；实现变慢/写错会立刻红。
"""
from __future__ import annotations

import pytest

from djb_node.desktop import access, eip55

# EIP-55 官方测试地址（https://eips.ethereum.org/EIPS/eip-55）
EIP55_VECTORS = (
    "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed",
    "0xfB6916095ca1df60bB79Ce92cE3Ea74c37c5d359",
    "0xdbF03B407c01E7cD3CBea99509d93f8DDDC8C6FB",
    "0xD1220A0cf47c7B9Be7A2E6BA89F429762e7b9aDb",
)


def test_keccak256_known_vectors():
    assert (eip55.keccak256(b"").hex()
            == "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470")
    assert (eip55.keccak256(b"abc").hex()
            == "4e03657aea45a94fc7d47ba826c8d667c0d1e6e33a64a036ec44f58fa12d6c45")


def test_checksum_matches_all_eip55_vectors():
    for address in EIP55_VECTORS:
        assert eip55.to_checksum_address(address) == address
        assert eip55.is_checksum_address(address) is True
        assert eip55.validate_evm_address(address) == address


def test_lower_and_upper_are_accepted_and_normalized():
    for address in EIP55_VECTORS:
        assert eip55.validate_evm_address(address.lower()) == address
        assert eip55.validate_evm_address("0x" + address[2:].upper()) == address


def test_wrong_checksum_is_rejected_before_any_network_call():
    broken = EIP55_VECTORS[0][:-1] + ("d" if EIP55_VECTORS[0][-1] != "d" else "e")
    assert eip55.is_checksum_address(broken) is False
    with pytest.raises(ValueError, match="EIP-55"):
        eip55.validate_evm_address(broken)


@pytest.mark.parametrize("value", [
    "", "0x", "0x1234", "not-an-address",
    "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAe",       # 少一位
    "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAedd",     # 多一位
    "5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed",        # 缺 0x
])
def test_malformed_evm_addresses_are_rejected(value):
    if value == "":
        assert eip55.validate_evm_address(value) == ""
        return
    with pytest.raises(ValueError):
        eip55.validate_evm_address(value)


def test_payout_address_rejects_trc20_explicitly():
    with pytest.raises(ValueError, match="TRC20 暂不支持"):
        access.validate_payout_address("TQn9Y2khhvnJv8rKdT9jXb1sVJg8J3f7dQ")


def test_payout_address_returns_canonical_checksum():
    lower = EIP55_VECTORS[1].lower()
    assert access.validate_payout_address(lower) == EIP55_VECTORS[1]


def test_old_trc20_config_still_reads_but_new_save_is_blocked():
    """接口只加不改：老配置读取/展示继续兼容 TRC20；保存时由 controller 走新口径。"""
    old = access.AccessConfig(usdt_address="TQn9Y2khhvnJv8rKdT9jXb1sVJg8J3f7dQ")
    assert old.validate() is None                       # 读取兼容，不把老配置变砖
    assert old.field_errors() == {}
    with pytest.raises(ValueError, match="Polygon"):
        access.validate_payout_address(old.usdt_address)
