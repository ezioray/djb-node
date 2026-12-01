# SPDX-License-Identifier: Apache-2.0
"""EIP-55 地址校验（纯 stdlib，零第三方依赖）。

客户端 0.6.3 / CL-P1-07、CL-P2-02 需要在本机判断「混合大小写的 0x 地址是否
checksum 正确」，而 EIP-55 用的是 **Keccak-256**（不是 NIST SHA3-256，两者 padding
不同），标准库 ``hashlib.sha3_256`` 不能替代。客户端安装包不引入 ``pycryptodome`` /
``eth-utils`` 这类大依赖，所以这里带一份最小 Keccak-f[1600] 实现，并用公开测试向量
钉死（见 ``tests/test_desktop_eip55.py``）。

边界：
* 只做地址规范化/校验，不签名、不碰私钥；
* 全小写地址无法校验 checksum（EIP-55 本身如此），由调用方决定是否二次确认；
* 错误消息只说格式/校验和，不回显原始私密内容（地址是公开信息，可以显示）。
"""
from __future__ import annotations

import re

__all__ = [
    "EVM_ADDRESS_RE",
    "is_checksum_address",
    "keccak256",
    "to_checksum_address",
    "validate_evm_address",
]

#: ``0x`` + 40 位 hex（大小写都收；checksum 单独判）
EVM_ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")

# Keccak-f[1600] 轮常量（24 轮）
_RC = (
    0x0000000000000001, 0x0000000000008082, 0x800000000000808A, 0x8000000080008000,
    0x000000000000808B, 0x0000000080000001, 0x8000000080008081, 0x8000000000008009,
    0x000000000000008A, 0x0000000000000088, 0x0000000080008009, 0x000000008000000A,
    0x000000008000808B, 0x800000000000008B, 0x8000000000008089, 0x8000000000008003,
    0x8000000000008002, 0x8000000000000080, 0x000000000000800A, 0x800000008000000A,
    0x8000000080008081, 0x8000000000008080, 0x0000000080000001, 0x8000000080008008,
)

#: ρ 旋转偏移，按 state[x][y] 索引
_ROT = (
    (0, 36, 3, 41, 18),
    (1, 44, 10, 45, 2),
    (62, 6, 43, 15, 61),
    (28, 55, 25, 21, 56),
    (27, 20, 39, 8, 14),
)

_MASK64 = (1 << 64) - 1
_RATE = 136          # Keccak-256 的 rate（字节）


def _rotl64(value: int, shift: int) -> int:
    shift %= 64
    if shift == 0:
        return value & _MASK64
    return ((value << shift) | (value >> (64 - shift))) & _MASK64


def _keccak_f1600(state: list[list[int]]) -> None:
    """就地做 24 轮 Keccak-f[1600]（state 是 5×5 的 64 位 lane）。"""
    for rnd in range(24):
        # θ：列奇偶校验
        c = [state[x][0] ^ state[x][1] ^ state[x][2] ^ state[x][3] ^ state[x][4]
             for x in range(5)]
        d = [c[(x - 1) % 5] ^ _rotl64(c[(x + 1) % 5], 1) for x in range(5)]
        for x in range(5):
            dx = d[x]
            for y in range(5):
                state[x][y] ^= dx
        # ρ + π：旋转后搬到 B[y][2x+3y]
        b = [[0] * 5 for _ in range(5)]
        for x in range(5):
            for y in range(5):
                b[y][(2 * x + 3 * y) % 5] = _rotl64(state[x][y], _ROT[x][y])
        # χ：非线性
        for x in range(5):
            for y in range(5):
                state[x][y] = b[x][y] ^ ((~b[(x + 1) % 5][y]) & b[(x + 2) % 5][y])
        # ι：轮常量
        state[0][0] ^= _RC[rnd]


def keccak256(data: bytes) -> bytes:
    """Keccak-256（以太坊口径）：返回 32 字节摘要。"""
    payload = bytes(data)
    pad_len = _RATE - (len(payload) % _RATE)
    if pad_len == 1:
        payload += b"\x81"
    else:
        payload += b"\x01" + b"\x00" * (pad_len - 2) + b"\x80"
    state = [[0] * 5 for _ in range(5)]
    for offset in range(0, len(payload), _RATE):
        block = payload[offset:offset + _RATE]
        for i in range(_RATE // 8):
            lane = int.from_bytes(block[i * 8:(i + 1) * 8], "little")
            state[i % 5][i // 5] ^= lane
        _keccak_f1600(state)
    out = bytearray()
    for i in range(4):                       # 32 字节 = 4 个 lane
        out += state[i % 5][i // 5].to_bytes(8, "little")
    return bytes(out)


def to_checksum_address(address: str) -> str:
    """把任意大小写的 0x 地址转成 EIP-55 checksum 形式；格式不对抛 ``ValueError``。"""
    text = str(address or "").strip()
    if not EVM_ADDRESS_RE.match(text):
        raise ValueError("Polygon（ERC20）地址应为 0x 开头 42 位十六进制")
    body = text[2:].lower()
    digest = keccak256(body.encode("ascii")).hex()
    checksummed = "".join(
        ch.upper() if ch.isalpha() and int(digest[index], 16) >= 8 else ch
        for index, ch in enumerate(body)
    )
    return "0x" + checksummed


def is_checksum_address(address: str) -> bool:
    """是否**已经**是合法的 EIP-55 checksum 形式（全小写/全大写不算通过）。"""
    text = str(address or "").strip()
    if not EVM_ADDRESS_RE.match(text):
        return False
    body = text[2:]
    letters = [ch for ch in body if ch.isalpha()]
    if not letters or all(ch.islower() for ch in letters) or all(ch.isupper() for ch in letters):
        return False
    return to_checksum_address(text) == text


def validate_evm_address(address: str) -> str:
    """校验 Polygon/EVM 地址并返回 checksum 规范形式。

    * 空串原样返回（字段可清空）；
    * 非 ``0x`` + 40 hex → ``ValueError``（TRC20 由调用方给更具体的文案）；
    * **混合大小写** → 必须符合 EIP-55，否则 ``ValueError``；
    * 全小写/全大写 → 无法校验 checksum，按合法处理并转成 checksum 形式。
    """
    text = str(address or "").strip()
    if not text:
        return ""
    if not EVM_ADDRESS_RE.match(text):
        raise ValueError("Polygon（ERC20）地址应为 0x 开头 42 位十六进制")
    body = text[2:]
    letters = [ch for ch in body if ch.isalpha()]
    mixed = bool(letters) and any(ch.islower() for ch in letters) and any(
        ch.isupper() for ch in letters)
    if mixed and not is_checksum_address(text):
        raise ValueError("地址校验和不匹配（EIP-55）：请从钱包重新复制完整地址，"
                         "不要手工改大小写")
    return to_checksum_address(text)
