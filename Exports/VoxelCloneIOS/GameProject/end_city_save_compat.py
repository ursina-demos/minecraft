"""Carry owned End-city rewards between structural layout versions.

Migration happens in memory during the normal survival load. Existing save
formats and their atomic writers retain ownership of persistence. Old looted
keys remain as tombstones, making a second load safe even if terrain and
survival files were saved on opposite sides of a crash.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache

from block_types import AIR, CHEST, ITEM_FRAME
from chunk import world_to_chunk
from end_progress import crystal_key
from stations import StationStore


Position = tuple[int, int, int]
StationKey = tuple[str, int, int, int]


@dataclass(frozen=True)
class EndCityMigration:
    stations: tuple[dict[str, object], ...]
    looted_chests: frozenset[StationKey]
    edits: dict[Position, tuple[int, int]]
    conflicts: tuple[tuple[Position, Position], ...] = ()


def migrate_end_city_records(
    records: Iterable[Mapping[str, object]],
    looted_chests: Iterable[StationKey],
    modifications: Mapping[Position, tuple[int, int]],
    aliases: Mapping[str, Mapping[Position, Position]],
    *,
    frame_rotations: Mapping[Position, int] | None = None,
) -> EndCityMigration:
    """Return detached, lossless records and only absent terrain edits.

An existing destination station or edit always wins. Conflicting source
containers stay at their original positions, with their exact slot contents;
an unedited old container gets a block restored so it remains usable.
"""
    stations = {
        (str(record["dimension"]), int(record["x"]), int(record["y"]), int(record["z"])):
        deepcopy(dict(record)) for record in records
    }
    looted = set(looted_chests)
    edits: dict[Position, tuple[int, int]] = {}
    conflicts = []
    rotations = frame_rotations or {}

    for category, kind, default_block in (
        ("chest", "chest", CHEST), ("frame", "item_frame", ITEM_FRAME),
    ):
        for old, new in aliases.get(category, {}).items():
            if old == new:
                continue
            old_key, new_key = ("end", *old), ("end", *new)
            source = stations.get(old_key)
            source = source if source is not None and source["kind"] == kind else None
            old_edit = modifications.get(old)
            target_edit = modifications.get(new)
            target = stations.get(new_key)
            saved_frame = category == "frame" and target is not None and target["kind"] == "item_frame"
            visited = old_key in looted or source is not None or old_edit is not None or saved_frame
            if not visited:
                continue
            if category == "chest":
                # Retain both identities after the move. A removed/emptied old
                # chest must never seed a second set of structure treasure.
                looted.update((old_key, new_key))
            if saved_frame and target_edit is None:
                # Survival may reach disk before the migrated terrain edit.
                # The saved frame record owns its item, including empty state.
                edits.setdefault(new, (ITEM_FRAME, int(rotations.get(new, 0))))
            # A chest explicitly placed at its original coordinate is owned
            # player construction and stays there through the rebuild.
            placed_source = category == "chest" and old_edit is not None and old_edit[0] == CHEST
            blocked_target = target is not None or target_edit is not None
            if source is not None and (blocked_target or placed_source):
                conflicts.append((old, new))
                if old_edit is None:
                    edits.setdefault(old, (default_block, 0))
                # An emptied old frame may not duplicate its original Elytra
                # if a destination edit prevented relocating its record.
                if (category == "frame" and target_edit is None
                        and (target is None or target["kind"] == "item_frame")):
                    edits.setdefault(new, (ITEM_FRAME, int(rotations.get(new, 0))))
                continue
            if source is not None:
                source.update(x=new[0], y=new[1], z=new[2])
                stations[new_key] = source
                del stations[old_key]
                if category == "frame":
                    edits[new] = (ITEM_FRAME, int(rotations.get(new, 0)))
            elif target is None and target_edit is None and old_edit is not None:
                if old_edit[0] == AIR:
                    edits.setdefault(new, (AIR, 0))
                elif category == "frame" and old_edit[0] == ITEM_FRAME:
                    # A save with an empty-frame terrain marker but no station
                    # record also proves that the original Elytra was taken.
                    edits.setdefault(new, (ITEM_FRAME, int(rotations.get(new, 0))))

    return EndCityMigration(
        tuple(stations[key] for key in sorted(stations)), frozenset(looted), edits,
        tuple(conflicts),
    )


def _reward_aliases(generator: object, positions: Iterable[Position]):
    from end_structures import legacy_end_city_reward_aliases

    lookup = getattr(generator, "structure_plans_in_bounds", None)
    aliases = {"chest": {}, "frame": {}, "shulker": {}}
    if not callable(lookup):
        return aliases
    plans = {}
    for x, _y, z in positions:
        for plan in lookup(x, x, z, z):
            plans[(plan.center_x, plan.center_z)] = plan
    for plan in plans.values():
        for category, mapping in legacy_end_city_reward_aliases(plan).items():
            aliases[category].update(mapping)
    return aliases


def migrate_end_city_survival(
    world: object, store: StationStore, looted_chests: set[StationKey],
) -> tuple[StationStore, set[StationKey]]:
    """Integrate detached migration with the world's normal dirty tracking."""
    state = getattr(world, "_dimension_states", {}).get("end")
    if not isinstance(state, Mapping):
        return store, looted_chests
    generator = state.get("generator")
    modifications = state.get("modifications", {})
    records = store.snapshot()
    positions = set(modifications)
    positions.update(key[1:] for key in looted_chests if key[0] == "end")
    positions.update((int(r["x"]), int(r["y"]), int(r["z"]))
                     for r in records if r["dimension"] == "end")
    if not positions or not callable(getattr(generator, "structure_plans_in_bounds", None)):
        return store, looted_chests
    aliases = _reward_aliases(generator, positions)
    if not any(aliases.values()):
        return store, looted_chests
    rotations = {}
    frame_lookup = getattr(generator, "item_frame_at", None)
    if callable(frame_lookup):
        for new in aliases["frame"].values():
            frame = frame_lookup(*new)
            rotations[new] = int(getattr(frame, "rotation", 0))
    result = migrate_end_city_records(records, looted_chests, modifications, aliases,
                                     frame_rotations=rotations)
    migrated_store = StationStore.from_snapshot(result.stations)
    for position, value in result.edits.items():
        coord = world_to_chunk(position[0], position[2])
        if getattr(world, "dimension", "overworld") == "end" and coord in getattr(world, "chunks", {}):
            world.set_block(*position, *value)
        else:
            modifications[position] = value
            state.setdefault("by_chunk", {}).setdefault(coord, {})[position] = value
            state["dirty"] = True
            if getattr(world, "dimension", "overworld") == "end":
                world._save_dirty = True
                world._world_revision = int(getattr(world, "_world_revision", 0)) + 1
                if getattr(world, "_active_generation_coord", None) == coord:
                    world._cancel_active_generation(requeue=True)
    return migrated_store, set(result.looted_chests)


@lru_cache(maxsize=2048)
def _legacy_shulker_keys(generator: object, position: Position) -> tuple[str, ...]:
    aliases = _reward_aliases(generator, (position,))
    return tuple(crystal_key(old) for old, new in aliases["shulker"].items() if new == position)


def legacy_end_shulker_defeated(generator: object, position, defeated: Iterable[str]) -> bool:
    """Accept the old immutable guard identity without duplicating progress."""
    key = crystal_key(position)
    defeated = set(defeated)
    if key in defeated:
        return True
    if not defeated or not callable(getattr(generator, "structure_plans_in_bounds", None)):
        return False
    voxel = tuple(int(part) for part in key.split(","))
    return any(old in defeated for old in _legacy_shulker_keys(generator, voxel))
