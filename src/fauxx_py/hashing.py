"""Fauxx's portable hash (DeviceDeriver.pick): the same persona derives the same habits on every implementation."""
from __future__ import annotations

import hashlib

SEPARATOR = b"\x00"


def pick(key: str, domain: str, index: int, size: int) -> int:
    """A number in [0, size) from SHA-256(key 0 domain 0 index), first four bytes big-endian, modulo size."""
    if size <= 0:
        raise ValueError("options must be non-empty")
    digest = hashlib.sha256(key.encode() + SEPARATOR + domain.encode() + SEPARATOR + str(index).encode()).digest()
    return int.from_bytes(digest[:4], "big") % size


def fraction(key: str, domain: str, lo_per_mille: int, hi_per_mille: int) -> float:
    """A value in [lo, hi] per mille, as Fauxx's habits draw it."""
    return (lo_per_mille + pick(key, domain, 0, hi_per_mille - lo_per_mille + 1)) / 1000


def in_range(key: str, domain: str, lo: int, hi: int) -> int:
    return lo + pick(key, domain, 0, hi - lo + 1)
