"""Conservative Enderman terrain handling, carried visuals and save ledger.

World mutations use the ordinary edit path. A block belongs to exactly one of
the world, a carrier, a pending return or the existing at-most-once loot event.
Rendering imports are lazy so save normalization and behavior remain headless.
"""
from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from functools import lru_cache
from typing import Callable

from block_types import AIR, CLAY, DIRT, GRASS, GRAVEL, SAND, is_solid_block
from settings import CHUNK_HEIGHT, CHUNK_SIZE_X, CHUNK_SIZE_Z
from voxel_raycast import voxel_dda

ENDERMAN_CARRY_BLOCKS = frozenset((GRASS, DIRT, SAND, GRAVEL, CLAY))
ENDERMAN_PICKUP_INTERVAL = (8.0, 24.0)
ENDERMAN_PLACE_INTERVAL = (12.0, 30.0)
ENDERMAN_BLOCK_REACH = 2.75
ENDERMAN_MAX_CARRIERS = 64
ENDERMAN_MAX_OWNED_BLOCKS = 256
_DIMENSIONS = frozenset(("overworld", "nether", "end"))


def _origin(value):
    if (not isinstance(value, (list, tuple)) or len(value) != 4
            or not isinstance(value[0], str) or value[0] not in _DIMENSIONS):
        return None
    if any(type(v) is not int or abs(v) > 30_000_000 for v in value[1:]):
        return None
    if not 0 <= value[2] < CHUNK_HEIGHT:
        return None
    return tuple(value)


def normalize_enderman_block_state(value: object, *, strict: bool = False) -> dict:
    """Validate a bounded carry ledger without importing the rendering stack."""
    result = {"version": 1, "carriers": [], "returns": []}
    if not isinstance(value, Mapping):
        if strict:
            raise ValueError("Enderman state must be a mapping")
        return result
    if strict and (set(value) != set(result) or type(value.get("version")) is not int or value["version"] != 1):
        raise ValueError("Invalid Enderman state fields or version")
    seen_origins, seen_slots = set(), set()
    for name, limit in (("carriers", ENDERMAN_MAX_CARRIERS), ("returns", ENDERMAN_MAX_OWNED_BLOCKS)):
        if name == "returns":
            limit -= len(result["carriers"])
        raw = value.get(name, ())
        if not isinstance(raw, (list, tuple)):
            if strict:
                raise ValueError("Enderman records must be lists")
            continue
        if strict and len(raw) > limit:
            raise ValueError("Too many Enderman records")
        for record in raw[:limit]:
            if not isinstance(record, Mapping):
                continue
            allowed = {"block", "origin", "slot", "dimension", "position"} if name == "carriers" else {"block", "origin"}
            if strict and set(record) != allowed:
                raise ValueError("Invalid Enderman record fields")
            block = record.get("block")
            origin = _origin(record.get("origin"))
            if type(block) is not int or block not in ENDERMAN_CARRY_BLOCKS or origin is None or origin in seen_origins:
                continue
            normalized = {"block": block, "origin": list(origin)}
            if name == "carriers":
                slot, dimension, position = record.get("slot"), record.get("dimension"), record.get("position")
                if (type(slot) is not int or not 0 <= slot < 1_000_000 or slot in seen_slots
                        or not isinstance(dimension, str) or dimension not in _DIMENSIONS):
                    continue
                if not isinstance(position, (tuple, list)) or len(position) != 3:
                    continue
                if any(type(v) not in (int, float) or abs(v) > 30_000_000 or not math.isfinite(v) for v in position):
                    continue
                if not 0 <= position[1] < CHUNK_HEIGHT:
                    continue
                normalized.update(slot=slot, dimension=dimension, position=list(map(float, position)))
                seen_slots.add(slot)
            seen_origins.add(origin)
            result[name].append(normalized)
        if strict and len(result[name]) != len(raw):
            raise ValueError("Malformed or duplicate Enderman records")
    result["carriers"].sort(key=lambda r: r["slot"])
    result["returns"].sort(key=lambda r: (r["origin"], r["block"]))
    return result


@lru_cache(maxsize=1)
def _carry_atlas():
    from ursina import Texture
    from settings import ATLAS_PATH
    return Texture(str(ATLAS_PATH), filtering="nearest")


def _default_visual(state, block):
    from ursina import Entity
    from item_visuals import assign_item_model, configure_item_shader, make_block_item_mesh
    entity = Entity(parent=state.entity, name="enderman_carried_block", model=None,
                    texture=_carry_atlas(),
                    position=(0, 1.0, .82), scale=.62, collider=None)
    assign_item_model(entity, make_block_item_mesh(block))
    configure_item_shader(entity, entity.texture)
    return entity


class EndermanBlockController:
    def __init__(self, world, *, occupied: Callable | None = None,
                 visual_factory: Callable | None = _default_visual):
        self.world = world
        self.occupied = occupied
        self.visual_factory = visual_factory
        self.pending_returns: list[dict] = []
        self._reserved_origins: set[tuple] = set()

    @staticmethod
    def carried_block(state) -> int:
        block = getattr(state, "enderman_carried_block", AIR)
        return block if block in ENDERMAN_CARRY_BLOCKS else AIR

    def _sync_visual(self, state):
        block = self.carried_block(state)
        visual = getattr(state, "enderman_block_visual", None)
        live = bool(block and getattr(state.entity, "enabled", True) and state.health > 0
                    and not getattr(state, "death_started", False))
        shader_input = getattr(state.entity, "set_shader_input", None)
        if callable(shader_input):
            shader_input("mob_carry_block", float(bool(block)))
        if not block:
            if visual is not None:
                try:
                    visual.enabled = False
                    from ursina import destroy
                    destroy(visual)
                except Exception:
                    pass
            state.enderman_block_visual = None
            return
        if visual is None and live and self.visual_factory is not None:
            try:
                visual = self.visual_factory(state, block)
                state.enderman_block_visual = visual
            except Exception:
                return
        if visual is not None:
            visual.enabled = live
            setter = getattr(visual, "set_shader_input", None)
            if callable(setter):
                setter("item_brightness", float(getattr(self.world, "world_brightness", 1.0)))

    def _loaded(self, cell) -> bool:
        chunks = getattr(self.world, "chunks", None)
        return (0 <= cell[1] < CHUNK_HEIGHT and
                (chunks is None or (cell[0] // CHUNK_SIZE_X, cell[2] // CHUNK_SIZE_Z) in chunks))

    def _occupied(self, cell, state=None) -> bool:
        if self.occupied is not None and self.occupied(cell):
            return True
        if state is None:
            return False
        x, y, z = cell
        entity = state.entity
        return (x < entity.x + .45 and x + 1 > entity.x - .45
                and z < entity.z + .45 and z + 1 > entity.z - .45
                and y < entity.y + 2.9 and y + 1 > entity.y)

    def _visible(self, state, cell, *, pickup=False) -> bool:
        eye = (float(state.entity.x), float(state.entity.y) + 2.55, float(state.entity.z))
        center = tuple(v + .5 for v in cell)
        direction = tuple(center[i] - eye[i] for i in range(3))
        distance = math.sqrt(sum(v * v for v in direction))
        hit = voxel_dda(eye, direction, distance, self.world.get_block,
                        is_targetable=lambda block: block != AIR)
        return hit is not None and hit.voxel == cell if pickup else hit is None

    def _set(self, cell, block) -> bool:
        try:
            return bool(self.world.set_block(*cell, block))
        except Exception:
            # An edit callback can raise after the chunk committed the edit.
            # Reading that committed state prevents losing/duplicating carry.
            return self.world.get_block(*cell) == block

    def try_pickup(self, state, cell) -> bool:
        cell = tuple(map(int, cell))
        if (state.blueprint.key != "enderman" or self.carried_block(state)
                or state.health <= 0 or state.death_started or not state.entity.enabled
                or state.anger_remaining > 0 or not self._loaded(cell)):
            return False
        if (len(self._reserved_origins) >= ENDERMAN_MAX_OWNED_BLOCKS
                or len(self._reserved_origins) - len(self.pending_returns) >= ENDERMAN_MAX_CARRIERS):
            return False
        block = self.world.get_block(*cell)
        origin = (str(self.world.dimension), *cell)
        horizontal = math.hypot(cell[0] + .5 - state.entity.x, cell[2] + .5 - state.entity.z)
        if (origin in self._reserved_origins or block not in ENDERMAN_CARRY_BLOCKS or horizontal > ENDERMAN_BLOCK_REACH
                or abs(cell[1] - state.entity.y) > 1.01
                or self.world.get_block(cell[0], cell[1] + 1, cell[2]) != AIR
                or not self._visible(state, cell, pickup=True)):
            return False
        if not self._set(cell, AIR):
            return False
        state.enderman_carried_block = block
        state.enderman_block_origin = origin
        self._reserved_origins.add(origin)
        state.enderman_block_cooldown = state.rng.uniform(*ENDERMAN_PLACE_INTERVAL)
        self._sync_visual(state)
        return True

    def try_place(self, state, cell) -> bool:
        cell = tuple(map(int, cell))
        block = self.carried_block(state)
        if (not block or state.health <= 0 or state.death_started or not state.entity.enabled
                or state.anger_remaining > 0 or not self._loaded(cell)
                or math.hypot(cell[0] + .5 - state.entity.x, cell[2] + .5 - state.entity.z) > ENDERMAN_BLOCK_REACH
                or abs(cell[1] - state.entity.y) > 1.01 or self._occupied(cell, state)
                or self.world.get_block(*cell) != AIR
                or not is_solid_block(self.world.get_block(cell[0], cell[1] - 1, cell[2]))
                or self.world.get_block(cell[0], cell[1] + 1, cell[2]) != AIR
                or not self._visible(state, cell)):
            return False
        if not self._set(cell, block):
            return False
        self.take_for_drop(state)
        state.enderman_block_cooldown = state.rng.uniform(*ENDERMAN_PICKUP_INTERVAL)
        return True

    def update(self, state, dt: float) -> bool:
        if state.blueprint.key != "enderman":
            return False
        self._sync_visual(state)
        if not state.entity.enabled or state.health <= 0 or state.death_started or state.anger_remaining > 0:
            return False
        state.enderman_block_cooldown = max(0.0, state.enderman_block_cooldown - max(0.0, float(dt)))
        if state.enderman_block_cooldown > 0:
            return False
        carrying = bool(self.carried_block(state))
        state.enderman_block_cooldown = state.rng.uniform(*(ENDERMAN_PLACE_INTERVAL if carrying else ENDERMAN_PICKUP_INTERVAL))
        x, y, z = map(math.floor, (state.entity.x, state.entity.y, state.entity.z))
        offsets = [(dx, dy, dz) for dx in range(-2, 3) for dz in range(-2, 3)
                   for dy in (-1, 0, 1) if dx or dz]
        state.rng.shuffle(offsets)
        action = self.try_place if carrying else self.try_pickup
        return any(action(state, (x + dx, y + dy, z + dz)) for dx, dy, dz in offsets)

    def take_for_drop(self, state) -> int:
        """Transfer ownership once to a loot event, then detach carry visuals."""
        block = self.carried_block(state)
        self._reserved_origins.discard(getattr(state, "enderman_block_origin", None))
        state.enderman_carried_block = AIR
        state.enderman_block_origin = None
        self._sync_visual(state)
        return block

    def _try_return(self, record) -> bool:
        dimension, x, y, z = record["origin"]
        block, cell = record["block"], (x, y, z)
        if dimension == self.world.dimension and self._loaded(cell):
            if self.world.get_block(*cell) == AIR and not self._occupied(cell):
                return self._set(cell, block)
            # A player may have filled the original hole. Place beside it only
            # into visible loaded, supported air, never overwrite their edit.
            for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                candidate = (x + dx, y, z + dz)
                if (self._loaded(candidate) and self.world.get_block(*candidate) == AIR
                        and not self._occupied(candidate)
                        and is_solid_block(self.world.get_block(candidate[0], y - 1, candidate[2]))):
                    return self._set(candidate, block)
            return False
        # The ordinary CAS path supports explicit edits in parked dimensions.
        states = getattr(self.world, "_dimension_states", {})
        existing = states.get(dimension, {}).get("modifications", {}).get(cell)
        compare = getattr(self.world, "compare_and_set_block_in_dimension", None)
        if existing == (AIR, 0) and callable(compare):
            return bool(compare(dimension, x, y, z, AIR, block))
        return False

    def clear(self, state, *, restore=True) -> bool:
        block, origin = self.carried_block(state), state.enderman_block_origin
        record = None
        if block and restore and origin is not None:
            record = {"block": block, "origin": list(origin)}
            if not self._try_return(record):
                self.pending_returns.append(record)
            else:
                record = None
        self.take_for_drop(state)
        if record is not None:
            self._reserved_origins.add(tuple(record["origin"]))
        state.enderman_block_cooldown = 10.0
        return True

    def update_pending_returns(self) -> None:
        if self.pending_returns:
            work, remaining = self.pending_returns[:8], self.pending_returns[8:]
            for record in work:
                if self._try_return(record):
                    self._reserved_origins.discard(tuple(record["origin"]))
                else:
                    remaining.append(record)
            self.pending_returns = remaining

    def export_state(self, states: Iterable) -> dict:
        carriers = []
        for state in states:
            block, origin = self.carried_block(state), getattr(state, "enderman_block_origin", None)
            if not block or origin is None:
                continue
            pending = getattr(state, "pending_dimension", None)
            position = (getattr(state, "portal_exit_position", None) if pending else None)
            if position is None:
                position = (getattr(state, "stored_position", None) if not state.entity.enabled else None)
            if position is None:
                position = (state.entity.x, state.entity.y, state.entity.z)
            carriers.append({"slot": state.spawn_slot, "block": block, "origin": list(origin),
                             "dimension": pending or state.resident_dimension, "position": list(position)})
        return normalize_enderman_block_state({"carriers": carriers, "returns": self.pending_returns})

    def import_state(self, value: object, states: Iterable) -> None:
        data = normalize_enderman_block_state(value)
        states = tuple(states)
        # A save load replaces the previous save's ownership. Clearing these
        # visual/state fields is intentionally independent of world mutation.
        for state in states:
            if self.carried_block(state):
                self.take_for_drop(state)
        by_slot = {state.spawn_slot: state for state in states if state.blueprint.key == "enderman"}
        self.pending_returns = list(data["returns"])
        self._reserved_origins = {tuple(r["origin"]) for r in (*data["carriers"], *data["returns"])}
        for record in data["carriers"]:
            state = by_slot.get(record["slot"])
            if state is None or self.carried_block(state):
                self.pending_returns.append({"block": record["block"], "origin": record["origin"]})
                continue
            state.enderman_carried_block = record["block"]
            state.enderman_block_origin = tuple(record["origin"])
            state.enderman_block_cooldown = 12.0
            state.resident_dimension = record["dimension"]
            state.stored_position = tuple(record["position"])
            state.pending_dimension = None
            state.portal_exit_position = None
            state.preserve_on_respawn = True
            state.entity.enabled = False
            state.health = max(1, state.health)
            state.death_started = False
            state.respawn_delay = 0.0
