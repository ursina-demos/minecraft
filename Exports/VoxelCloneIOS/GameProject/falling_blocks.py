"""Bounded sand/gravel gravity with continuous bodies and ordinary saved voxels.

The host calls ``flush_active_to_world`` before saving or discarding chunks.
Each moving body then becomes one nearby persisted voxel and resumes falling on
its next update/reload. Liquids are untouched during flight and displaced only
at deposition, preserving the host's source/flow bookkeeping.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import math

from block_types import AIR, FIRE, GRAVEL, LAVA, SAND, WATER
from chunk import ChunkCoord, world_to_chunk
from settings import CHUNK_HEIGHT, CHUNK_SIZE_X, CHUNK_SIZE_Z, PROFILE

Cell = tuple[int, int, int]
FALLING_BLOCK_IDS = frozenset((SAND, GRAVEL))
FALL_THROUGH_IDS = frozenset((AIR, FIRE, WATER, LAVA))
FALLING_GRAVITY = 24.0
FALLING_TERMINAL_SPEED = 24.0
MAX_ACTIVE_FALLING_BLOCKS = 96 if PROFILE == "desktop" else 40
STARTS_PER_FRAME = 12 if PROFILE == "desktop" else 6
DISCOVERY_CELLS_PER_FRAME = 192 if PROFILE == "desktop" else 96
MAX_CANDIDATES = 4096
_STRIDE_X = CHUNK_HEIGHT * CHUNK_SIZE_Z


@dataclass(slots=True)
class FallingBlock:
    entity_id: int
    block_id: int
    x: int
    z: int
    y: float
    origin: Cell
    dimension: str
    velocity: float = 0.0

    @property
    def position(self) -> tuple[float, float, float]:
        """Cube center; y itself is its collision bottom."""
        return self.x + 0.5, self.y + 0.5, self.z + 0.5


@dataclass(slots=True)
class _Discovery:
    coord: ChunkCoord
    chunk: object
    revision: int
    blocks: bytes
    phase: int = SAND
    offset: int = 0
    saturated: bool = False


class FallingBlockSimulation:
    """Release at most one body per column; every queued column gets a turn.

    Keeping a column's upper blocks as voxels until its lower body settles also
    prevents body overlaps without an unbounded entity collision broad phase.
    Queue overflow does not lose candidates: round-robin chunk snapshots keep
    discovering every unsupported generated or edited sand/gravel voxel.
    """

    def __init__(self, world, *, max_active=MAX_ACTIVE_FALLING_BLOCKS,
                 starts_per_frame=STARTS_PER_FRAME,
                 discovery_cells=DISCOVERY_CELLS_PER_FRAME,
                 max_candidates=MAX_CANDIDATES, recovery_callback=None):
        self.world = world
        self.recovery_callback = recovery_callback
        self.max_active = max(1, int(max_active))
        self.starts_per_frame = max(1, int(starts_per_frame))
        self.discovery_cells = max(1, int(discovery_cells))
        self.max_candidates = max(1, int(max_candidates))
        self._active: dict[int, FallingBlock] = {}
        self._next_id = 1
        self._dimension_key = self._world_key()
        self.reset()

    def _world_key(self):
        return (getattr(self.world, "dimension", "overworld"),
                getattr(self.world, "dimension_revision", 0))

    def reset(self):
        """Clear work after the host has flushed active bodies before unload."""
        if self._active:
            raise RuntimeError("Flush falling blocks before resetting streamed world data")
        self._dimension_key = self._world_key()
        self._columns: set[tuple[int, int]] = set()
        self._pending: deque[Cell] = deque()
        self._pending_set: set[Cell] = set()
        self._dirty: deque[ChunkCoord] = deque()
        self._dirty_set: set[ChunkCoord] = set()
        self._scan_ring: deque[ChunkCoord] = deque()
        self._loaded_coords: set[ChunkCoord] = set()
        self._cache: dict[ChunkCoord, tuple[object, int]] = {}
        self._job: _Discovery | None = None
        self._discovery_turn = 0
        self.last_step_counts = {"discovery": 0, "candidates": 0, "started": 0,
                                 "bodies": 0, "settled": 0, "edits": 0}

    def _sync_dimension(self):
        if self._world_key() != self._dimension_key:
            self.reset()

    def _loaded(self, cell):
        return 0 <= cell[1] < CHUNK_HEIGHT and world_to_chunk(
            cell[0], cell[2]) in getattr(self.world, "chunks", {})

    def _block(self, cell):
        if not self._loaded(cell):
            return None
        return int(self.world.get_block(*cell))

    def _queue(self, cell):
        if not 0 <= cell[1] < CHUNK_HEIGHT:
            return True
        if cell in self._pending_set:
            return True
        if len(self._pending) >= self.max_candidates:
            return False
        self._pending.append(cell)
        self._pending_set.add(cell)
        return True

    def on_block_changed(self, cell: Cell, previous: int, current: int):
        self._sync_dimension()
        coord = world_to_chunk(cell[0], cell[2])
        if coord not in self._dirty_set:
            self._dirty_set.add(coord)
            self._dirty.append(coord)
        if current in FALLING_BLOCK_IDS:
            self._queue(cell)
        if previous != current:
            self._queue((cell[0], cell[1] + 1, cell[2]))

    def _apply(self, edits):
        if not edits:
            return 0
        previous = {cell: self._block(cell) for cell in edits}
        count = int(self.world.set_blocks(
            ((*cell, material, 0) for cell, material in edits.items()), priority=False))
        self.last_step_counts["edits"] += count
        # Lightweight simulation hosts can omit mutation callbacks.
        for cell, material in edits.items():
            if previous[cell] != material and self._block(cell) == material:
                self.on_block_changed(cell, previous[cell], material)
        return count

    def _discover(self):
        chunks = getattr(self.world, "chunks", {})
        loaded = set(chunks)
        if loaded != self._loaded_coords:
            for coord in sorted(loaded - self._loaded_coords):
                self._scan_ring.append(coord)
            self._scan_ring = deque(coord for coord in self._scan_ring if coord in loaded)
            self._loaded_coords = loaded
            self._cache = {coord: entry for coord, entry in self._cache.items() if coord in loaded}
            self._dirty = deque(coord for coord in self._dirty if coord in loaded)
            self._dirty_set.intersection_update(loaded)
        job = self._job
        if job is not None and chunks.get(job.coord) is not job.chunk:
            job = self._job = None
        if job is None:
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
                if cached is not None and cached[0] is chunk and cached[1] == chunk.revision:
                    continue
                job = self._job = _Discovery(coord, chunk, chunk.revision, bytes(chunk.blocks))
                break
        if job is None:
            return
        for _ in range(self.discovery_cells):
            index = job.blocks.find(bytes((job.phase,)), job.offset)
            if index < 0:
                if job.phase == SAND:
                    job.phase, job.offset = GRAVEL, 0
                    continue
                # If candidates were capped, leave the chunk uncached so a later
                # fair scan can pick up the remaining unsupported material.
                if not job.saturated:
                    self._cache[job.coord] = (job.chunk, job.revision)
                self._job = None
                return
            self.last_step_counts["discovery"] += 1
            job.offset = index + 1
            lx, rem = divmod(index, _STRIDE_X)
            lz, y = divmod(rem, CHUNK_HEIGHT)
            if y and job.blocks[index - 1] in FALL_THROUGH_IDS:
                queued = self._queue((job.coord[0] * CHUNK_SIZE_X + lx, y,
                                      job.coord[1] * CHUNK_SIZE_Z + lz))
                job.saturated = job.saturated or not queued

    def _try_start(self, cell):
        material = self._block(cell)
        if material not in FALLING_BLOCK_IDS or cell[1] <= 0:
            return False
        if self._block((cell[0], cell[1] - 1, cell[2])) not in FALL_THROUGH_IDS:
            return False
        column = (cell[0], cell[2])
        if column in self._columns:
            self._queue(cell)
            return False
        if not self._apply({cell: AIR}) or self._block(cell) != AIR:
            return False
        body = FallingBlock(self._next_id, material, cell[0], cell[2],
                            float(cell[1]), cell, str(self._dimension_key[0]))
        self._next_id += 1
        self._active[body.entity_id] = body
        self._columns.add(column)
        return True

    def active_blocks(self) -> tuple[FallingBlock, ...]:
        return tuple(self._active.values())

    def _retire(self, body):
        self._active.pop(body.entity_id, None)
        self._columns.discard((body.x, body.z))
        # Release the next voxel in an undermined column promptly.
        self._queue((body.origin[0], body.origin[1] + 1, body.origin[2]))

    def _deposit(self, body, y, *, x=None, z=None):
        cell = (body.x if x is None else int(x), int(y),
                body.z if z is None else int(z))
        if self._block(cell) not in FALL_THROUGH_IDS:
            return False
        self._apply({cell: body.block_id})
        if self._block(cell) != body.block_id:
            return False
        self._retire(body)
        self.last_step_counts["settled"] += 1
        return True

    def _advance_body(self, body, dt, extinguish):
        if not self._loaded((body.x, max(0, min(CHUNK_HEIGHT - 1, math.floor(body.y))), body.z)):
            return
        self.last_step_counts["bodies"] += 1
        old_y = body.y
        speed = min(FALLING_TERMINAL_SPEED, body.velocity + FALLING_GRAVITY * dt)
        target = max(0.0, old_y - (body.velocity + speed) * 0.5 * dt)
        body.velocity = speed
        # Swept bottom collision cannot tunnel through single-voxel floors,
        # including during the longest allowed frame delta.
        for y in range(min(CHUNK_HEIGHT - 1, math.ceil(old_y) - 1), math.floor(target) - 1, -1):
            cell = (body.x, y, body.z)
            block = self._block(cell)
            if block not in FALL_THROUGH_IDS:
                body.y = float(y + 1)
                body.velocity = 0.0
                self._deposit(body, y + 1)
                return
            if block == FIRE:
                extinguish[cell] = AIR
        body.y = target
        # Also clear fire intersecting the moving cube's upper half.
        for y in range(max(0, math.floor(target)), min(CHUNK_HEIGHT, math.ceil(old_y + 1.0))):
            cell = (body.x, y, body.z)
            if self._block(cell) == FIRE:
                extinguish[cell] = AIR
        if target <= 0.0:
            self._deposit(body, 0)

    def update(self, dt):
        self._sync_dimension()
        self.last_step_counts = dict.fromkeys(self.last_step_counts, 0)
        value = float(dt)
        delta = min(max(value, 0.0), 0.1) if math.isfinite(value) else 0.0
        self._discover()
        # Existing bodies advance before releasing new voxels, giving visuals a
        # frame at the original location and bounding release/remesh bursts.
        extinguish: dict[Cell, int] = {}
        for body in tuple(self._active.values()):
            self._advance_body(body, delta, extinguish)
        # A settled block may occupy a cell crossed earlier this frame.
        self._apply({cell: AIR for cell in extinguish if self._block(cell) == FIRE})
        probes = min(len(self._pending), self.starts_per_frame * 4)
        for _ in range(probes):
            if len(self._active) >= self.max_active or self.last_step_counts["started"] >= self.starts_per_frame:
                break
            cell = self._pending.popleft()
            self._pending_set.discard(cell)
            self.last_step_counts["candidates"] += 1
            if self._try_start(cell):
                self.last_step_counts["started"] += 1

    def flush_active_to_world(self, coords=None) -> int:
        """Freeze moving blocks into loaded voxels before saving or unloading.

        ``coords`` optionally limits work to chunks being discarded. Deposition
        chooses a free cell at/above the current body, never a distant floor or
        an unloaded neighbor. Obstructed columns try nearby loaded cells, then
        ``recovery_callback(block_id, count)`` may confirm durable inventory
        recovery. Failed recovery retains the body rather than losing material.
        """
        self._sync_dimension()
        selected = None if coords is None else set(coords)
        count = 0
        for body in tuple(self._active.values()):
            coord = world_to_chunk(body.x, body.z)
            if selected is not None and coord not in selected:
                continue
            if coord not in getattr(self.world, "chunks", {}):
                continue
            bottom = max(0, math.ceil(body.y - 1e-9))
            for y in range(bottom, CHUNK_HEIGHT):
                if self._deposit(body, y):
                    count += 1
                    break
            if body.entity_id not in self._active:
                continue
            # Building inside a falling body must not block save or overwrite
            # the new solid. This exceptional search is a fixed 24 * 9 cells.
            nearby = sorted(
                (abs(dx) + abs(dz) + dy, dy, dx, dz)
                for dx in range(-2, 3) for dz in range(-2, 3)
                if dx or dz
                for dy in range(min(9, CHUNK_HEIGHT - bottom))
            )
            for _, dy, dx, dz in nearby:
                if self._deposit(body, bottom + dy, x=body.x + dx, z=body.z + dz):
                    count += 1
                    break
            if body.entity_id not in self._active:
                continue
            callback = self.recovery_callback
            if callable(callback) and callback(body.block_id, 1):
                self._retire(body)
                count += 1
        return count
