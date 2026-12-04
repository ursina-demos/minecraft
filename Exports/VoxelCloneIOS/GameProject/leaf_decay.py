"""Delayed natural leaf decay with bounded loaded-world work.

Only generated leaves decay. A persisted edit containing leaves represents a
player placement and remains decorative across reloads. Unloaded chunks never
count as empty space: a possible support path into one pauses that canopy until
streaming can answer the query. No elapsed wall time is replayed after travel.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from typing import Callable

from block_types import (
    AIR, DARK_LEAVES, DARK_LOG, LEAVES, LOG, OAK_LOG_HORIZONTAL,
    SPRUCE_LEAVES, SPRUCE_LOG,
)
from chunk import ChunkCoord, world_to_chunk
from settings import CHUNK_HEIGHT, CHUNK_SIZE_X, CHUNK_SIZE_Z, PROFILE, WORLD_SEED

Cell = tuple[int, int, int]
LEAF_BLOCKS = frozenset((LEAVES, SPRUCE_LEAVES, DARK_LEAVES))
LEAF_SUPPORT_BLOCKS = frozenset((LOG, SPRUCE_LOG, DARK_LOG, OAK_LOG_HORIZONTAL))
LEAF_SUPPORT_DISTANCE = 6
LEAF_DECAY_SECONDS = 8.0
LEAF_TICK_SECONDS = 0.25
LEAF_STEPS_PER_TICK = 64 if PROFILE == "desktop" else 32
DISCOVERY_CELLS_PER_FRAME = 4096 if PROFILE == "desktop" else 2048
MAX_PENDING_LEAVES = 2048 if PROFILE == "desktop" else 1024
_STRIDE_X = CHUNK_HEIGHT * CHUNK_SIZE_Z
_NEIGHBORS = ((0, -1, 0), (0, 1, 0), (-1, 0, 0), (1, 0, 0), (0, 0, -1), (0, 0, 1))


@dataclass(slots=True)
class _LeafState:
    deadline: float | None = None


@dataclass(slots=True)
class _Discovery:
    coord: ChunkCoord
    chunk: object
    revision: int
    blocks: bytes
    offset: int = 0


class LeafDecaySimulation:
    """Use normal world edits for persistence, water wakeups, and remeshing.

    Hosts expose ``chunks``, ``get_block``, ``set_blocks`` and ``modifications``.
    Call ``on_block_changed`` after edits, ``update(dt)`` during gameplay, and
    ``reset`` when replacing world data. Chunk loading is discovered internally.
    Optional ``on_decay(cell, old_leaf_id)`` runs after a confirmed AIR edit.
    """

    def __init__(
        self, world, *, seed: int = WORLD_SEED,
        decay_seconds: float = LEAF_DECAY_SECONDS,
        tick_seconds: float = LEAF_TICK_SECONDS,
        leaf_steps: int = LEAF_STEPS_PER_TICK,
        discovery_cells: int = DISCOVERY_CELLS_PER_FRAME,
        max_pending: int = MAX_PENDING_LEAVES,
    ) -> None:
        self.world = world
        self.seed = int(seed)
        self.decay_seconds = max(0.01, float(decay_seconds))
        self.tick_seconds = max(0.01, float(tick_seconds))
        self.leaf_steps = max(1, int(leaf_steps))
        self.discovery_cells = max(1, int(discovery_cells))
        self.max_pending = max(1, int(max_pending))
        self.on_decay: Callable[[Cell, int], None] | None = None
        self.reset()

    def _world_key(self):
        return (getattr(self.world, "dimension", "overworld"),
                getattr(self.world, "dimension_revision", 0))

    def reset(self) -> None:
        self._dimension_key = self._world_key()
        self._lifecycle = getattr(self, "_lifecycle", 0) + 1
        self._clock = 0.0
        self._elapsed = 0.0
        self._pending: dict[Cell, _LeafState] = {}
        self._leaf_ring: deque[tuple[Cell, _LeafState]] = deque()
        self._loaded_coords: set[ChunkCoord] = set()
        self._scan_ring: deque[ChunkCoord] = deque()
        self._cached: dict[ChunkCoord, tuple[object, int]] = {}
        self._dirty: deque[ChunkCoord] = deque()
        self._dirty_set: set[ChunkCoord] = set()
        self._waiting_for_chunks: set[ChunkCoord] = set()
        self._job: _Discovery | None = None
        self._discovery_turn = 0
        self._applying_decay = False
        self.last_step_counts = {"leaves": 0, "queries": 0, "discovery": 0, "edits": 0}

    def _sync_dimension(self) -> None:
        if self._world_key() != self._dimension_key:
            self.reset()

    @property
    def pending_count(self) -> int:
        return len(self._pending)

    def _block(self, cell: Cell) -> int | None:
        self.last_step_counts["queries"] += 1
        if not 0 <= cell[1] < CHUNK_HEIGHT:
            return AIR
        if world_to_chunk(cell[0], cell[2]) not in self.world.chunks:
            return None
        return int(self.world.get_block(*cell))

    def is_persistent_leaf(self, cell: Cell) -> bool:
        """Normal placement edits already persist this distinction in saves."""

        value = getattr(self.world, "modifications", {}).get(cell)
        return value is not None and int(value[0]) in LEAF_BLOCKS

    def _enqueue(self, cell: Cell) -> bool:
        if cell in self._pending or self.is_persistent_leaf(cell):
            return True
        # Removed/replaced candidates can leave obsolete ring entries until
        # the next bounded tick; count those too so repeated edits cannot
        # inflate memory while simulation is paused.
        if len(self._leaf_ring) >= self.max_pending:
            return False
        state = _LeafState()
        self._pending[cell] = state
        self._leaf_ring.append((cell, state))
        return True

    def _mark_dirty(self, coord: ChunkCoord) -> None:
        if coord in self.world.chunks and coord not in self._dirty_set:
            self._dirty_set.add(coord)
            self._dirty.append(coord)

    def on_block_changed(self, position: Cell, old: int | None, new: int) -> None:
        """Mining, explosions and fire all invalidate the same support paths."""

        self._sync_dimension()
        cell = tuple(map(int, position))
        if old == new:
            return
        self._pending.pop(cell, None)
        if self._applying_decay or not (
            old in LEAF_BLOCKS or old in LEAF_SUPPORT_BLOCKS
            or new in LEAF_BLOCKS or new in LEAF_SUPPORT_BLOCKS
        ):
            return
        # The radius is smaller than a chunk: at most four horizontal chunks
        # need a fresh scan, even when an edit removes an entire canopy's log.
        for cx in range((cell[0] - LEAF_SUPPORT_DISTANCE) // CHUNK_SIZE_X,
                        (cell[0] + LEAF_SUPPORT_DISTANCE) // CHUNK_SIZE_X + 1):
            for cz in range((cell[2] - LEAF_SUPPORT_DISTANCE) // CHUNK_SIZE_Z,
                            (cell[2] + LEAF_SUPPORT_DISTANCE) // CHUNK_SIZE_Z + 1):
                self._mark_dirty((cx, cz))
        for dx, dy, dz in _NEIGHBORS:
            neighbor = (cell[0] + dx, cell[1] + dy, cell[2] + dz)
            if self._block(neighbor) in LEAF_BLOCKS:
                self._enqueue(neighbor)

    def _sync_chunks(self) -> None:
        loaded = set(self.world.chunks)
        if loaded == self._loaded_coords:
            return
        focus = getattr(self.world, "_focus_coord", None) or (0, 0)
        for coord in sorted(loaded - self._loaded_coords,
                            key=lambda c: (abs(c[0] - focus[0]) + abs(c[1] - focus[1]), c)):
            self._scan_ring.append(coord)
        # Unknown support is retried only after streaming changes. This keeps
        # one unloaded forest edge from occupying the bounded queue forever.
        for coord in self._waiting_for_chunks:
            self._mark_dirty(coord)
        self._waiting_for_chunks.clear()
        self._loaded_coords = loaded
        self._scan_ring = deque(c for c in self._scan_ring if c in loaded)
        self._dirty = deque(c for c in self._dirty if c in loaded)
        self._dirty_set.intersection_update(loaded)
        self._cached = {c: value for c, value in self._cached.items() if c in loaded}

    def _discover(self) -> None:
        chunks = self.world.chunks
        job = self._job
        if job is not None and chunks.get(job.coord) is not job.chunk:
            job = self._job = None
        if job is None:
            for _ in range(8):
                self._discovery_turn += 1
                dirty = bool(self._dirty and (self._discovery_turn % 2 == 0 or not self._scan_ring))
                if dirty:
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
                cached = self._cached.get(coord)
                if not dirty and cached is not None and cached[0] is chunk and cached[1] == chunk.revision:
                    continue
                job = self._job = _Discovery(coord, chunk, int(chunk.revision), bytes(chunk.blocks))
                break
        if job is None:
            return
        limit = min(len(job.blocks), job.offset + self.discovery_cells)
        while job.offset < limit:
            index = job.offset
            if job.blocks[index] in LEAF_BLOCKS:
                local_x, remainder = divmod(index, _STRIDE_X)
                local_z, y = divmod(remainder, CHUNK_HEIGHT)
                cell = (job.coord[0] * CHUNK_SIZE_X + local_x, y,
                        job.coord[1] * CHUNK_SIZE_Z + local_z)
                if not self._enqueue(cell):
                    return
            job.offset += 1
            self.last_step_counts["discovery"] += 1
        if job.offset == len(job.blocks):
            self._cached[job.coord] = (job.chunk, job.revision)
            self._job = None

    def _supported(self, position: Cell) -> bool | None:
        """Find a log through at most six face-connected leaves.

        A radius-six Manhattan neighborhood has only 377 cells, so both the
        traversal and its visited set have a fixed bound independent of trees.
        """

        queue = deque(((position, 0),))
        visited = {position}
        unknown = False
        while queue:
            cell, distance = queue.popleft()
            for dx, dy, dz in _NEIGHBORS:
                neighbor = (cell[0] + dx, cell[1] + dy, cell[2] + dz)
                if neighbor in visited:
                    continue
                visited.add(neighbor)
                block = self._block(neighbor)
                if block in LEAF_SUPPORT_BLOCKS:
                    return True
                if block is None:
                    unknown = True
                elif block in LEAF_BLOCKS and distance + 1 < LEAF_SUPPORT_DISTANCE:
                    queue.append((neighbor, distance + 1))
        return None if unknown else False

    def _delay(self, cell: Cell) -> float:
        # A small coordinate-stable spread makes a cut crown shed gradually.
        value = (self.seed ^ (cell[0] * 73856093) ^ (cell[1] * 19349663)
                 ^ (cell[2] * 83492791)) & 0xFFFFFFFF
        return self.decay_seconds * (1.0 + (value % 1001) / 2000.0)

    def update(self, dt: float) -> None:
        self._sync_dimension()
        self.last_step_counts = {"leaves": 0, "queries": 0, "discovery": 0, "edits": 0}
        self._sync_chunks()
        self._discover()
        delta = float(dt)
        if not math.isfinite(delta) or delta <= 0.0:
            return
        # A hitch or return from pause must neither replay a forest's work nor
        # consume a full decay timer in one frame.
        delta = min(delta, self.tick_seconds)
        self._clock += delta
        self._elapsed += delta
        if self._elapsed < self.tick_seconds:
            return
        self._elapsed %= self.tick_seconds
        lifecycle = self._lifecycle
        dimension_key = self._dimension_key
        decayed: dict[Cell, int] = {}
        for _ in range(min(self.leaf_steps, len(self._leaf_ring))):
            cell, state = self._leaf_ring.popleft()
            self.last_step_counts["leaves"] += 1
            if self._pending.get(cell) is not state:
                continue
            block = self._block(cell)
            if block not in LEAF_BLOCKS or self.is_persistent_leaf(cell):
                self._pending.pop(cell, None)
                continue
            # It is enough to validate support at the start and end of the
            # delay. The final validation prevents a newly restored log from
            # losing its leaves without traversing the canopy every frame.
            if state.deadline is not None and self._clock < state.deadline:
                self._leaf_ring.append((cell, state))
                continue
            supported = self._supported(cell)
            if supported is not False:
                self._pending.pop(cell, None)
                if supported is None:
                    self._waiting_for_chunks.add(world_to_chunk(cell[0], cell[2]))
                continue
            if state.deadline is None:
                state.deadline = self._clock + self._delay(cell)
                self._leaf_ring.append((cell, state))
            else:
                self._pending.pop(cell, None)
                decayed[cell] = block
        if not decayed:
            return
        self._applying_decay = True
        try:
            self.world.set_blocks(((*cell, AIR, 0) for cell in decayed), priority=False)
        finally:
            self._applying_decay = False
        for cell, block in decayed.items():
            if self._lifecycle != lifecycle or self._world_key() != dimension_key:
                break
            if self._block(cell) == AIR:
                self.last_step_counts["edits"] += 1
                if self.on_decay is not None:
                    self.on_decay(cell, block)
