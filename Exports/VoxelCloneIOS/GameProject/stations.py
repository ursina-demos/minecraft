"""Persistent chest and furnace contents, independent of any open interface.

Station keys include the dimension so identical coordinates in two realms
never share contents. Mutating a returned state changes that station directly;
closing a view does not relinquish the station's items. Removing a station is
the one operation that returns its contents and clears every live state alias.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
import math
from typing import Final

from furnace import COOK_SECONDS, FurnaceState
from loot import (ITEM_DEFINITIONS, SHULKER_BOX_ITEM, ItemStack, furnace_fuel_seconds,
                  item_stack_limit, item_stack_from_record, item_stack_record)


StationKey = tuple[str, int, int, int]
MAX_STATIONS: Final[int] = 4096
CHEST_SLOT_COUNT: Final[int] = 27
MAX_FURNACE_BURN_SECONDS: Final[float] = max(
    furnace_fuel_seconds(item) for item in ITEM_DEFINITIONS
)
_MIN_COORDINATE: Final[int] = -(2**31)
_MAX_COORDINATE: Final[int] = 2**31 - 1
_KEY_FIELDS: Final[frozenset[str]] = frozenset(("dimension", "x", "y", "z", "kind"))
_CHEST_FIELDS: Final[frozenset[str]] = _KEY_FIELDS | {"slots"}
_FRAME_FIELDS: Final[frozenset[str]] = _KEY_FIELDS | {"item", "rotation"}
_FURNACE_FIELDS: Final[frozenset[str]] = _KEY_FIELDS | {
    "input", "fuel", "output", "burn_remaining", "burn_total", "cook_elapsed",
}
_STACK_FIELDS: Final[frozenset[str]] = frozenset(("item", "count", "damage"))


def _integer(value: object, *, minimum: int, maximum: int, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(f"{label} must be an integer from {minimum} to {maximum}")
    return value


def _station_key(value: object) -> StationKey:
    if not isinstance(value, (tuple, list)) or len(value) != 4:
        raise ValueError("Station key must contain dimension, x, y and z")
    dimension, x, y, z = value
    if not isinstance(dimension, str) or dimension not in ("overworld", "nether", "end"):
        raise ValueError("Station dimension must be overworld, nether or end")
    coordinates = tuple(
        _integer(coordinate, minimum=_MIN_COORDINATE, maximum=_MAX_COORDINATE, label=f"Station {axis}")
        for axis, coordinate in zip(("x", "y", "z"), (x, y, z))
    )
    return (dimension, *coordinates)


def _record(value: object, fields: frozenset[str], label: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping) or set(value) != fields:
        raise ValueError(f"{label} must contain exactly: {', '.join(sorted(fields))}")
    return value


def _validated_stack(stack: object) -> ItemStack:
    if not isinstance(stack, ItemStack):
        raise ValueError("Station slot must contain an ItemStack or None")
    if stack.count > item_stack_limit(stack.item):
        raise ValueError(f"Station stack exceeds the slot limit for {stack.item}")
    # ItemStack already validates known items, positive counts and remaining
    # durability. Reconstructing also checks objects supplied by extensions.
    return ItemStack(stack.item, stack.count, stack.damage, stack.contents)


def _read_stack(value: object, *, slotted: bool = False) -> ItemStack | None:
    if value is None and not slotted:
        return None
    fields = _STACK_FIELDS | ({"slot"} if slotted else set())
    if isinstance(value, Mapping) and "contents" in value:
        fields = fields | {"contents"}
    record = _record(value, fields, "Station stack")
    item = record["item"]
    if not isinstance(item, str) or item not in ITEM_DEFINITIONS:
        raise ValueError("Station stack item must be a known item key")
    count = _integer(record["count"], minimum=1, maximum=item_stack_limit(item), label="Stack count")
    maximum = max(0, ITEM_DEFINITIONS[item].max_durability - 1)
    damage = _integer(record["damage"], minimum=0, maximum=maximum, label="Stack damage")
    return ItemStack(item, count, damage, record.get("contents"))


def _write_stack(stack: ItemStack | None) -> dict[str, object] | None:
    if stack is None:
        return None
    value = _validated_stack(stack)
    return item_stack_record(value)


def _timer(value: object, *, maximum: float, label: str, exclusive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a finite number")
    try:
        seconds = float(value)
    except (OverflowError, ValueError) as exc:
        raise ValueError(f"{label} must be a finite number") from exc
    if not math.isfinite(seconds) or seconds < 0.0 or seconds > maximum or (exclusive and seconds == maximum):
        relation = "less than" if exclusive else "at most"
        raise ValueError(f"{label} must be nonnegative and {relation} {maximum} seconds")
    return seconds


def _furnace_timers(state: FurnaceState) -> tuple[float, float, float]:
    remaining = _timer(state.burn_remaining, maximum=MAX_FURNACE_BURN_SECONDS, label="Remaining fuel time")
    total = _timer(state.burn_total, maximum=MAX_FURNACE_BURN_SECONDS, label="Total fuel time")
    cooking = _timer(state.cook_elapsed, maximum=COOK_SECONDS, exclusive=True, label="Cooking time")
    if remaining > total:
        raise ValueError("Remaining fuel time must not exceed total fuel time")
    return remaining, total, cooking


@dataclass(slots=True)
class ChestState:
    slots: list[ItemStack | None] = field(default_factory=lambda: [None] * CHEST_SLOT_COUNT)
    kind: str = "chest"

    def __post_init__(self) -> None:
        if not isinstance(self.slots, (list, tuple)) or len(self.slots) != CHEST_SLOT_COUNT:
            raise ValueError(f"Chest must contain exactly {CHEST_SLOT_COUNT} slots")
        if self.kind not in {"chest", "shulker_box"}:
            raise ValueError("Chest kind must be chest or shulker_box")
        self.slots = [None if stack is None else _validated_stack(stack) for stack in self.slots]
        if any(not self.accepts(stack) for stack in self.slots):
            raise ValueError("Shulker boxes cannot contain other shulker boxes")

    def accepts(self, stack: ItemStack | None) -> bool:
        return stack is None or self.kind != "shulker_box" or stack.item != SHULKER_BOX_ITEM


@dataclass(slots=True)
class ItemFrameState:
    item: ItemStack | None = None
    rotation: int = 0

    def __post_init__(self) -> None:
        if self.item is not None:
            self.item = _validated_stack(self.item)
            if self.item.count != 1:
                raise ValueError("An item frame can hold exactly one item")
        self.rotation = _integer(self.rotation, minimum=0, maximum=7, label="Frame rotation")


StationState = ChestState | FurnaceState | ItemFrameState


def _initial_chest(stacks: Iterable[ItemStack]) -> ChestState:
    """Build a local chest atomically, merging stacks without discarding overflow."""

    slots: list[ItemStack | None] = [None] * CHEST_SLOT_COUNT
    try:
        iterator = iter(stacks)
    except TypeError as exc:
        raise ValueError("Initial chest contents must be an iterable of ItemStacks") from exc
    for stack in iterator:
        if not isinstance(stack, ItemStack):
            raise ValueError("Initial chest contents must contain only ItemStacks")
        # Initial loot may be an aggregate count and is split into native slots.
        # Serialized slot records, by contrast, must already obey slot limits.
        validated = ItemStack(stack.item, stack.count, stack.damage, stack.contents)
        remaining = validated.count
        limit = item_stack_limit(validated.item)
        for index, current in enumerate(slots):
            if current is None or (current.item, current.damage) != (validated.item, validated.damage):
                continue
            amount = min(remaining, limit - current.count)
            if amount:
                slots[index] = current.with_count(current.count + amount)
                remaining -= amount
            if not remaining:
                break
        if not remaining:
            continue
        for index, current in enumerate(slots):
            if current is not None:
                continue
            amount = min(remaining, limit)
            slots[index] = validated.with_count(amount)
            remaining -= amount
            if not remaining:
                break
        if remaining:
            raise ValueError("Initial chest contents exceed 27 slots; no station was created")
    return ChestState(slots)


class StationStore:
    """Bounded persistent storage for all known containers in both dimensions."""

    def __init__(self, records: Iterable[Mapping[str, object]] = ()) -> None:
        if isinstance(records, (str, bytes, Mapping)):
            raise ValueError("Station snapshot must be an iterable of records")
        try:
            iterator = iter(records)
        except TypeError as exc:
            raise ValueError("Station snapshot must be an iterable of records") from exc
        states: dict[StationKey, StationState] = {}
        for value in iterator:
            if len(states) >= MAX_STATIONS:
                raise ValueError(f"Station snapshot exceeds {MAX_STATIONS} containers")
            if not isinstance(value, Mapping):
                raise ValueError("Station record must be an object")
            kind = value.get("kind")
            if kind in {"chest", "shulker_box"}:
                record = _record(value, _CHEST_FIELDS, "Chest record")
            elif kind == "item_frame":
                record = _record(value, _FRAME_FIELDS, "Item frame record")
            elif kind == "furnace":
                record = _record(value, _FURNACE_FIELDS, "Furnace record")
            else:
                raise ValueError("Station kind must be chest, shulker_box, item_frame or furnace")
            key = _station_key((record["dimension"], record["x"], record["y"], record["z"]))
            if key in states:
                raise ValueError("Station snapshot contains a duplicate dimension/position key")
            if kind in {"chest", "shulker_box"}:
                entries = record["slots"]
                if not isinstance(entries, (list, tuple)) or len(entries) > CHEST_SLOT_COUNT:
                    raise ValueError("Chest slots must be a list of at most 27 occupied slot records")
                slots: list[ItemStack | None] = [None] * CHEST_SLOT_COUNT
                for entry in entries:
                    stack = _read_stack(entry, slotted=True)
                    index = _integer(entry["slot"], minimum=0, maximum=CHEST_SLOT_COUNT - 1, label="Chest slot")
                    if slots[index] is not None:
                        raise ValueError("Chest snapshot contains a duplicate slot")
                    slots[index] = stack
                state: StationState = ChestState(slots, kind=str(kind))
            elif kind == "item_frame":
                state = ItemFrameState(_read_stack(record["item"]), record["rotation"])
            else:
                state = FurnaceState(
                    input=_read_stack(record["input"]),
                    fuel=_read_stack(record["fuel"]),
                    output=_read_stack(record["output"]),
                    burn_remaining=record["burn_remaining"],
                    burn_total=record["burn_total"],
                    cook_elapsed=record["cook_elapsed"],
                )
                state.burn_remaining, state.burn_total, state.cook_elapsed = _furnace_timers(state)
            states[key] = state
        self._states = states

    @classmethod
    def from_snapshot(cls, records: Iterable[Mapping[str, object]]) -> "StationStore":
        return cls(records)

    def __len__(self) -> int:
        return len(self._states)

    def get(self, key: StationKey) -> StationState | None:
        return self._states.get(_station_key(key))

    def _require_capacity(self) -> None:
        if len(self._states) >= MAX_STATIONS:
            raise ValueError(f"Station limit of {MAX_STATIONS} containers reached")

    def get_or_create_chest(
        self,
        key: StationKey,
        initial_stacks: Iterable[ItemStack] = (),
    ) -> ChestState:
        normalized = _station_key(key)
        existing = self._states.get(normalized)
        if existing is not None:
            if not isinstance(existing, ChestState) or existing.kind != "chest":
                raise ValueError("Station key already belongs to another station kind")
            return existing
        self._require_capacity()
        state = _initial_chest(initial_stacks)
        self._states[normalized] = state
        return state

    def get_or_create_shulker_box(self, key: StationKey, stack: ItemStack | None = None) -> ChestState:
        """Own the placed box contents; an existing station is never re-seeded."""
        normalized = _station_key(key)
        existing = self._states.get(normalized)
        if existing is not None:
            if not isinstance(existing, ChestState) or existing.kind != "shulker_box":
                raise ValueError("Station key already belongs to another station kind")
            return existing
        self._require_capacity()
        if stack is not None:
            stack = _validated_stack(stack)
            if stack.item != SHULKER_BOX_ITEM or stack.count != 1:
                raise ValueError("Placed shulker box needs one shulker-box item")
        contents = stack.contents if stack is not None else None
        state = ChestState(list(contents) if contents is not None else [None] * CHEST_SLOT_COUNT, kind="shulker_box")
        self._states[normalized] = state
        return state

    def extract_shulker_box(self, key: StationKey) -> ItemStack | None:
        """Move all 27 slots into one portable item exactly once, clearing aliases."""
        normalized = _station_key(key)
        state = self._states.get(normalized)
        if state is None:
            return None
        if not isinstance(state, ChestState) or state.kind != "shulker_box":
            raise ValueError("Station is not a shulker box")
        # Validate before changing either owner, including illicit nested inserts.
        result = ItemStack(SHULKER_BOX_ITEM, contents=tuple(state.slots))
        del self._states[normalized]
        state.slots[:] = [None] * CHEST_SLOT_COUNT
        return result

    def get_or_create_item_frame(self, key: StationKey, initial_item: ItemStack | None = None) -> ItemFrameState:
        normalized = _station_key(key)
        existing = self._states.get(normalized)
        if existing is not None:
            if not isinstance(existing, ItemFrameState):
                raise ValueError("Station key already belongs to another station kind")
            return existing
        self._require_capacity()
        state = ItemFrameState(initial_item)
        self._states[normalized] = state
        return state

    def set_frame_item(self, key: StationKey, stack: ItemStack) -> bool:
        candidate = ItemFrameState(stack)
        state = self.get_or_create_item_frame(key)
        if state.item is not None:
            return False
        state.item, state.rotation = candidate.item, 0
        return True

    def take_frame_item(self, key: StationKey) -> ItemStack | None:
        state = self._states.get(_station_key(key))
        if state is None:
            return None
        if not isinstance(state, ItemFrameState):
            raise ValueError("Station is not an item frame")
        result = state.item
        state.item, state.rotation = None, 0
        return result

    def rotate_frame_item(self, key: StationKey) -> int:
        state = self.get_or_create_item_frame(key)
        if state.item is not None:
            state.rotation = (state.rotation + 1) % 8
        return state.rotation

    def get_or_create_furnace(self, key: StationKey) -> FurnaceState:
        normalized = _station_key(key)
        existing = self._states.get(normalized)
        if existing is not None:
            if not isinstance(existing, FurnaceState):
                raise ValueError("Station key already belongs to a chest")
            return existing
        self._require_capacity()
        state = FurnaceState()
        self._states[normalized] = state
        return state

    def remove(self, key: StationKey) -> tuple[ItemStack, ...]:
        """Relinquish contents once and clear state still referenced by an open UI."""

        normalized = _station_key(key)
        state = self._states.get(normalized)
        if isinstance(state, ChestState) and state.kind == "shulker_box":
            return (self.extract_shulker_box(normalized),)
        state = self._states.pop(normalized, None)
        if state is None:
            return ()
        if isinstance(state, ChestState):
            stacks = tuple(stack for stack in state.slots if stack is not None)
            state.slots[:] = [None] * CHEST_SLOT_COUNT
        elif isinstance(state, ItemFrameState):
            stacks = (state.item,) if state.item is not None else ()
            state.item, state.rotation = None, 0
        else:
            stacks = tuple(stack for stack in (state.input, state.fuel, state.output) if stack is not None)
            state.input = state.fuel = state.output = None
            state.burn_remaining = state.burn_total = state.cook_elapsed = 0.0
        return stacks

    def tick(self, dt: float) -> bool:
        """Advance every furnace, including those whose interfaces are closed."""

        seconds = _timer(dt, maximum=float("inf"), label="Station elapsed time")
        changed = False
        for state in self._states.values():
            if isinstance(state, FurnaceState):
                changed = state.tick(seconds) or changed
        return changed

    def snapshot(self) -> list[dict[str, object]]:
        """Return detached JSON records without moving or aliasing any items."""

        records: list[dict[str, object]] = []
        for (dimension, x, y, z), state in sorted(self._states.items()):
            record: dict[str, object] = {"dimension": dimension, "x": x, "y": y, "z": z}
            if isinstance(state, ChestState):
                if len(state.slots) != CHEST_SLOT_COUNT:
                    raise ValueError("Chest must retain exactly 27 slots")
                if state.kind not in {"chest", "shulker_box"} or any(not state.accepts(stack) for stack in state.slots):
                    raise ValueError("Invalid container kind or nested shulker box")
                slots = []
                for index, stack in enumerate(state.slots):
                    if stack is not None:
                        slots.append({"slot": index, **_write_stack(stack)})
                record.update(kind=state.kind, slots=slots)
            elif isinstance(state, ItemFrameState):
                checked = ItemFrameState(state.item, state.rotation)
                record.update(kind="item_frame", item=_write_stack(checked.item), rotation=checked.rotation)
            else:
                remaining, total, cooking = _furnace_timers(state)
                record.update(
                    kind="furnace", input=_write_stack(state.input),
                    fuel=_write_stack(state.fuel), output=_write_stack(state.output),
                    burn_remaining=remaining, burn_total=total, cook_elapsed=cooking,
                )
            records.append(record)
        return records
