"""Collapse detached chorus components through normal world edits and drops.

Generated chorus arms can run horizontally for several blocks. Support follows
the complete face-connected plant to End Stone, rather than requiring a block
directly below every branch. Unloaded chunks are unknown, never empty space.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Callable

from block_types import AIR, CHORUS_FLOWER, CHORUS_PLANT, END_STONE
from chunk import ChunkCoord, world_to_chunk
from settings import CHUNK_HEIGHT, CHUNK_SIZE_X, CHUNK_SIZE_Z, PROFILE

Cell = tuple[int, int, int]
CHORUS_BLOCKS = frozenset((CHORUS_PLANT, CHORUS_FLOWER))
_NEIGHBORS = ((0, -1, 0), (0, 1, 0), (-1, 0, 0), (1, 0, 0), (0, 0, -1), (0, 0, 1))
_STRIDE_X = CHUNK_HEIGHT * CHUNK_SIZE_Z


@dataclass
class _Component:
    seed: Cell
    frontier: deque = field(default_factory=deque)
    seen: set = field(default_factory=set)
    blocks: dict = field(default_factory=dict)
    unknown: set = field(default_factory=set)
    rooted: bool = False


class ChorusSupportSimulation:
    """Bound traversal, discovery and edits independently on every frame.

    A queued edit wakes adjacent components; incremental chunk discovery also
    finishes cuts whose upper branches were unloaded or saved before updating.
    The host's edit notifications confirm ownership before a drop is emitted.
    """

    def __init__(self, world, *, search_steps=None, discovery_cells=None, edit_steps=64):
        self.world = world
        self.search_steps = max(1, int(search_steps or (512 if PROFILE == "desktop" else 256)))
        self.discovery_cells = max(1, int(discovery_cells or (4096 if PROFILE == "desktop" else 2048)))
        self.edit_steps = max(1, int(edit_steps))
        self.on_collapse: Callable | None = None
        self.reset()

    def _world_key(self):
        return (str(getattr(self.world, "dimension", "overworld")),
                getattr(self.world, "dimension_revision", 0))

    def reset(self):
        self._dimension_key = self._world_key()
        self._pending = {}
        self._waiting = {}
        self._chunks = {}
        self._discovery = deque()
        self._scan = None
        self._job = None
        self._ready = deque()
        self._expected = {}
        self._receipts = None
        self.last_step_counts = {"search": 0, "discovery": 0, "edits": 0}

    def _sync_dimension(self):
        if self._world_key() != self._dimension_key:
            self.reset()

    def _block(self, cell):
        if not 0 <= cell[1] < CHUNK_HEIGHT:
            return AIR
        if world_to_chunk(cell[0], cell[2]) not in self.world.chunks:
            return None
        return int(self.world.get_block(*cell))

    def _enqueue(self, cell):
        if self._block(cell) in CHORUS_BLOCKS:
            self._pending[cell] = None

    def _invalidate_work(self):
        if self._job is not None:
            self._enqueue(self._job.seed)
            # The seed may itself have been removed while the search ran.
            for cell in self._job.blocks:
                self._enqueue(cell)
        for cell, _block in self._ready:
            self._enqueue(cell)
        self._job = None
        self._ready.clear()

    def on_block_changed(self, position, old, new):
        self._sync_dimension()
        cell = tuple(map(int, position))
        if self._expected.get(cell) == old and new == AIR:
            self._expected.pop(cell)
            self._receipts.append((cell, old))
            return
        if old == new or not ({old, new} & (CHORUS_BLOCKS | {END_STONE})):
            return
        self._invalidate_work()
        self._enqueue(cell)
        for dx, dy, dz in _NEIGHBORS:
            self._enqueue((cell[0] + dx, cell[1] + dy, cell[2] + dz))

    def _sync_chunks(self):
        loaded = self.world.chunks
        changed = {coord for coord in set(self._chunks) | set(loaded)
                   if self._chunks.get(coord) is not loaded.get(coord)}
        if not changed:
            return
        self._invalidate_work()
        for seed, missing in tuple(self._waiting.items()):
            if changed & missing:
                self._enqueue(seed)
                del self._waiting[seed]
        self._discovery = deque(coord for coord in self._discovery if coord in loaded)
        for coord in sorted(changed & set(loaded)):
            self._discovery.append(coord)
        if self._scan is not None and self._scan[0] in changed:
            self._scan = None
        self._chunks = dict(loaded)
        self._pending = {cell: None for cell in self._pending
                         if world_to_chunk(cell[0], cell[2]) in loaded}
        self._waiting = {cell: missing for cell, missing in self._waiting.items()
                         if world_to_chunk(cell[0], cell[2]) in loaded}

    def _discover(self):
        remaining = self.discovery_cells
        while remaining:
            if self._scan is None:
                if not self._discovery:
                    return
                coord = self._discovery.popleft()
                chunk = self.world.chunks.get(coord)
                if chunk is None:
                    continue
                self._scan = [coord, bytes(chunk.blocks), 0]
            coord, blocks, offset = self._scan
            stop = min(len(blocks), offset + remaining)
            for index in range(offset, stop):
                if blocks[index] in CHORUS_BLOCKS:
                    lx, rest = divmod(index, _STRIDE_X)
                    lz, y = divmod(rest, CHUNK_HEIGHT)
                    self._enqueue((coord[0] * CHUNK_SIZE_X + lx, y,
                                   coord[1] * CHUNK_SIZE_Z + lz))
            used = stop - offset
            remaining -= used
            self.last_step_counts["discovery"] += used
            self._scan[2] = stop
            if stop == len(blocks):
                self._scan = None

    def _search(self):
        for _ in range(self.search_steps):
            if self._job is None:
                if not self._pending or self._ready:
                    return
                seed = next(iter(self._pending))
                self._pending.pop(seed)
                if self._block(seed) not in CHORUS_BLOCKS:
                    continue
                self._job = _Component(seed, deque((seed,)), {seed})
            job = self._job
            cell = job.frontier.popleft()
            self.last_step_counts["search"] += 1
            self._pending.pop(cell, None)
            block = self._block(cell)
            if block in CHORUS_BLOCKS:
                job.blocks[cell] = block
                if self._block((cell[0], cell[1] - 1, cell[2])) == END_STONE:
                    job.rooted = True
                for dx, dy, dz in _NEIGHBORS:
                    neighbor = (cell[0] + dx, cell[1] + dy, cell[2] + dz)
                    if neighbor in job.seen:
                        continue
                    job.seen.add(neighbor)
                    value = self._block(neighbor)
                    if value is None:
                        job.unknown.add(world_to_chunk(neighbor[0], neighbor[2]))
                    elif value in CHORUS_BLOCKS:
                        job.frontier.append(neighbor)
            if job.frontier:
                continue
            self._job = None
            for found in job.blocks:
                self._pending.pop(found, None)
                self._waiting.pop(found, None)
            if not job.rooted:
                if job.unknown:
                    self._waiting[job.seed] = job.unknown
                else:
                    # Remove the crown first, keeping a predictable order when
                    # a very large player-built plant spans several frames.
                    self._ready.extend(sorted(job.blocks.items(), key=lambda item: (-item[0][1], item[0])))

    def _collapse(self):
        batch = {}
        for _ in range(min(self.edit_steps, len(self._ready))):
            cell, block = self._ready.popleft()
            if self._block(cell) == block:
                batch[cell] = block
        if not batch:
            return
        dimension = self._dimension_key[0]
        callback = self.on_collapse
        receipts = []
        self._expected = dict(batch)
        self._receipts = receipts
        try:
            self.world.set_blocks(((*cell, AIR, 0) for cell in batch), priority=True)
        finally:
            # Receipts are generated synchronously by committed world edits.
            # Retain their original dimension even if another observer travels.
            self._expected = {}
            self._receipts = None
            self.last_step_counts["edits"] += len(receipts)
            if callback is not None:
                for cell, block in receipts:
                    callback(cell, block, dimension=dimension)
        for cell in sorted(batch.keys() - {cell for cell, _block in receipts}):
            self._enqueue(cell)

    def update(self, dt):
        self._sync_dimension()
        self.last_step_counts = {"search": 0, "discovery": 0, "edits": 0}
        self._sync_chunks()
        self._discover()
        self._search()
        self._collapse()
