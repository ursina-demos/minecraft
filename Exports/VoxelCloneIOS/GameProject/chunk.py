"""Compact chunk storage and floor-correct coordinate conversion."""

from __future__ import annotations

import math
from array import array
from dataclasses import dataclass, field
from typing import Final

from block_types import AIR, FIRE
from settings import CHUNK_HEIGHT, CHUNK_SIZE_X, CHUNK_SIZE_Z, CHUNK_VOLUME

ChunkCoord = tuple[int, int]

_STRIDE_Z: Final[int] = CHUNK_HEIGHT
_STRIDE_X: Final[int] = CHUNK_HEIGHT * CHUNK_SIZE_Z


def local_index(local_x: int, y: int, local_z: int) -> int:
    """Return the compact byte-array index with Y as the contiguous axis."""

    return int(y) + _STRIDE_Z * int(local_z) + _STRIDE_X * int(local_x)


def world_to_chunk(world_x: float | int, world_z: float | int) -> ChunkCoord:
    """Convert world coordinates with floor semantics, including negatives."""

    voxel_x = math.floor(world_x)
    voxel_z = math.floor(world_z)
    return voxel_x // CHUNK_SIZE_X, voxel_z // CHUNK_SIZE_Z


def world_to_local(
    world_x: float | int,
    y: float | int,
    world_z: float | int,
) -> tuple[int, int, int]:
    voxel_x = math.floor(world_x)
    voxel_y = math.floor(y)
    voxel_z = math.floor(world_z)
    return voxel_x % CHUNK_SIZE_X, voxel_y, voxel_z % CHUNK_SIZE_Z


@dataclass(slots=True)
class Chunk:
    chunk_x: int
    chunk_z: int
    blocks: bytearray = field(default_factory=lambda: bytearray(CHUNK_VOLUME))
    rotations: bytearray = field(default_factory=lambda: bytearray(CHUNK_VOLUME))
    revision: int = 0
    # AIR/FIRE swaps change persistence, lighting, and targetable world state,
    # while their terrain geometry is identical.  Keep the data revision's
    # established contract and derive a separate signature for mesh jobs.
    renderless_fire_revision_count: int = field(default=0, init=False, repr=False)
    dirty: bool = True
    render_requested: bool = False
    mesh_built: bool = False
    triangle_count: int = 0
    # Highest occupied Y + 1 for each X/Z column and occupied-cell counts per
    # Y layer.  Together they let the mesher skip empty planes and prevent one
    # isolated high block from forcing full-height scans across the whole chunk.
    column_tops: bytearray = field(init=False, repr=False)
    layer_counts: array = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if len(self.blocks) != CHUNK_VOLUME:
            raise ValueError(
                f"Chunk block array has {len(self.blocks)} bytes; expected {CHUNK_VOLUME}"
            )
        if len(self.rotations) != CHUNK_VOLUME:
            raise ValueError(
                "Chunk rotation array has "
                f"{len(self.rotations)} bytes; expected {CHUNK_VOLUME}"
            )
        self.column_tops = bytearray(CHUNK_SIZE_X * CHUNK_SIZE_Z)
        self.layer_counts = array("H", [0]) * CHUNK_HEIGHT
        for local_x in range(CHUNK_SIZE_X):
            x_offset = local_x * _STRIDE_X
            column_offset = local_x * CHUNK_SIZE_Z
            for local_z in range(CHUNK_SIZE_Z):
                start = x_offset + local_z * CHUNK_HEIGHT
                top = 0
                for y in range(CHUNK_HEIGHT):
                    if self.blocks[start + y] == AIR:
                        continue
                    self.layer_counts[y] += 1
                    top = y + 1
                self.column_tops[column_offset + local_z] = top

    @property
    def coord(self) -> ChunkCoord:
        return self.chunk_x, self.chunk_z

    @property
    def mesh_revision(self) -> int:
        return self.revision - self.renderless_fire_revision_count

    @property
    def world_origin(self) -> tuple[int, int, int]:
        return self.chunk_x * CHUNK_SIZE_X, 0, self.chunk_z * CHUNK_SIZE_Z

    def get_local(self, local_x: int, y: int, local_z: int) -> int:
        if not (
            0 <= local_x < CHUNK_SIZE_X
            and 0 <= y < CHUNK_HEIGHT
            and 0 <= local_z < CHUNK_SIZE_Z
        ):
            return AIR
        return self.blocks[local_index(local_x, y, local_z)]

    def get_rotation_local(self, local_x: int, y: int, local_z: int) -> int:
        if not (
            0 <= local_x < CHUNK_SIZE_X
            and 0 <= y < CHUNK_HEIGHT
            and 0 <= local_z < CHUNK_SIZE_Z
        ):
            return 0
        return self.rotations[local_index(local_x, y, local_z)] & 3

    def set_local(
        self,
        local_x: int,
        y: int,
        local_z: int,
        block_id: int,
        rotation: int = 0,
    ) -> bool:
        if not (
            0 <= local_x < CHUNK_SIZE_X
            and 0 <= y < CHUNK_HEIGHT
            and 0 <= local_z < CHUNK_SIZE_Z
        ):
            raise IndexError("Local block coordinate is outside the chunk")

        index = local_index(local_x, y, local_z)
        block_value = int(block_id) & 0xFF
        rotation_value = int(rotation) & 3
        if (
            self.blocks[index] == block_value
            and self.rotations[index] == rotation_value
        ):
            return False

        old_block = self.blocks[index]
        self.blocks[index] = block_value
        self.rotations[index] = rotation_value
        if old_block == AIR and block_value != AIR:
            self.layer_counts[y] += 1
            column = local_x * CHUNK_SIZE_Z + local_z
            if y + 1 > self.column_tops[column]:
                self.column_tops[column] = y + 1
        elif old_block != AIR and block_value == AIR:
            self.layer_counts[y] -= 1
            column = local_x * CHUNK_SIZE_Z + local_z
            if self.column_tops[column] == y + 1:
                start = local_x * _STRIDE_X + local_z * CHUNK_HEIGHT
                new_top = 0
                for scan_y in range(y - 1, -1, -1):
                    if self.blocks[start + scan_y] != AIR:
                        new_top = scan_y + 1
                        break
                self.column_tops[column] = new_top
        self.revision += 1
        if old_block in (AIR, FIRE) and block_value in (AIR, FIRE):
            self.renderless_fire_revision_count += 1
        else:
            self.dirty = True
        return True

    def block_count(self) -> int:
        return sum(self.layer_counts)
