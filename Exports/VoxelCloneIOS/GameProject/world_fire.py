"""Bounded, loaded-chunk fire rules shared by gameplay and headless checks.

Fire is a normal persisted voxel; only its short-lived age and fuel heat live
here.  Unloaded areas pause, and returning to them resumes from the saved FIRE
cells without replaying elapsed wall time.  Chunk snapshots discover generated
lava incrementally, while newly placed lava/wood receives a small priority queue.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from typing import Callable

from block_types import (
    AIR, BLACK_WOOL, BLUE_WOOL, BOOKSHELF, DARK_LEAVES, DARK_LOG,
    DARK_PLANKS, FIRE, GREEN_WOOL, HAY_BALE, LAVA, LEAVES, LOG,
    NETHERRACK, OAK_FENCE_END, OAK_FENCE_POST, OAK_FENCE_STRAIGHT,
    OAK_LOG_HORIZONTAL, OAK_STAIRS, OAK_STAIRS_OUTER_LEFT,
    OAK_STAIRS_OUTER_RIGHT, OAK_STAIRS_TOP, PLANKS, RED_WOOL,
    SOUL_SAND, SOUL_SOIL, SPRUCE_LEAVES, SPRUCE_LOG, SPRUCE_PLANKS, TNT, WATER, WOOL,
    is_solid_block,
)
from chunk import ChunkCoord, world_to_chunk
from settings import CHUNK_HEIGHT, CHUNK_SIZE_X, CHUNK_SIZE_Z, PROFILE, WORLD_SEED

Cell = tuple[int, int, int]
FIRE_TICK_SECONDS = 0.4
MAX_ACTIVE_FIRES = 384 if PROFILE == "desktop" else 160
FIRE_STEPS_PER_TICK = 48 if PROFILE == "desktop" else 24
LAVA_STEPS_PER_TICK = 64 if PROFILE == "desktop" else 32
DISCOVERY_CELLS_PER_FRAME = 256
_STRIDE_X = CHUNK_HEIGHT * CHUNK_SIZE_Z
_NEIGHBORS = ((0, -1, 0), (0, 1, 0), (-1, 0, 0), (1, 0, 0), (0, 0, -1), (0, 0, 1))
_SPREAD_OFFSETS = tuple(
    (dx, dy, dz)
    for dy in (2, 1, 0, -1)
    for dx in (-1, 0, 1)
    for dz in (-1, 0, 1)
    if (dx, dy, dz) != (0, 0, 0)
)


@dataclass(frozen=True, slots=True)
class FireFuel:
    """Seconds of direct exposure before burning away; spread chance percent."""

    burn_seconds: float
    spread_chance: int


# Keep utility containers and paired doors/beds out of this list.  As with
# Minecraft, wooden material alone does not make every utility block fuel.
# Nether stems/planks/wart blocks are deliberately absent and remain fireproof.
FIRE_FUELS: dict[int, FireFuel] = {
    **dict.fromkeys((LOG, SPRUCE_LOG, DARK_LOG, OAK_LOG_HORIZONTAL), FireFuel(10.0, 30)),
    **dict.fromkeys((PLANKS, SPRUCE_PLANKS, DARK_PLANKS, OAK_STAIRS,
                    OAK_STAIRS_TOP, OAK_STAIRS_OUTER_LEFT, OAK_STAIRS_OUTER_RIGHT,
                    OAK_FENCE_POST, OAK_FENCE_END, OAK_FENCE_STRAIGHT), FireFuel(8.0, 40)),
    **dict.fromkeys((LEAVES, SPRUCE_LEAVES, DARK_LEAVES), FireFuel(3.2, 75)),
    **dict.fromkeys((WOOL, RED_WOOL, BLUE_WOOL, GREEN_WOOL, BLACK_WOOL), FireFuel(4.8, 65)),
    HAY_BALE: FireFuel(4.0, 85),
    BOOKSHELF: FireFuel(6.0, 65),
}


def is_flammable(block_id: int) -> bool:
    """Whether a voxel can burn away or prime as TNT when touched by fire."""

    return int(block_id) in FIRE_FUELS or int(block_id) == TNT


@dataclass(slots=True)
class _FireState:
    dry_seconds: float = 0.0
    support_chunks: tuple[ChunkCoord, ...] = ()
    support_signature: tuple[object, ...] | None = None
    support: _FireSupport | None = None
    biome_generator: object = None
    biome_kind: str = "fire"


@dataclass(frozen=True, slots=True)
class FireVisualState:
    """A flame's voxel origin, variant, and actual supporting block faces.

    Each attachment points from the FIRE voxel toward combustible material.
    Side-only fire has no floor cross; its planes sit on those wood faces.
    Downward attachment is represented by ``floor`` instead of a second plane.
    The wood voxel itself remains solid until its accumulated heat consumes it.
    """

    position: Cell
    kind: str = "fire"
    floor: bool = True
    attachments: tuple[Cell, ...] = ()


@dataclass(frozen=True, slots=True)
class _FireSupport:
    visual: FireVisualState
    below: int | None
    fuels: tuple[tuple[Cell, int], ...]
    wet: bool

    @property
    def supported(self) -> bool:
        return not self.wet and (self.visual.floor or bool(self.fuels))


@dataclass(slots=True)
class _ChunkSources:
    chunk: object
    revision: int
    lava: tuple[Cell, ...]
    cursor: int = 0


@dataclass(slots=True)
class _Discovery:
    coord: ChunkCoord
    chunk: object
    revision: int
    blocks: bytes
    phase: int = FIRE
    offset: int = 0
    lava: list[Cell] = field(default_factory=list)


class WorldFireSimulation:
    """Operate only on loaded chunk bytes and the host's normal block API."""

    def __init__(
        self, world, *, seed: int = WORLD_SEED,
        max_fires: int = MAX_ACTIVE_FIRES,
        fire_steps: int = FIRE_STEPS_PER_TICK,
        lava_steps: int = LAVA_STEPS_PER_TICK,
        discovery_cells: int = DISCOVERY_CELLS_PER_FRAME,
    ) -> None:
        self.world = world
        self.seed = int(seed)
        self.max_fires = max(1, int(max_fires))
        # Ambient lakes/forests must leave room for deliberate Flint and Steel
        # use.  Both paths retain one shared hard cap and the same tick budget.
        self.manual_reserve = min(
            32 if PROFILE == "desktop" else 16,
            max(1, self.max_fires // 10),
            self.max_fires - 1,
        )
        self.natural_fire_limit = self.max_fires - self.manual_reserve
        self.fire_steps = max(1, int(fire_steps))
        self.lava_steps = max(1, int(lava_steps))
        self.discovery_cells = max(1, int(discovery_cells))
        self.tnt_callback: Callable[[Cell], bool] | None = None
        self._dimension_key = None
        self.reset()

    def reset(self) -> None:
        """Forget transient work when streaming/dimension data is discarded."""

        self._dimension_key = self._world_key()
        self._lifecycle = getattr(self, "_lifecycle", 0) + 1
        self._elapsed = 0.0
        self._tick = 0
        self._fires: dict[Cell, _FireState] = {}
        self._fire_ring: deque[tuple[Cell, _FireState]] = deque()
        self._visual_snapshot: tuple[FireVisualState, ...] = ()
        self._support_reconciliation_active = False
        self._heat: dict[Cell, tuple[int, float, int]] = {}
        self._cache: dict[ChunkCoord, _ChunkSources] = {}
        self._scan_ring: deque[ChunkCoord] = deque()
        self._loaded_coords: set[ChunkCoord] = set()
        self._dirty: deque[ChunkCoord] = deque()
        self._dirty_set: set[ChunkCoord] = set()
        self._lava_ring: deque[ChunkCoord] = deque()
        self._lava_coords: set[ChunkCoord] = set()
        self._hot_lava: deque[Cell] = deque()
        self._hot_lava_set: set[Cell] = set()
        self._changed_fuels: deque[Cell] = deque()
        self._job: _Discovery | None = None
        self._discovery_turn = 0
        self.last_step_counts = {"fire": 0, "lava": 0, "discovery": 0, "edits": 0}

    def _world_key(self):
        return (getattr(self.world, "dimension", "overworld"),
                getattr(self.world, "dimension_revision", 0))

    def _sync_dimension(self) -> None:
        if self._world_key() != self._dimension_key:
            self.reset()

    def _loaded(self, position: Cell) -> bool:
        return 0 <= position[1] < CHUNK_HEIGHT and world_to_chunk(
            position[0], position[2]
        ) in getattr(self.world, "chunks", {})

    def _block(self, position: Cell) -> int | None:
        # None is an unknown/unloaded cell, never a substitute AIR voxel.
        if not 0 <= position[1] < CHUNK_HEIGHT:
            return AIR
        return int(self.world.get_block(*position)) if self._loaded(position) else None

    @staticmethod
    def _offset(position: Cell, offset: Cell) -> Cell:
        return (position[0] + offset[0], position[1] + offset[1], position[2] + offset[2])

    def _hash(self, position: Cell, salt: int = 0) -> int:
        value = (self.seed ^ (position[0] * 0x9E3779B1)
                 ^ (position[1] * 0x85EBCA77) ^ (position[2] * 0xC2B2AE3D)
                 ^ (int(salt) * 0x27D4EB2D)
                 ^ (0x51ED270B if self._dimension_key[0] == "nether" else 0)) & 0xFFFFFFFF
        value ^= value >> 16
        value = (value * 0x7FEB352D) & 0xFFFFFFFF
        return value ^ (value >> 15)

    def _neighbors(self, position: Cell):
        for offset in _NEIGHBORS:
            cell = self._offset(position, offset)
            yield cell, self._block(cell)

    def _fuel_neighbors(self, position: Cell) -> list[tuple[Cell, int]]:
        return [(cell, block_id) for cell, block_id in self._neighbors(position)
                if block_id in FIRE_FUELS or (block_id == TNT and self.tnt_callback is not None)]

    def _support_at(self, position: Cell, state: _FireState) -> _FireSupport:
        """Reuse neighbor reads until one of the relevant chunks changes."""

        generator = getattr(self.world, "generator", None)
        signature: list[object] = [id(generator), self.tnt_callback is not None]
        for coord in state.support_chunks:
            chunk = self.world.chunks.get(coord)
            signature.extend((id(chunk), None if chunk is None else chunk.revision))
        key = tuple(signature)
        if key == state.support_signature and state.support is not None:
            return state.support

        neighbors = tuple(self._neighbors(position))
        fuels = tuple(
            (cell, block_id) for cell, block_id in neighbors
            if block_id in FIRE_FUELS or (block_id == TNT and self.tnt_callback is not None)
        )
        below = neighbors[0][1]
        floor = below is not None and is_solid_block(below)
        attachments = tuple(
            (cell[0] - position[0], cell[1] - position[1], cell[2] - position[2])
            for cell, _ in fuels if cell[1] >= position[1]
        )
        if generator is not state.biome_generator:
            state.biome_generator = generator
            biome_at = getattr(generator, "biome_name_at", None)
            state.biome_kind = (
                "soul_fire"
                if self._dimension_key[0] == "nether" and callable(biome_at)
                and biome_at(position[0], position[2]) == "Soul Sand Valley"
                else "fire"
            )
        kind = "soul_fire" if below in (SOUL_SAND, SOUL_SOIL) else state.biome_kind
        support = _FireSupport(
            FireVisualState(position, kind, floor, attachments), below, fuels,
            any(block_id == WATER for _, block_id in neighbors),
        )
        state.support_signature, state.support = key, support
        return support

    def _valid_site(self, position: Cell, *, fuel_required: bool = False) -> bool:
        if not self._loaded(position) or self._block(position) != AIR:
            return False
        neighbors = tuple(self._neighbors(position))
        if any(block_id == WATER for _, block_id in neighbors):
            return False
        if any(block_id in FIRE_FUELS or (block_id == TNT and self.tnt_callback is not None)
               for _, block_id in neighbors):
            return True
        below = neighbors[0][1]
        return not fuel_required and below is not None and is_solid_block(below)

    def _track(self, position: Cell) -> None:
        if position not in self._fires:
            # An interior cell needs one revision check; only actual seam
            # neighbors join the cache key.  No per-frame world-wide scan.
            coords = tuple(sorted({world_to_chunk(position[0], position[2]), *(
                world_to_chunk(position[0] + dx, position[2] + dz)
                for dx, _, dz in _NEIGHBORS
            )}))
            state = self._fires[position] = _FireState(support_chunks=coords)
            self._fire_ring.append((position, state))

    def _discard_fire(self, position: Cell) -> None:
        if self._fires.pop(position, None) is not None:
            self._fire_ring = deque(
                (cell, state) for cell, state in self._fire_ring if cell != position
            )

    def ignite(self, position: Cell) -> bool:
        """Place fire in exposed air above ground or against nearby fuel."""

        self._sync_dimension()
        self.active_positions()
        cell = tuple(math.floor(float(component)) for component in position)
        if len(cell) != 3 or len(self._fires) >= self.max_fires:
            return False
        if not self._valid_site(cell):
            return False
        return bool(self._apply({cell: FIRE}))

    def extinguish(self, position: Cell) -> bool:
        self._sync_dimension()
        cell = tuple(math.floor(float(component)) for component in position)
        if len(cell) != 3 or self._block(cell) != FIRE:
            return False
        return bool(self._apply({cell: AIR}))

    def active_positions(self) -> tuple[Cell, ...]:
        self._sync_dimension()
        pruned = False
        for cell in tuple(self._fires):
            if self._block(cell) != FIRE:
                self._fires.pop(cell, None)
                pruned = True
        if pruned:
            self._fire_ring = deque(
                (cell, state) for cell, state in self._fire_ring
                if self._fires.get(cell) is state
            )
        return tuple(self._fires)

    def visual_states(self) -> tuple[FireVisualState, ...]:
        """Return a stable, read-only snapshot for batched floor/side flames."""

        self.active_positions()
        visuals = tuple(
            support.visual for position, state in self._fires.items()
            if (support := self._support_at(position, state)).supported
        )
        if visuals != self._visual_snapshot:
            self._visual_snapshot = visuals
        return self._visual_snapshot

    def reconcile_support(self) -> int:
        """Extinguish unsupported loaded fire immediately, without a fire tick.

        A missing chunk supplies no physical support.  A known floor or known
        attached wood still supports fire at a seam.  Fully unloaded FIRE cells
        remain saved and paused; they are never interpreted as empty blocks.
        """

        self._sync_dimension()
        if self._support_reconciliation_active:
            return 0
        self.active_positions()
        edits = {
            position: AIR for position, state in self._fires.items()
            if not self._support_at(position, state).supported
        }
        if not edits:
            return 0
        self._support_reconciliation_active = True
        try:
            return self._apply(edits, priority=False)
        finally:
            self._support_reconciliation_active = False

    def _queue_dirty(self, coord: ChunkCoord) -> None:
        if coord not in self._dirty_set:
            self._dirty_set.add(coord)
            self._dirty.append(coord)

    def _queue_hot_lava(self, cell: Cell) -> None:
        if cell not in self._hot_lava_set and len(self._hot_lava) < 256:
            self._hot_lava.append(cell)
            self._hot_lava_set.add(cell)

    def on_block_changed(self, position: Cell, previous: int, current: int) -> None:
        """Cheap edit notification; all neighborhood work stays in update()."""

        self._sync_dimension()
        self._queue_dirty(world_to_chunk(position[0], position[2]))
        if current == FIRE:
            self._track(position)
        elif previous == FIRE:
            self._discard_fire(position)
        if previous != current:
            self._heat.pop(position, None)
        if current == LAVA:
            self._queue_hot_lava(position)
        elif current in FIRE_FUELS or current == TNT:
            if len(self._changed_fuels) < 256:
                self._changed_fuels.append(position)

    def _apply(self, edits: dict[Cell, int], *, priority: bool = True) -> int:
        if not edits:
            return 0
        previous = {cell: self._block(cell) for cell in edits}
        key, lifecycle = self._world_key(), self._lifecycle
        changed = self.world.set_blocks(
            ((*cell, block_id, 0) for cell, block_id in edits.items()), priority=priority
        )
        if key != self._world_key() or lifecycle != self._lifecycle:
            self._sync_dimension()
            return int(changed)
        # Also support small test/simulation hosts which do not send callbacks.
        for cell, block_id in edits.items():
            if self._block(cell) == block_id and previous[cell] != block_id:
                self.on_block_changed(cell, previous[cell], block_id)
        return int(changed)

    def _sync_chunks(self) -> None:
        loaded = set(getattr(self.world, "chunks", {}))
        if loaded != self._loaded_coords:
            for coord in sorted(loaded - self._loaded_coords):
                self._scan_ring.append(coord)
            self._loaded_coords = loaded
            self._scan_ring = deque(coord for coord in self._scan_ring if coord in loaded)
            for coord in tuple(self._cache):
                if coord not in loaded:
                    self._cache.pop(coord, None)
            self._lava_ring = deque(coord for coord in self._lava_ring if coord in loaded)
            self._lava_coords.intersection_update(loaded)
        self.active_positions()

    def _discover(self) -> None:
        chunks = self.world.chunks
        job = self._job
        if job is not None and chunks.get(job.coord) is not job.chunk:
            job = self._job = None
        if job is None:
            # Cached chunks cost only an identity/revision comparison.  Bound
            # even these cheap probes so huge render distances stay predictable.
            for _ in range(8):
                self._discovery_turn += 1
                if self._dirty and (self._discovery_turn % 2 == 0 or not self._scan_ring):
                    coord = self._dirty.popleft()
                    self._dirty_set.discard(coord)
                elif self._scan_ring:
                    coord = self._scan_ring.popleft()
                    self._scan_ring.append(coord)
                else:
                    return
                chunk = chunks.get(coord)
                if chunk is None:
                    continue
                cached = self._cache.get(coord)
                if cached is not None and cached.chunk is chunk and cached.revision == chunk.revision:
                    continue
                job = self._job = _Discovery(coord, chunk, int(chunk.revision), bytes(chunk.blocks))
                break
        if job is None:
            return
        processed = 0
        while processed < self.discovery_cells:
            index = job.blocks.find(bytes((job.phase,)), job.offset)
            if index < 0:
                if job.phase == FIRE:
                    job.phase, job.offset = LAVA, 0
                    continue
                previous = self._cache.get(job.coord)
                cursor = previous.cursor if previous is not None and previous.chunk is job.chunk else 0
                self._cache[job.coord] = _ChunkSources(
                    job.chunk, job.revision, tuple(job.lava), cursor
                )
                if job.lava and job.coord not in self._lava_coords:
                    self._lava_coords.add(job.coord)
                    self._lava_ring.append(job.coord)
                self._job = None
                break
            processed += 1
            job.offset = index + 1
            lx, rem = divmod(index, _STRIDE_X)
            lz, y = divmod(rem, CHUNK_HEIGHT)
            cell = (job.coord[0] * CHUNK_SIZE_X + lx, y,
                    job.coord[1] * CHUNK_SIZE_Z + lz)
            if job.phase == FIRE:
                if self._block(cell) == FIRE:
                    self._track(cell)
            elif y + 1 >= CHUNK_HEIGHT or job.blocks[index + 1] != LAVA:
                # One source per topmost lava layer in a column avoids spending
                # the ignition budget inside a large solid lava volume.
                job.lava.append(cell)
        self.last_step_counts["discovery"] = processed

    def _warm_placed_fuels(self) -> None:
        for _ in range(min(8, len(self._changed_fuels))):
            x, y, z = self._changed_fuels.popleft()
            for dx in (-1, 0, 1):
                for dy in (-2, -1, 0):
                    for dz in (-1, 0, 1):
                        cell = (x + dx, y + dy, z + dz)
                        if self._block(cell) == LAVA:
                            self._queue_hot_lava(cell)

    def update(self, dt: float) -> None:
        self._sync_dimension()
        self.last_step_counts = {"fire": 0, "lava": 0, "discovery": 0, "edits": 0}
        self._sync_chunks()
        self._discover()
        self.last_step_counts["edits"] += self.reconcile_support()
        self._warm_placed_fuels()
        value = float(dt)
        self._elapsed += min(max(value, 0.0), 0.25) if math.isfinite(value) else 0.0
        if self._elapsed + 1e-9 < FIRE_TICK_SECONDS:
            return
        self._elapsed %= FIRE_TICK_SECONDS
        self._tick += 1
        key, lifecycle = self._world_key(), self._lifecycle
        edits: dict[Cell, int] = {}
        new_budget = min(24 if PROFILE == "desktop" else 12,
                         max(0, self.natural_fire_limit - len(self._fires)))

        def spread(cell: Cell) -> bool:
            nonlocal new_budget
            if new_budget <= 0 or cell in edits or not self._valid_site(cell, fuel_required=True):
                return False
            edits[cell] = FIRE
            new_budget -= 1
            return True

        # Each cached lava chunk has a cursor and the chunk ring is round-robin;
        # a huge sea cannot repeatedly win over a small loaded lava lake.
        visited_lava: set[Cell] = set()
        for index in range(self.lava_steps):
            cell = None
            if self._hot_lava and (index % 2 == 0 or not self._lava_ring):
                cell = self._hot_lava.popleft()
                self._hot_lava_set.discard(cell)
            elif self._lava_ring:
                coord = self._lava_ring.popleft()
                cached = self._cache.get(coord)
                if cached is None or not cached.lava or self.world.chunks.get(coord) is not cached.chunk:
                    self._lava_coords.discard(coord)
                    continue
                self._lava_ring.append(coord)
                cell = cached.lava[cached.cursor % len(cached.lava)]
                cached.cursor += 1
            if cell is None:
                break
            if cell in visited_lava:
                continue
            visited_lava.add(cell)
            self.last_step_counts["lava"] += 1
            if self._block(cell) != LAVA:
                continue
            start = self._hash(cell, self._tick) % len(_SPREAD_OFFSETS)
            for offset in _SPREAD_OFFSETS[start:] + _SPREAD_OFFSETS[:start]:
                if offset[1] < 0:
                    continue
                candidate = self._offset(cell, offset)
                if self._hash(candidate, self._tick + 173) % 100 < 45 and spread(candidate):
                    break

        for _ in range(min(self.fire_steps, len(self._fire_ring))):
            if not self._fire_ring:
                break
            position, queued_state = self._fire_ring.popleft()
            state = self._fires.get(position)
            if state is not queued_state:
                continue
            if self._block(position) != FIRE:
                self._fires.pop(position, None)
                continue
            self.last_step_counts["fire"] += 1
            self._fire_ring.append((position, state))
            support = self._support_at(position, state)
            if not support.supported:
                edits[position] = AIR
                continue
            fuels, below = support.fuels, support.below
            if not fuels and below not in (NETHERRACK, SOUL_SAND, SOUL_SOIL):
                state.dry_seconds += FIRE_TICK_SECONDS
                dry_limit = 4.0 + self._hash(position, 91) % 9 * 0.4
                if state.dry_seconds >= dry_limit:
                    edits[position] = AIR
                    continue
            else:
                state.dry_seconds = 0.0
            for cell, block_id in fuels:
                if block_id == TNT:
                    if self.tnt_callback is not None:
                        self.tnt_callback(cell)
                        if key != self._world_key() or lifecycle != self._lifecycle:
                            self._sync_dimension()
                            return
                    continue
                old_id, heat, last_tick = self._heat.get(cell, (block_id, 0.0, -1))
                if old_id != block_id:
                    heat, last_tick = 0.0, -1
                if last_tick != self._tick:
                    heat += FIRE_TICK_SECONDS
                    self._heat[cell] = (block_id, heat, self._tick)
                limit = FIRE_FUELS[block_id].burn_seconds + self._hash(cell, 41) % 5 * 0.4
                if heat + 1e-9 >= limit:
                    edits[cell] = AIR
            start = self._hash(position, self._tick) % len(_SPREAD_OFFSETS)
            for index in range(12):
                if new_budget <= 0:
                    break
                candidate = self._offset(position, _SPREAD_OFFSETS[(start + index) % len(_SPREAD_OFFSETS)])
                if candidate in edits or self._block(candidate) != AIR:
                    continue
                nearby = self._fuel_neighbors(candidate)
                chance = max((FIRE_FUELS[block_id].spread_chance for _, block_id in nearby
                              if block_id in FIRE_FUELS), default=35)
                if self._hash(candidate, self._tick) % 100 < chance:
                    spread(candidate)

        for cell, (block_id, _, last_tick) in tuple(self._heat.items()):
            if self._block(cell) != block_id or self._tick - last_tick > 64:
                self._heat.pop(cell, None)
        self.last_step_counts["edits"] += self._apply(edits, priority=False)
        if key != self._world_key() or lifecycle != self._lifecycle:
            self._sync_dimension()
            return
        # A log consumed by this very batch may have been a side flame's last
        # support.  Do not leave that flame floating until a later simulation
        # tick or wait for it to come around the bounded processing ring.
        self.last_step_counts["edits"] += self.reconcile_support()
