"""Deterministic integer hashing shared by Python planners and native renderers."""

from __future__ import annotations


def fx_unit_hash(index: int, salt: int) -> float:
    """Deterministic per-index hash in [0, 1)；Python/C++ 共用的整数哈希。

    纯整数运算（uint32 溢出截断）保证两侧逐位一致，末尾一次除法得到
    24bit 定点小数。碎散/粒子的随机量全部由此派生，禁用语言级随机库。
    """
    h = (index * 0x85EBCA77 + salt * 0xC2B2AE3D) & 0xFFFFFFFF
    h ^= h >> 15
    h = (h * 0x2545F491) & 0xFFFFFFFF
    h ^= h >> 13
    return (h & 0xFFFFFF) / 0x1000000
