"""Exact BLAKE2b for CPython/WASM builds without the optional ``_blake2``.

The iOS runtime calls :func:`install` before importing gameplay modules. Native
hashlib implementations are always preferred. This implementation follows the
64-bit BLAKE2b compression function in RFC 7693 and the standard BLAKE2 parameter
block, including the personalization used by ``villagers._stable_u64``.
"""

from __future__ import annotations

import hashlib
from operator import index


_MASK = (1 << 64) - 1
_IV = (
    0x6A09E667F3BCC908, 0xBB67AE8584CAA73B,
    0x3C6EF372FE94F82B, 0xA54FF53A5F1D36F1,
    0x510E527FADE682D1, 0x9B05688C2B3E6C1F,
    0x1F83D9ABFB41BD6B, 0x5BE0CD19137E2179,
)
_SIGMA = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15),
    (14, 10, 4, 8, 9, 15, 13, 6, 1, 12, 0, 2, 11, 7, 5, 3),
    (11, 8, 12, 0, 5, 2, 15, 13, 10, 14, 3, 6, 7, 1, 9, 4),
    (7, 9, 3, 1, 13, 12, 11, 14, 2, 6, 5, 10, 4, 0, 15, 8),
    (9, 0, 5, 7, 2, 4, 10, 15, 14, 1, 11, 12, 6, 8, 3, 13),
    (2, 12, 6, 10, 0, 11, 8, 3, 4, 13, 7, 5, 15, 14, 1, 9),
    (12, 5, 1, 15, 14, 13, 4, 10, 0, 7, 6, 3, 9, 2, 8, 11),
    (13, 11, 7, 14, 12, 1, 3, 9, 5, 0, 15, 4, 8, 6, 2, 10),
    (6, 15, 14, 9, 11, 3, 0, 8, 12, 2, 13, 7, 1, 4, 10, 5),
    (10, 2, 8, 4, 7, 6, 1, 5, 15, 11, 9, 14, 3, 12, 13, 0),
)


def _buffer_bytes(value) -> bytes:
    if isinstance(value, bytes):
        return value
    with memoryview(value) as view:
        if not view.c_contiguous:
            raise BufferError("underlying buffer is not C-contiguous")
        return view.tobytes()


def _integer(value, name: str, minimum: int, maximum: int) -> int:
    value = index(value)
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


def _mix(v, a, b, c, d, x, y) -> None:
    v[a] = (v[a] + v[b] + x) & _MASK
    word = v[d] ^ v[a]
    v[d] = ((word >> 32) | (word << 32)) & _MASK
    v[c] = (v[c] + v[d]) & _MASK
    word = v[b] ^ v[c]
    v[b] = ((word >> 24) | (word << 40)) & _MASK
    v[a] = (v[a] + v[b] + y) & _MASK
    word = v[d] ^ v[a]
    v[d] = ((word >> 16) | (word << 48)) & _MASK
    v[c] = (v[c] + v[d]) & _MASK
    word = v[b] ^ v[c]
    v[b] = ((word >> 63) | (word << 1)) & _MASK


class blake2b:
    """Incremental BLAKE2b with hashlib-compatible valid parameter values.

    ``digest`` finalizes a copy, so callers can keep updating the original.
    Only one pending block is retained, including the padded key block.
    """

    __slots__ = ("_h", "_count", "_buffer", "_digest_size", "_last_node")
    MAX_DIGEST_SIZE = 64
    MAX_KEY_SIZE = 64
    SALT_SIZE = 16
    PERSON_SIZE = 16
    block_size = 128
    name = "blake2b"

    def __init__(self, data=b"", *, digest_size=64, key=b"", salt=b"",
                 person=b"", fanout=1, depth=1, leaf_size=0, node_offset=0,
                 node_depth=0, inner_size=0, last_node=False,
                 usedforsecurity=True):
        digest_size = _integer(digest_size, "digest_size", 1, 64)
        fanout = _integer(fanout, "fanout", 0, 255)
        depth = _integer(depth, "depth", 1, 255)
        leaf_size = _integer(leaf_size, "leaf_size", 0, (1 << 32) - 1)
        node_offset = _integer(node_offset, "node_offset", 0, _MASK)
        node_depth = _integer(node_depth, "node_depth", 0, 255)
        inner_size = _integer(inner_size, "inner_size", 0, 64)
        key, salt, person = map(_buffer_bytes, (key, salt, person))
        if len(key) > 64:
            raise ValueError("maximum key length is 64 bytes")
        if len(salt) > 16:
            raise ValueError("maximum salt length is 16 bytes")
        if len(person) > 16:
            raise ValueError("maximum person length is 16 bytes")

        parameter = (bytes((digest_size, len(key), fanout, depth))
                     + leaf_size.to_bytes(4, "little")
                     + node_offset.to_bytes(8, "little")
                     + bytes((node_depth, inner_size)) + bytes(14)
                     + salt.ljust(16, b"\0") + person.ljust(16, b"\0"))
        self._h = [word ^ int.from_bytes(parameter[i * 8:(i + 1) * 8], "little")
                   for i, word in enumerate(_IV)]
        self._count = 0
        self._buffer = bytearray(key.ljust(128, b"\0") if key else b"")
        self._digest_size = digest_size
        self._last_node = bool(last_node)
        # accepted for hashlib API compatibility; it does not change BLAKE2b.
        self.update(data)

    @property
    def digest_size(self) -> int:
        return self._digest_size

    def _compress(self, block, *, final: bool = False) -> None:
        message = [int.from_bytes(block[i:i + 8], "little")
                   for i in range(0, 128, 8)]
        v = self._h[:] + list(_IV)
        v[12] ^= self._count & _MASK
        v[13] ^= (self._count >> 64) & _MASK
        if final:
            v[14] ^= _MASK
            if self._last_node:
                v[15] ^= _MASK
        for round_number in range(12):
            s = _SIGMA[round_number % 10]
            _mix(v, 0, 4, 8, 12, message[s[0]], message[s[1]])
            _mix(v, 1, 5, 9, 13, message[s[2]], message[s[3]])
            _mix(v, 2, 6, 10, 14, message[s[4]], message[s[5]])
            _mix(v, 3, 7, 11, 15, message[s[6]], message[s[7]])
            _mix(v, 0, 5, 10, 15, message[s[8]], message[s[9]])
            _mix(v, 1, 6, 11, 12, message[s[10]], message[s[11]])
            _mix(v, 2, 7, 8, 13, message[s[12]], message[s[13]])
            _mix(v, 3, 4, 9, 14, message[s[14]], message[s[15]])
        self._h = [self._h[i] ^ v[i] ^ v[i + 8] for i in range(8)]

    def update(self, data) -> None:
        payload = _buffer_bytes(data)
        if not payload:
            return
        offset = 0
        room = 128 - len(self._buffer)
        if len(payload) > room:
            self._buffer.extend(payload[:room])
            self._count += 128
            self._compress(self._buffer)
            self._buffer.clear()
            offset = room
        # Keep the final full block pending: its final flag is only known when
        # digest() is requested or a subsequent nonempty update arrives.
        while offset + 128 < len(payload):
            self._count += 128
            self._compress(payload[offset:offset + 128])
            offset += 128
        self._buffer.extend(payload[offset:])

    def copy(self):
        result = object.__new__(type(self))
        result._h = self._h[:]
        result._count = self._count
        result._buffer = self._buffer.copy()
        result._digest_size = self._digest_size
        result._last_node = self._last_node
        return result

    def digest(self) -> bytes:
        result = self.copy()
        result._count += len(result._buffer)
        result._compress(result._buffer.ljust(128, b"\0"), final=True)
        return b"".join(word.to_bytes(8, "little") for word in result._h)[:self._digest_size]

    def hexdigest(self) -> str:
        return self.digest().hex()


def install() -> bool:
    """Supply the missing constructor; return whether the fallback was added.

    ``ios_runtime.install`` owns the mobile platform check. Importing this
    module or calling install on a complete hashlib never replaces its native
    constructor or changes the SHA256 paths used by saves and bootstrapping.
    """
    if hasattr(hashlib, "blake2b"):
        return False
    hashlib.blake2b = blake2b
    return True
