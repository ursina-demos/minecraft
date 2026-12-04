"""Small, checksummed, atomically written End encounter progression."""

from __future__ import annotations

import os
import math
from pathlib import Path
import struct
from typing import Mapping, Sequence
import zlib

from savegame import SaveFormatError

_MAGIC = b"VXEP1\0"
_HEADER = struct.Struct("<BHH")
_MAGIC_V2 = b"VXEP2\0"
_HEADER_V2 = struct.Struct("<BBHH")
_POSITION = struct.Struct("<iii")
_CRC = struct.Struct("<I")
_MAX_CRYSTALS = 128
_MAX_SHULKERS = 65535


def crystal_key(position: Sequence[int | float] | str) -> str:
    """Return one canonical integer voxel key shared by mobs and generation."""
    values = position.split(",") if isinstance(position, str) else position
    if len(values) != 3:
        raise ValueError("End crystal position requires three coordinates")
    coordinates = tuple(int(value) if isinstance(value, str) else math.floor(value) for value in values)
    if any(not -(2**31) <= value < 2**31 for value in coordinates):
        raise ValueError("End crystal coordinate exceeds the supported range")
    return ",".join(str(value) for value in coordinates)


def empty_end_progress() -> dict[str, object]:
    return {"dragon_defeated": False, "destroyed_crystals": [], "defeated_shulkers": []}


def encode_end_progress(progress: Mapping[str, object]) -> bytes:
    """Preserve VXEP1 byte-for-byte unless the optional credits flag is present."""
    defeated = progress.get("dragon_defeated", False)
    if not isinstance(defeated, bool):
        raise ValueError("Dragon defeated flag must be a boolean")
    credits_seen = progress.get("credits_seen", False)
    if not isinstance(credits_seen, bool):
        raise ValueError("End credits seen flag must be a boolean")
    crystals = progress.get("destroyed_crystals", [])
    if not isinstance(crystals, (list, tuple, set, frozenset)):
        raise ValueError("Destroyed crystals must be a collection")
    keys = sorted({crystal_key(position) for position in crystals})
    if len(keys) > _MAX_CRYSTALS:
        raise ValueError("Too many destroyed End crystals")
    shulkers = progress.get("defeated_shulkers", [])
    if not isinstance(shulkers, (list, tuple, set, frozenset)):
        raise ValueError("Defeated shulkers must be a collection")
    shulker_keys = sorted({crystal_key(position) for position in shulkers})
    if len(shulker_keys) > _MAX_SHULKERS:
        raise ValueError("Too many defeated End shulkers")
    if "credits_seen" in progress:
        payload = bytearray(_MAGIC_V2 + _HEADER_V2.pack(
            int(defeated), int(credits_seen), len(keys), len(shulker_keys),
        ))
    else:
        payload = bytearray(_MAGIC + _HEADER.pack(int(defeated), len(keys), len(shulker_keys)))
    for key in keys + shulker_keys:
        payload.extend(_POSITION.pack(*(int(part) for part in key.split(","))))
    return bytes(payload) + _CRC.pack(zlib.crc32(payload) & 0xFFFFFFFF)


def decode_end_progress(data: bytes) -> dict[str, object]:
    magic = data[:len(_MAGIC)]
    if magic not in (_MAGIC, _MAGIC_V2):
        raise SaveFormatError("Invalid End progression header")
    has_credits_flag = magic == _MAGIC_V2
    header = _HEADER_V2 if has_credits_flag else _HEADER
    minimum = len(magic) + header.size + _CRC.size
    if len(data) < minimum:
        raise SaveFormatError("Invalid End progression header")
    payload = data[:-_CRC.size]
    if zlib.crc32(payload) & 0xFFFFFFFF != _CRC.unpack(data[-_CRC.size:])[0]:
        raise SaveFormatError("End progression checksum does not match")
    if has_credits_flag:
        defeated, credits_seen, count, shulker_count = header.unpack_from(payload, len(magic))
        if credits_seen not in (0, 1):
            raise SaveFormatError("Invalid End credits seen flag")
    else:
        defeated, count, shulker_count = header.unpack_from(payload, len(magic))
    if defeated not in (0, 1) or count > _MAX_CRYSTALS or shulker_count > _MAX_SHULKERS:
        raise SaveFormatError("Invalid End progression records")
    offset = len(magic) + header.size
    if len(payload) != offset + (count + shulker_count) * _POSITION.size:
        raise SaveFormatError("End progression record count does not match")
    keys = [crystal_key(_POSITION.unpack_from(payload, offset + index * _POSITION.size))
            for index in range(count)]
    if len(set(keys)) != count:
        raise SaveFormatError("Duplicate End crystal progression record")
    shulker_offset = offset + count * _POSITION.size
    shulker_keys = [crystal_key(_POSITION.unpack_from(payload, shulker_offset + index * _POSITION.size))
                   for index in range(shulker_count)]
    if len(set(shulker_keys)) != shulker_count:
        raise SaveFormatError("Duplicate End shulker progression record")
    progress = {"dragon_defeated": bool(defeated), "destroyed_crystals": sorted(keys),
                "defeated_shulkers": sorted(shulker_keys)}
    if has_credits_flag:
        progress["credits_seen"] = bool(credits_seen)
    return progress


def load_end_progress(path: Path) -> dict[str, object]:
    path = Path(path)
    try:
        with path.open("rb") as stream:
            # Bound reads before parsing even if an unrelated file is supplied.
            data = stream.read(len(_MAGIC_V2) + _HEADER_V2.size + (_MAX_CRYSTALS + _MAX_SHULKERS) * _POSITION.size + _CRC.size + 1)
    except FileNotFoundError:
        return empty_end_progress()
    return decode_end_progress(data)


def save_end_progress(path: Path, progress: Mapping[str, object]) -> None:
    data = encode_end_progress(progress)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    try:
        with temporary.open("wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
