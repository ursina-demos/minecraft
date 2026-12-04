"""Small, safe binary persistence for player edits and runtime fluids.

The deterministic terrain is regenerated on demand, so a save file contains
only changed voxels plus compact source/flow metadata.  This replaces the old
full-world ``eval(chunks.txt)`` path with fixed-size records, checksums, and
atomic renames.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
import struct
import zlib
from pathlib import Path
from typing import Iterable, Mapping

from villager_reputation import MAX_REPUTATION_RECORDS, VillagerReputationRecord
from player_session import PlayerSession, normalize_player_session
from boat_physics import normalize_boat_save

MAGIC = b"VXED1\0"
_COUNT = struct.Struct("<I")
_RECORD = struct.Struct("<iBiBB")  # x, y, z, block_id, yaw
_CRC = struct.Struct("<I")

EditKey = tuple[int, int, int]
EditValue = tuple[int, int]
EditDict = dict[EditKey, EditValue]
FluidKey = tuple[int, int, int, int]
FluidDepths = dict[FluidKey, int]
FluidSources = set[FluidKey]

_FLUID_MAGIC = b"VXFL1\0"
_FLUID_RECORD = struct.Struct("<iBiBBB")  # x, y, z, block_id, depth, source
_SURVIVAL_MAGIC_V1 = b"VXSV1\0"
_SURVIVAL_MAGIC_V2 = b"VXSV2\0"
# New saves use VXSV2.  Keep the version-one header accepted indefinitely so
# existing worlds migrate on load rather than being treated as corrupt.
_SURVIVAL_MAGIC = _SURVIVAL_MAGIC_V2
# 4096 world stations can hold 110592 chest stacks.  Their bounded JSON
# records must fit together with the existing player/trade state.
_SURVIVAL_MAX_PAYLOAD = 16 * 1024 * 1024
_MAX_MIGRATION_STACK_RECORDS = 100_000

SURVIVAL_INVENTORY_SLOT_COUNT = 36
SURVIVAL_HOTBAR_SLOT_COUNT = 9
SURVIVAL_EQUIPMENT_SLOTS = ("head", "chest", "legs", "feet")
_MAX_INT32 = 2**31 - 1

LootedChestKey = tuple[str, int, int, int]


@dataclass(frozen=True, slots=True)
class ItemStackState:
    """One persisted item instance or stack outside a numbered slot."""

    item: str
    count: int = 1
    damage: int = 0
    contents: tuple["ItemStackState | None", ...] | None = None

    def __post_init__(self) -> None:
        item, count, damage = _validate_stack_values(
            self.item, self.count, self.damage
        )
        object.__setattr__(self, "item", item)
        object.__setattr__(self, "count", count)
        object.__setattr__(self, "damage", damage)
        object.__setattr__(self, "contents", _normalize_portable_contents(item, count, self.contents))


@dataclass(frozen=True, slots=True)
class InventorySlot:
    """An occupied slot in the ordered 36-slot player inventory."""

    slot: int
    item: str
    count: int = 1
    damage: int = 0
    contents: tuple[ItemStackState | None, ...] | None = None

    def __post_init__(self) -> None:
        slot = _validate_integer(
            self.slot,
            "Inventory slot",
            minimum=0,
            maximum=SURVIVAL_INVENTORY_SLOT_COUNT - 1,
        )
        item, count, damage = _validate_stack_values(
            self.item, self.count, self.damage
        )
        object.__setattr__(self, "slot", slot)
        object.__setattr__(self, "item", item)
        object.__setattr__(self, "count", count)
        object.__setattr__(self, "damage", damage)
        object.__setattr__(self, "contents", _normalize_portable_contents(item, count, self.contents))


@dataclass(frozen=True, slots=True)
class EquipmentSlot:
    """One equipped armour item; durability damage is the amount already used."""

    slot: str
    item: str
    damage: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.slot, str):
            raise ValueError("Equipment slot must be a string")
        slot = self.slot
        if slot not in SURVIVAL_EQUIPMENT_SLOTS:
            raise ValueError(f"Unknown equipment slot: {slot}")
        item, count, damage = _validate_stack_values(self.item, 1, self.damage)
        object.__setattr__(self, "slot", slot)
        object.__setattr__(self, "item", item)
        object.__setattr__(self, "damage", damage)


@dataclass(frozen=True, slots=True)
class RespawnPoint:
    """Stable bed/block coordinate used to find a safe respawn location."""

    dimension: str
    x: int
    y: int
    z: int

    def __post_init__(self) -> None:
        if not isinstance(self.dimension, str):
            raise ValueError("Respawn dimension must be a string")
        dimension = self.dimension
        if not dimension or len(dimension) > 64:
            raise ValueError("Respawn dimension is invalid")
        coordinates = tuple(
            _validate_integer(
                value,
                "Respawn coordinate",
                minimum=-(2**31),
                maximum=_MAX_INT32,
            )
            for value in (self.x, self.y, self.z)
        )
        object.__setattr__(self, "dimension", dimension)
        object.__setattr__(self, "x", coordinates[0])
        object.__setattr__(self, "y", coordinates[1])
        object.__setattr__(self, "z", coordinates[2])


def _empty_villager_state() -> dict[str, object]:
    return {"version": 1, "trades": {}}


@dataclass(frozen=True, slots=True)
class SurvivalState:
    """Durable player state independent of dimension terrain files.

    ``inventory`` remains as an aggregate compatibility view for older gameplay
    callers.  Version-two callers should use ``inventory_slots`` so duplicate
    damaged tools retain their identity and location.
    ``stations`` contains detached world-container records; their contents are
    owned by their blocks and are excluded from the player inventory aggregate.
    ``enderman_state`` remembers carried blocks and pending terrain returns;
    it remains absent from saves when no blocks are owned by Endermen.
    """

    inventory: dict[str, int]
    health: int
    looted_chests: frozenset[LootedChestKey]
    inventory_slots: tuple[InventorySlot, ...] = ()
    equipment: tuple[EquipmentSlot, ...] = ()
    selected_hotbar_slot: int = 0
    respawn_point: RespawnPoint | None = None
    villager_state: dict[str, object] = field(default_factory=_empty_villager_state)
    migration_overflow: tuple[ItemStackState, ...] = ()
    schema_version: int = 2
    stations: tuple[dict[str, object], ...] = ()
    enderman_state: dict[str, object] | None = None
    player_session: PlayerSession | None = None
    boat_state: dict[str, object] | None = None

    @classmethod
    def empty(cls, *, health: int = 20) -> "SurvivalState":
        return cls({}, int(health), frozenset())


class SaveFormatError(ValueError):
    pass


def _atomic_write(path: Path, data: bytes) -> None:
    """Replace ``path`` atomically after flushing the complete temporary file."""

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    try:
        with temporary.open("wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    finally:
        # A failed write must not leave a partial file that looks recoverable.
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def encode_edits(edits: Mapping[EditKey, EditValue]) -> bytes:
    records = bytearray()
    for (x, y, z), (block_id, rotation) in sorted(edits.items()):
        if not 0 <= int(y) <= 255:
            raise ValueError(f"Y coordinate {y} cannot be stored in the save format")
        if not 0 <= int(block_id) <= 255:
            raise ValueError(f"Block ID {block_id} cannot be stored in one byte")
        records.extend(
            _RECORD.pack(
                int(x),
                int(y),
                int(z),
                int(block_id),
                int(rotation) & 3,
            )
        )
    payload = MAGIC + _COUNT.pack(len(edits)) + records
    return payload + _CRC.pack(zlib.crc32(payload) & 0xFFFFFFFF)


def decode_edits(data: bytes) -> EditDict:
    minimum_size = len(MAGIC) + _COUNT.size + _CRC.size
    if len(data) < minimum_size:
        raise SaveFormatError("Save file is too short")
    if data[: len(MAGIC)] != MAGIC:
        raise SaveFormatError("Unrecognised save-file header")

    payload = data[: -_CRC.size]
    expected_crc = _CRC.unpack(data[-_CRC.size :])[0]
    actual_crc = zlib.crc32(payload) & 0xFFFFFFFF
    if actual_crc != expected_crc:
        raise SaveFormatError("Save-file checksum does not match")

    offset = len(MAGIC)
    count = _COUNT.unpack_from(payload, offset)[0]
    offset += _COUNT.size
    expected_length = offset + count * _RECORD.size
    if len(payload) != expected_length:
        raise SaveFormatError(
            f"Save file contains {len(payload) - offset} record bytes; "
            f"expected {count * _RECORD.size}"
        )

    edits: EditDict = {}
    for _ in range(count):
        x, y, z, block_id, rotation = _RECORD.unpack_from(payload, offset)
        offset += _RECORD.size
        edits[(x, y, z)] = (block_id, rotation & 3)
    return edits


def load_edits(path: Path) -> EditDict:
    path = Path(path)
    if not path.is_file():
        return {}
    return decode_edits(path.read_bytes())


def save_edits(path: Path, edits: Mapping[EditKey, EditValue]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    data = encode_edits(edits)
    with temporary.open("wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)


def encode_fluid_state(
    sources: FluidSources,
    depths: Mapping[FluidKey, int],
) -> bytes:
    """Encode runtime source/flow levels with the same CRC guarantees as edits."""

    keys = sorted(set(sources) | set(depths))
    records = bytearray()
    for x, y, z, block_id in keys:
        depth = int(depths.get((x, y, z, block_id), 0))
        if not 0 <= int(y) <= 255:
            raise ValueError(f"Fluid Y coordinate {y} cannot be stored")
        if not 0 <= int(block_id) <= 255:
            raise ValueError(f"Fluid block ID {block_id} cannot be stored")
        if not 0 <= depth <= 255:
            raise ValueError(f"Fluid depth {depth} cannot be stored")
        records.extend(
            _FLUID_RECORD.pack(
                int(x),
                int(y),
                int(z),
                int(block_id),
                depth,
                int((x, y, z, block_id) in sources),
            )
        )
    payload = _FLUID_MAGIC + _COUNT.pack(len(keys)) + records
    return payload + _CRC.pack(zlib.crc32(payload) & 0xFFFFFFFF)


def decode_fluid_state(data: bytes) -> tuple[FluidSources, FluidDepths]:
    """Decode and validate one ``.vxf`` player-created fluid-state file."""

    minimum_size = len(_FLUID_MAGIC) + _COUNT.size + _CRC.size
    if len(data) < minimum_size:
        raise SaveFormatError("Fluid-state file is too short")
    if data[: len(_FLUID_MAGIC)] != _FLUID_MAGIC:
        raise SaveFormatError("Unrecognised fluid-state header")
    payload = data[: -_CRC.size]
    expected_crc = _CRC.unpack(data[-_CRC.size :])[0]
    if zlib.crc32(payload) & 0xFFFFFFFF != expected_crc:
        raise SaveFormatError("Fluid-state checksum does not match")

    offset = len(_FLUID_MAGIC)
    count = _COUNT.unpack_from(payload, offset)[0]
    offset += _COUNT.size
    expected_length = offset + count * _FLUID_RECORD.size
    if len(payload) != expected_length:
        raise SaveFormatError(
            f"Fluid-state file contains {len(payload) - offset} record bytes; "
            f"expected {count * _FLUID_RECORD.size}"
        )

    sources: FluidSources = set()
    depths: FluidDepths = {}
    for _ in range(count):
        x, y, z, block_id, depth, source = _FLUID_RECORD.unpack_from(payload, offset)
        offset += _FLUID_RECORD.size
        if source not in (0, 1):
            raise SaveFormatError("Fluid source flag must be zero or one")
        key = (x, y, z, block_id)
        if key in depths:
            raise SaveFormatError("Fluid-state file contains a duplicate cell")
        depths[key] = depth
        if source:
            sources.add(key)
    return sources, depths


def load_fluid_state(path: Path) -> tuple[FluidSources, FluidDepths]:
    path = Path(path)
    if not path.is_file():
        return set(), {}
    return decode_fluid_state(path.read_bytes())


def save_fluid_state(
    path: Path,
    sources: FluidSources,
    depths: Mapping[FluidKey, int],
) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    data = encode_fluid_state(sources, depths)
    with temporary.open("wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)


def _validate_integer(
    value: object,
    label: str,
    *,
    minimum: int,
    maximum: int,
) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"{label} must be an integer")
    result = int(value)
    if result < minimum or result > maximum:
        raise ValueError(f"{label} is outside the supported range")
    return result


def _validate_stack_values(
    item: object,
    count: object,
    damage: object,
) -> tuple[str, int, int]:
    if not isinstance(item, str):
        raise ValueError("Item key must be a string")
    key = item
    if not key or len(key) > 128:
        raise ValueError("Survival inventory contains an invalid item key")
    if isinstance(count, bool):
        raise ValueError("Item stack count must be an integer")
    if isinstance(damage, bool):
        raise ValueError("Item damage must be an integer")
    try:
        amount = int(count)
        used_damage = int(damage)
    except (TypeError, ValueError) as exc:
        raise ValueError("Item stack count and damage must be integers") from exc
    if amount <= 0 or amount > _MAX_INT32:
        raise ValueError("Item stack count must be a positive 32-bit integer")
    if used_damage < 0 or used_damage > _MAX_INT32:
        raise ValueError("Item damage must be a nonnegative 32-bit integer")
    if used_damage and amount != 1:
        raise ValueError("A damaged item stack must contain exactly one item")
    return key, amount, used_damage


def _normalize_inventory_counts(inventory: Mapping[str, int]) -> dict[str, int]:
    normalized_inventory: dict[str, int] = {}
    for item, count in inventory.items():
        key = str(item)
        if not key or len(key) > 128:
            raise ValueError("Survival inventory contains an invalid item key")
        if isinstance(count, bool):
            raise ValueError("Survival inventory counts must be integers")
        amount = int(count)
        if amount <= 0 or amount > _MAX_INT32:
            raise ValueError("Survival inventory counts must be positive 32-bit integers")
        normalized_inventory[key] = amount
    return {key: normalized_inventory[key] for key in sorted(normalized_inventory)}


def _normalize_health(health: int) -> int:
    if isinstance(health, bool):
        raise ValueError("Survival health must be an integer")
    normalized_health = int(health)
    if normalized_health < 0 or normalized_health > _MAX_INT32:
        raise ValueError("Survival health must be a nonnegative 32-bit integer")
    return normalized_health


def _normalize_looted_chests(
    looted_chests: Iterable[LootedChestKey],
) -> tuple[LootedChestKey, ...]:
    normalized_chests: set[LootedChestKey] = set()
    for chest in looted_chests:
        try:
            dimension, x, y, z = chest
        except (TypeError, ValueError) as exc:
            raise ValueError("Looted chest keys must contain dimension, x, y, z") from exc
        dimension_name = str(dimension)
        if not dimension_name or len(dimension_name) > 64:
            raise ValueError("Looted chest dimension is invalid")
        coordinates: list[int] = []
        for value in (x, y, z):
            if isinstance(value, bool):
                raise ValueError("Looted chest coordinates must be integers")
            coordinate = int(value)
            if not -(2**31) <= coordinate <= _MAX_INT32:
                raise ValueError("Looted chest coordinate exceeds signed 32-bit range")
            coordinates.append(coordinate)
        normalized_chests.add(
            (dimension_name, coordinates[0], coordinates[1], coordinates[2])
        )
    return tuple(sorted(normalized_chests))


def _survival_document_v1(
    inventory: Mapping[str, int],
    health: int,
    looted_chests: Iterable[LootedChestKey],
) -> dict[str, object]:
    """Normalize the historical v1 document without changing its semantics."""

    normalized_inventory = _normalize_inventory_counts(inventory)
    normalized_health = _normalize_health(health)
    normalized_chests = _normalize_looted_chests(looted_chests)

    return {
        "version": 1,
        "inventory": normalized_inventory,
        "health": normalized_health,
        "looted_chests": [list(chest) for chest in normalized_chests],
    }


_LEGACY_SINGLETON_ITEMS = frozenset(
    {
        "flint_and_steel",
        "shears",
        "bow",
        "crossbow",
        "shield",
        "fishing_rod",
        "trident",
        "elytra",
    }
)
_LEGACY_SINGLETON_SUFFIXES = (
    "_pickaxe",
    "_axe",
    "_shovel",
    "_hoe",
    "_sword",
    "_helmet",
    "_chestplate",
    "_leggings",
    "_boots",
)


def _legacy_stack_limit(item: str, stack_limits: Mapping[str, int] | None) -> int:
    if stack_limits is not None and item in stack_limits:
        value = stack_limits[item]
        if isinstance(value, bool):
            raise ValueError("Legacy stack limits must be integers")
        limit = int(value)
        if not 1 <= limit <= _MAX_INT32:
            raise ValueError("Legacy stack limits must be positive 32-bit integers")
        return limit
    if item == "empty_bucket":
        return 16
    if item.endswith("_bucket"):
        return 1
    if item in _LEGACY_SINGLETON_ITEMS or item.endswith(_LEGACY_SINGLETON_SUFFIXES):
        return 1
    return 64


def migrate_legacy_inventory(
    inventory: Mapping[str, int],
    *,
    slot_count: int = SURVIVAL_INVENTORY_SLOT_COUNT,
    stack_limits: Mapping[str, int] | None = None,
) -> tuple[tuple[InventorySlot, ...], tuple[ItemStackState, ...]]:
    """Losslessly split a v1 aggregate inventory into ordered v2 stacks.

    The first ``slot_count`` stacks enter numbered inventory slots.  Any
    remaining stacks are returned in a persistent overflow queue instead of
    being truncated.  The optional limits mapping lets the gameplay registry
    override the conservative historical defaults without coupling persistence
    to ``loot.py``.
    """

    available_slots = _validate_integer(
        slot_count,
        "Inventory slot count",
        minimum=0,
        maximum=SURVIVAL_INVENTORY_SLOT_COUNT,
    )
    counts = _normalize_inventory_counts(inventory)
    slots: list[InventorySlot] = []
    overflow: list[ItemStackState] = []
    next_slot = 0
    for item, total in counts.items():
        limit = _legacy_stack_limit(item, stack_limits)
        required_records = (total + limit - 1) // limit
        if len(slots) + len(overflow) + required_records > _MAX_MIGRATION_STACK_RECORDS:
            raise ValueError("Legacy inventory expands to too many physical stacks")
        remaining = total
        while remaining:
            count = min(limit, remaining)
            remaining -= count
            if next_slot < available_slots:
                slots.append(InventorySlot(next_slot, item, count, 0))
                next_slot += 1
            else:
                overflow.append(ItemStackState(item, count, 0))
    return tuple(slots), tuple(overflow)



def _normalize_portable_contents(item: str, count: int, contents: object):
    """Bound the optional portable-container extension without loosening old records."""
    if contents is None:
        return None
    if item != "block:131" or count != 1:
        raise ValueError("Only one shulker box may carry contents")
    if not isinstance(contents, (list, tuple)) or len(contents) != 27:
        raise ValueError("Shulker box contents require exactly 27 slots")
    # Only this new extension consults native item limits. Historical outer
    # stack records remain version-compatible and preserve unknown legacy keys.
    from loot import item_stack_from_record, item_stack_limit
    normalized = []
    for value in contents:
        if value is None:
            normalized.append(None)
            continue
        if isinstance(value, Mapping):
            if set(value) != {"item", "count", "damage"}:
                raise ValueError("Contained item records contain unexpected fields")
            child_item = value["item"]
        else:
            child_item = getattr(value, "item", None)
            if getattr(value, "contents", None) is not None:
                raise ValueError("Nested portable contents are not allowed")
        if child_item == "block:131":
            raise ValueError("Shulker boxes cannot contain other shulker boxes")
        stack = item_stack_from_record(value)
        if stack.count > item_stack_limit(stack.item):
            raise ValueError("Contained item count exceeds the slot limit")
        normalized.append(ItemStackState(stack.item, stack.count, stack.damage))
    return tuple(normalized)


def _stack_document(record: object) -> dict[str, object]:
    result = {"item": record.item, "count": record.count, "damage": record.damage}
    if record.contents is not None:
        result["contents"] = [None if child is None else _stack_document(child) for child in record.contents]
    return result


def _valid_stack_fields(value: object, *, slotted: bool = False) -> bool:
    required = {"item", "count", "damage"} | ({"slot"} if slotted else set())
    return isinstance(value, Mapping) and set(value) in (required, required | {"contents"})


def _coerce_stack(value: object) -> ItemStackState:
    if isinstance(value, ItemStackState):
        return value
    if isinstance(value, Mapping):
        if not set(value).issubset({"item", "count", "damage", "contents"}) or "item" not in value:
            raise ValueError("Item stack records contain unexpected fields")
        return ItemStackState(
            value["item"],
            value.get("count", 1),
            value.get("damage", 0),
            value.get("contents"),
        )
    try:
        item = getattr(value, "item")
        count = getattr(value, "count")
    except (AttributeError, TypeError) as exc:
        raise ValueError("Invalid item stack record") from exc
    return ItemStackState(item, count, getattr(value, "damage", 0), getattr(value, "contents", None))


def _normalize_inventory_slots(
    values: object,
) -> tuple[InventorySlot, ...]:
    records: list[InventorySlot] = []
    if isinstance(values, Mapping):
        entries = list(values.items())
        for slot, stack in entries:
            if stack is None:
                continue
            normalized = _coerce_stack(stack)
            records.append(
                InventorySlot(slot, normalized.item, normalized.count, normalized.damage, normalized.contents)
            )
    else:
        try:
            entries = list(values)  # type: ignore[arg-type]
        except TypeError as exc:
            raise ValueError("Inventory slots must be an iterable") from exc
        for ordinal, record in enumerate(entries):
            if record is None:
                continue
            if isinstance(record, InventorySlot):
                records.append(record)
                continue
            if isinstance(record, Mapping) and "slot" in record:
                if not _valid_stack_fields(record, slotted=True):
                    raise ValueError("Inventory slot records contain unexpected fields")
                records.append(
                    InventorySlot(
                        record["slot"],
                        record["item"],
                        record["count"],
                        record["damage"],
                        record.get("contents"),
                    )
                )
                continue
            if hasattr(record, "slot"):
                records.append(
                    InventorySlot(
                        getattr(record, "slot"),
                        getattr(record, "item"),
                        getattr(record, "count", 1),
                        getattr(record, "damage", 0),
                        getattr(record, "contents", None),
                    )
                )
                continue
            normalized = _coerce_stack(record)
            records.append(
                InventorySlot(
                    ordinal,
                    normalized.item,
                    normalized.count,
                    normalized.damage,
                    normalized.contents,
                )
            )
    records.sort(key=lambda record: record.slot)
    if len({record.slot for record in records}) != len(records):
        raise ValueError("Inventory contains duplicate slot records")
    return tuple(records)


def _normalize_overflow(values: object) -> tuple[ItemStackState, ...]:
    try:
        entries = list(values)  # type: ignore[arg-type]
    except TypeError as exc:
        raise ValueError("Migration overflow must be an iterable") from exc
    return tuple(_coerce_stack(entry) for entry in entries)


def _normalize_equipment(values: object) -> tuple[EquipmentSlot, ...]:
    records: list[EquipmentSlot] = []
    if isinstance(values, Mapping):
        for slot, stack in values.items():
            if stack is None:
                continue
            normalized = _coerce_stack(stack)
            if normalized.count != 1:
                raise ValueError("Equipment records must contain exactly one item")
            if normalized.contents is not None:
                raise ValueError("Portable containers cannot be equipped")
            records.append(EquipmentSlot(str(slot), normalized.item, normalized.damage))
    else:
        try:
            entries = list(values)  # type: ignore[arg-type]
        except TypeError as exc:
            raise ValueError("Equipment must be a mapping or iterable") from exc
        for record in entries:
            if isinstance(record, EquipmentSlot):
                records.append(record)
                continue
            if isinstance(record, Mapping):
                if set(record) != {"slot", "item", "damage"}:
                    raise ValueError("Equipment records contain unexpected fields")
                records.append(
                    EquipmentSlot(record["slot"], record["item"], record["damage"])
                )
                continue
            records.append(
                EquipmentSlot(
                    getattr(record, "slot"),
                    getattr(record, "item"),
                    getattr(record, "damage", 0),
                )
            )
    order = {slot: index for index, slot in enumerate(SURVIVAL_EQUIPMENT_SLOTS)}
    records.sort(key=lambda record: order[record.slot])
    if len({record.slot for record in records}) != len(records):
        raise ValueError("Equipment contains duplicate slot records")
    return tuple(records)


def _normalize_respawn_point(value: object) -> RespawnPoint | None:
    if value is None or isinstance(value, RespawnPoint):
        return value
    if isinstance(value, Mapping):
        if set(value) != {"dimension", "x", "y", "z"}:
            raise ValueError("Respawn point contains unexpected fields")
        return RespawnPoint(
            value["dimension"], value["x"], value["y"], value["z"]
        )
    try:
        return RespawnPoint(
            getattr(value, "dimension"),
            getattr(value, "x"),
            getattr(value, "y"),
            getattr(value, "z"),
        )
    except AttributeError as exc:
        raise ValueError("Invalid respawn point") from exc


def _normalize_villager_state(value: object | None) -> dict[str, object]:
    if value is None:
        return _empty_villager_state()
    if not isinstance(value, Mapping) or set(value) not in (
        {"version", "trades"}, {"version", "trades", "reputation"}
    ):
        raise ValueError("Villager state must contain version and trades")
    version = _validate_integer(
        value["version"], "Villager-state version", minimum=1, maximum=1
    )
    raw_trades = value["trades"]
    if not isinstance(raw_trades, Mapping):
        raise ValueError("Villager trades must be a mapping")
    trades: dict[str, object] = {}
    for villager_id, raw_record in raw_trades.items():
        if not isinstance(villager_id, str):
            raise ValueError("Villager ID must be a string")
        identifier = villager_id
        if not identifier or len(identifier) > 128:
            raise ValueError("Villager ID is invalid")
        if not isinstance(raw_record, Mapping) or set(raw_record) != {"profession", "uses"}:
            raise ValueError("Villager trade records contain unexpected fields")
        if not isinstance(raw_record["profession"], str):
            raise ValueError("Villager profession must be a string")
        profession = raw_record["profession"]
        if not profession or len(profession) > 64:
            raise ValueError("Villager profession is invalid")
        raw_uses = raw_record["uses"]
        if not isinstance(raw_uses, Mapping):
            raise ValueError("Villager trade uses must be a mapping")
        uses: dict[str, int] = {}
        for offer, raw_count in raw_uses.items():
            if not isinstance(offer, str):
                raise ValueError("Villager offer key must be a string")
            offer_key = offer
            if not offer_key or len(offer_key) > 128:
                raise ValueError("Villager offer key is invalid")
            uses[offer_key] = _validate_integer(
                raw_count,
                "Villager trade use count",
                minimum=0,
                maximum=_MAX_INT32,
            )
        trades[identifier] = {
            "profession": profession,
            "uses": {key: uses[key] for key in sorted(uses)},
        }
    normalized: dict[str, object] = {
        "version": version,
        "trades": {key: trades[key] for key in sorted(trades)},
    }
    raw_reputation = value.get("reputation", {})
    if not isinstance(raw_reputation, Mapping):
        raise ValueError("Villager reputation must be a mapping")
    if len(raw_reputation) > MAX_REPUTATION_RECORDS:
        raise ValueError("Villager reputation contains too many records")
    reputation: dict[str, object] = {}
    for identifier, raw_record in raw_reputation.items():
        if not isinstance(identifier, str) or not identifier or len(identifier) > 128:
            raise ValueError("Villager reputation ID is invalid")
        reputation[identifier] = VillagerReputationRecord.from_snapshot(raw_record).snapshot()
    # Keeping the extension optional preserves byte-identical old VXSV2 saves
    # whenever no injured/angry villagers need to be remembered.
    if reputation:
        normalized["reputation"] = {key: reputation[key] for key in sorted(reputation)}
    return normalized


def _aggregate_inventory(
    slots: Iterable[InventorySlot],
    overflow: Iterable[ItemStackState],
) -> dict[str, int]:
    counts: dict[str, int] = {}
    for stack in (*tuple(slots), *tuple(overflow)):
        counts[stack.item] = counts.get(stack.item, 0) + stack.count
        if counts[stack.item] > _MAX_INT32:
            raise ValueError("Aggregated inventory count exceeds signed 32-bit range")
    return {key: counts[key] for key in sorted(counts)}


def _normalize_stations(values: object) -> tuple[dict[str, object], ...]:
    """Detach and validate world containers using the runtime model's schema.

    Old saves need no gameplay imports.  Only a nonempty station collection
    loads the model, which owns stack limits, furnace timers and key rules.
    The returned records share no mutable containers with the caller.
    """

    if isinstance(values, (list, tuple)) and not values:
        return ()
    from stations import StationStore

    try:
        return tuple(StationStore.from_snapshot(values).snapshot())
    except (TypeError, ValueError) as exc:
        raise SaveFormatError(f"Invalid world-station state: {exc}") from exc


def _normalize_enderman_state(value: object | None) -> dict[str, object] | None:
    """Detach carried-block records without importing gameplay for old saves."""

    if value is None:
        return None
    from enderman_blocks import normalize_enderman_block_state

    try:
        normalized = normalize_enderman_block_state(value, strict=True)
    except (TypeError, ValueError) as exc:
        raise SaveFormatError(f"Invalid Enderman block state: {exc}") from exc
    if not normalized["carriers"] and not normalized["returns"]:
        return None
    return normalized


def _survival_document_v2(
    inventory: Mapping[str, int] | None,
    health: int,
    looted_chests: Iterable[LootedChestKey],
    *,
    inventory_slots: object | None,
    equipment: object,
    selected_hotbar_slot: int,
    respawn_point: object | None,
    villager_state: object | None,
    migration_overflow: object,
    stack_limits: Mapping[str, int] | None,
    stations: object = (),
    enderman_state: object | None = None,
    player_session: object | None = None,
    boat_state: object | None = None,
) -> tuple[dict[str, object], tuple[InventorySlot, ...], tuple[ItemStackState, ...]]:
    normalized_inventory = (
        _normalize_inventory_counts(inventory) if inventory is not None else None
    )
    explicit_overflow = _normalize_overflow(migration_overflow)
    if inventory_slots is None:
        slots, migrated_overflow = migrate_legacy_inventory(
            normalized_inventory or {}, stack_limits=stack_limits
        )
        overflow = (*migrated_overflow, *explicit_overflow)
    else:
        slots = _normalize_inventory_slots(inventory_slots)
        overflow = explicit_overflow
        if normalized_inventory is not None:
            aggregate = _aggregate_inventory(slots, overflow)
            if aggregate != normalized_inventory:
                raise ValueError(
                    "Aggregate inventory does not match slot and overflow records"
                )

    normalized_equipment = _normalize_equipment(equipment)
    selected = _validate_integer(
        selected_hotbar_slot,
        "Selected hotbar slot",
        minimum=0,
        maximum=SURVIVAL_HOTBAR_SLOT_COUNT - 1,
    )
    normalized_health = _normalize_health(health)
    normalized_chests = _normalize_looted_chests(looted_chests)
    normalized_respawn = _normalize_respawn_point(respawn_point)
    normalized_villagers = _normalize_villager_state(villager_state)
    normalized_stations = _normalize_stations(stations)
    normalized_endermen = _normalize_enderman_state(enderman_state)
    normalized_session = normalize_player_session(player_session)
    normalized_boats = normalize_boat_save(boat_state)

    document: dict[str, object] = {
        "version": 2,
        "inventory_slots": [
            {"slot": record.slot, **_stack_document(record)}
            for record in slots
        ],
        "migration_overflow": [
            _stack_document(record)
            for record in overflow
        ],
        "equipment": [
            {"slot": record.slot, "item": record.item, "damage": record.damage}
            for record in normalized_equipment
        ],
        "selected_hotbar_slot": selected,
        "health": normalized_health,
        "respawn_point": (
            None
            if normalized_respawn is None
            else {
                "dimension": normalized_respawn.dimension,
                "x": normalized_respawn.x,
                "y": normalized_respawn.y,
                "z": normalized_respawn.z,
            }
        ),
        "looted_chests": [list(chest) for chest in normalized_chests],
        "villager_state": normalized_villagers,
    }
    # This optional VXSV2 extension keeps station-free saves byte compatible
    # with the original document and accepts existing worlds unchanged.
    if normalized_stations:
        document["stations"] = list(normalized_stations)
    if normalized_endermen is not None:
        document["enderman_state"] = normalized_endermen
    if normalized_session is not None:
        document["player_session"] = normalized_session.document()
    if normalized_boats is not None:
        document["boat_state"] = normalized_boats
    return document, slots, tuple(overflow)


def _encode_survival_document(document: Mapping[str, object], magic: bytes) -> bytes:
    json_payload = json.dumps(
        document,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    if len(json_payload) > _SURVIVAL_MAX_PAYLOAD:
        raise ValueError("Survival-state payload is too large")
    payload = magic + _COUNT.pack(len(json_payload)) + json_payload
    return payload + _CRC.pack(zlib.crc32(payload) & 0xFFFFFFFF)


def encode_survival_state(
    inventory: Mapping[str, int] | None = None,
    health: int = 20,
    looted_chests: Iterable[LootedChestKey] = (),
    *,
    inventory_slots: object | None = None,
    equipment: object = (),
    selected_hotbar_slot: int = 0,
    respawn_point: object | None = None,
    villager_state: object | None = None,
    migration_overflow: object = (),
    stack_limits: Mapping[str, int] | None = None,
    stations: object = (),
    enderman_state: object | None = None,
    player_session: object | None = None,
    boat_state: object | None = None,
) -> bytes:
    """Encode version-two survival state while retaining the old call shape.

    A legacy aggregate ``inventory`` is migrated deterministically when
    ``inventory_slots`` is omitted.  New gameplay code can supply its 36-slot
    snapshot, equipment, durability and world-station records through keyword
    arguments.  Station and carried-block records are validated optional VXSV2
    extensions; empty extensions preserve the original encoded bytes.
    """

    document, _slots, _overflow = _survival_document_v2(
        inventory,
        health,
        looted_chests,
        inventory_slots=inventory_slots,
        equipment=equipment,
        selected_hotbar_slot=selected_hotbar_slot,
        respawn_point=respawn_point,
        villager_state=villager_state,
        migration_overflow=migration_overflow,
        stack_limits=stack_limits,
        stations=stations,
        enderman_state=enderman_state,
        player_session=player_session,
        boat_state=boat_state,
    )
    return _encode_survival_document(document, _SURVIVAL_MAGIC_V2)


def _decode_survival_document(data: bytes) -> tuple[bytes, dict[str, object]]:
    supported_magics = (_SURVIVAL_MAGIC_V1, _SURVIVAL_MAGIC_V2)
    magic_size = len(_SURVIVAL_MAGIC_V1)
    minimum_size = magic_size + _COUNT.size + _CRC.size
    if len(data) < minimum_size:
        raise SaveFormatError("Survival-state file is too short")
    magic = data[:magic_size]
    if magic not in supported_magics:
        raise SaveFormatError("Unrecognised survival-state header")

    payload = data[:-_CRC.size]
    expected_crc = _CRC.unpack(data[-_CRC.size:])[0]
    if zlib.crc32(payload) & 0xFFFFFFFF != expected_crc:
        raise SaveFormatError("Survival-state checksum does not match")

    offset = magic_size
    payload_length = _COUNT.unpack_from(payload, offset)[0]
    offset += _COUNT.size
    if payload_length > _SURVIVAL_MAX_PAYLOAD:
        raise SaveFormatError("Survival-state payload is too large")
    if len(payload) != offset + payload_length:
        raise SaveFormatError("Survival-state payload length does not match")
    try:
        document = json.loads(payload[offset:].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SaveFormatError("Survival-state payload is not valid JSON") from exc
    if not isinstance(document, dict):
        raise SaveFormatError("Survival-state payload must be an object")
    return magic, document


def _decode_v1_survival(
    document: Mapping[str, object],
    *,
    stack_limits: Mapping[str, int] | None = None,
) -> SurvivalState:
    if document.get("version") != 1:
        raise SaveFormatError("Unsupported survival-state schema")
    if set(document) != {"version", "inventory", "health", "looted_chests"}:
        raise SaveFormatError("Survival-state schema contains unexpected fields")
    inventory = document.get("inventory")
    health = document.get("health")
    chests = document.get("looted_chests")
    if not isinstance(inventory, dict) or not isinstance(chests, list):
        raise SaveFormatError("Survival-state collections have invalid types")
    if not isinstance(health, int) or isinstance(health, bool):
        raise SaveFormatError("Survival-state health has an invalid type")
    try:
        normalized = _survival_document_v1(inventory, health, chests)
        slots, overflow = migrate_legacy_inventory(
            normalized["inventory"], stack_limits=stack_limits
        )
    except (TypeError, ValueError) as exc:
        raise SaveFormatError(f"Invalid survival-state value: {exc}") from exc
    if len(normalized["looted_chests"]) != len(chests):
        raise SaveFormatError("Survival-state file contains duplicate chest keys")
    return SurvivalState(
        inventory=dict(normalized["inventory"]),
        health=int(normalized["health"]),
        looted_chests=frozenset(
            tuple(chest) for chest in normalized["looted_chests"]
        ),
        inventory_slots=slots,
        migration_overflow=overflow,
        schema_version=1,
    )


def _require_json_integer(
    value: object,
    label: str,
    *,
    minimum: int,
    maximum: int,
) -> int:
    try:
        return _validate_integer(value, label, minimum=minimum, maximum=maximum)
    except ValueError as exc:
        raise SaveFormatError(str(exc)) from exc


def _decode_v2_survival(document: Mapping[str, object]) -> SurvivalState:
    expected_fields = {
        "version",
        "inventory_slots",
        "migration_overflow",
        "equipment",
        "selected_hotbar_slot",
        "health",
        "respawn_point",
        "looted_chests",
        "villager_state",
    }
    if document.get("version") != 2:
        raise SaveFormatError("Unsupported survival-state schema")
    optional_fields = {"stations", "enderman_state", "player_session", "boat_state"}
    if not expected_fields <= set(document) <= expected_fields | optional_fields:
        raise SaveFormatError("Survival-state schema contains unexpected fields")
    if "enderman_state" in document and not isinstance(document["enderman_state"], dict):
        raise SaveFormatError("Enderman block state must be an object")

    raw_slots = document["inventory_slots"]
    raw_overflow = document["migration_overflow"]
    raw_equipment = document["equipment"]
    raw_chests = document["looted_chests"]
    raw_stations = document.get("stations", [])
    if not all(isinstance(value, list) for value in (
        raw_slots, raw_overflow, raw_equipment, raw_chests, raw_stations
    )):
        raise SaveFormatError("Survival-state collections have invalid types")

    slots: list[InventorySlot] = []
    for raw_record in raw_slots:
        if not _valid_stack_fields(raw_record, slotted=True):
            raise SaveFormatError("Inventory slot records contain unexpected fields")
        slot = _require_json_integer(
            raw_record["slot"],
            "Inventory slot",
            minimum=0,
            maximum=SURVIVAL_INVENTORY_SLOT_COUNT - 1,
        )
        count = _require_json_integer(
            raw_record["count"], "Item stack count", minimum=1, maximum=_MAX_INT32
        )
        damage = _require_json_integer(
            raw_record["damage"], "Item damage", minimum=0, maximum=_MAX_INT32
        )
        try:
            slots.append(InventorySlot(slot, raw_record["item"], count, damage, raw_record.get("contents")))
        except ValueError as exc:
            raise SaveFormatError(f"Invalid inventory slot: {exc}") from exc
    slots.sort(key=lambda record: record.slot)
    if len({record.slot for record in slots}) != len(slots):
        raise SaveFormatError("Inventory contains duplicate slot records")

    overflow: list[ItemStackState] = []
    for raw_record in raw_overflow:
        if not _valid_stack_fields(raw_record):
            raise SaveFormatError("Migration overflow records contain unexpected fields")
        count = _require_json_integer(
            raw_record["count"], "Item stack count", minimum=1, maximum=_MAX_INT32
        )
        damage = _require_json_integer(
            raw_record["damage"], "Item damage", minimum=0, maximum=_MAX_INT32
        )
        try:
            overflow.append(ItemStackState(raw_record["item"], count, damage, raw_record.get("contents")))
        except ValueError as exc:
            raise SaveFormatError(f"Invalid migration overflow: {exc}") from exc

    equipment: list[EquipmentSlot] = []
    for raw_record in raw_equipment:
        if not isinstance(raw_record, dict) or set(raw_record) != {
            "slot", "item", "damage"
        }:
            raise SaveFormatError("Equipment records contain unexpected fields")
        damage = _require_json_integer(
            raw_record["damage"], "Item damage", minimum=0, maximum=_MAX_INT32
        )
        try:
            equipment.append(
                EquipmentSlot(raw_record["slot"], raw_record["item"], damage)
            )
        except ValueError as exc:
            raise SaveFormatError(f"Invalid equipment record: {exc}") from exc
    order = {slot: index for index, slot in enumerate(SURVIVAL_EQUIPMENT_SLOTS)}
    equipment.sort(key=lambda record: order[record.slot])
    if len({record.slot for record in equipment}) != len(equipment):
        raise SaveFormatError("Equipment contains duplicate slot records")

    selected = _require_json_integer(
        document["selected_hotbar_slot"],
        "Selected hotbar slot",
        minimum=0,
        maximum=SURVIVAL_HOTBAR_SLOT_COUNT - 1,
    )
    health = _require_json_integer(
        document["health"], "Survival health", minimum=0, maximum=_MAX_INT32
    )
    respawn_value = document["respawn_point"]
    if respawn_value is not None:
        if not isinstance(respawn_value, dict) or set(respawn_value) != {
            "dimension", "x", "y", "z"
        }:
            raise SaveFormatError("Respawn point contains unexpected fields")
        for coordinate in ("x", "y", "z"):
            _require_json_integer(
                respawn_value[coordinate],
                "Respawn coordinate",
                minimum=-(2**31),
                maximum=_MAX_INT32,
            )
    try:
        respawn = _normalize_respawn_point(respawn_value)
        normalized_chests = _normalize_looted_chests(raw_chests)
        villagers = _normalize_villager_state(document["villager_state"])
        inventory = _aggregate_inventory(slots, overflow)
        stations = _normalize_stations(raw_stations)
        endermen = _normalize_enderman_state(document.get("enderman_state"))
        session = normalize_player_session(document.get("player_session"))
        boats = normalize_boat_save(document.get("boat_state"))
    except (TypeError, ValueError) as exc:
        raise SaveFormatError(f"Invalid survival-state value: {exc}") from exc
    if len(normalized_chests) != len(raw_chests):
        raise SaveFormatError("Survival-state file contains duplicate chest keys")
    return SurvivalState(
        inventory=inventory,
        health=health,
        looted_chests=frozenset(normalized_chests),
        inventory_slots=tuple(slots),
        equipment=tuple(equipment),
        selected_hotbar_slot=selected,
        respawn_point=respawn,
        villager_state=villagers,
        migration_overflow=tuple(overflow),
        schema_version=2,
        stations=stations,
        enderman_state=endermen,
        player_session=session,
        boat_state=boats,
    )


def decode_survival_state(
    data: bytes,
    *,
    stack_limits: Mapping[str, int] | None = None,
) -> SurvivalState:
    """Validate and decode a legacy VXSV1 or current VXSV2 save."""

    magic, document = _decode_survival_document(data)
    if magic == _SURVIVAL_MAGIC_V1:
        return _decode_v1_survival(document, stack_limits=stack_limits)
    return _decode_v2_survival(document)


def load_survival_state(
    path: Path,
    *,
    stack_limits: Mapping[str, int] | None = None,
) -> SurvivalState:
    path = Path(path)
    if not path.is_file():
        return SurvivalState.empty()
    return decode_survival_state(path.read_bytes(), stack_limits=stack_limits)


def save_survival_state(
    path: Path,
    inventory: Mapping[str, int] | None = None,
    health: int = 20,
    looted_chests: Iterable[LootedChestKey] = (),
    *,
    inventory_slots: object | None = None,
    equipment: object = (),
    selected_hotbar_slot: int = 0,
    respawn_point: object | None = None,
    villager_state: object | None = None,
    migration_overflow: object = (),
    stack_limits: Mapping[str, int] | None = None,
    stations: object = (),
    enderman_state: object | None = None,
    player_session: object | None = None,
    boat_state: object | None = None,
) -> None:
    _atomic_write(
        Path(path),
        encode_survival_state(
            inventory,
            health,
            looted_chests,
            inventory_slots=inventory_slots,
            equipment=equipment,
            selected_hotbar_slot=selected_hotbar_slot,
            respawn_point=respawn_point,
            villager_state=villager_state,
            migration_overflow=migration_overflow,
            stack_limits=stack_limits,
            stations=stations,
            enderman_state=enderman_state,
            player_session=player_session,
            boat_state=boat_state,
        ),
    )
