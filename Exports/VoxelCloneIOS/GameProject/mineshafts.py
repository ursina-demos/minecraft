"""Immutable abandoned-mine layouts shared by generation and loot identity.

Coordinates in a layout are local to its entrance chamber.  Planning never
reads loaded chunks, so adjoining chunks see exactly the same tunnel network.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from block_types import CHEST, COBWEB, OAK_FENCE_POST, PLANKS, RAIL, VILLAGE_TORCH

MINESHAFT_GRID_SIZE = 128
MINESHAFT_MAX_RADIUS = 28
MINESHAFT_CHANCE = 0.58
MINESHAFT_SURFACE_COVER = 5


@dataclass(frozen=True, slots=True)
class MineshaftChestInfo:
    position: tuple[int, int, int]
    kind: str
    seed: int


@dataclass(frozen=True, slots=True)
class MineshaftPlan:
    center_x: int
    center_z: int
    floor_y: int
    yaw: int
    seed: int

    def rotate(self, x: int, z: int) -> tuple[int, int]:
        for _ in range(self.yaw & 3):
            x, z = -z, x
        return x, z

    def position(self, x: int, y: int, z: int) -> tuple[int, int, int]:
        x, z = self.rotate(x, z)
        return self.center_x + x, self.floor_y + y, self.center_z + z


@dataclass(frozen=True, slots=True)
class MineshaftLayout:
    # (local x, local z, clear height above the floor)
    columns: tuple[tuple[int, int, int], ...]
    # (local x, height above floor, local z, block ID, local yaw)
    decorations: tuple[tuple[int, int, int, int, int], ...]
    chests: tuple[tuple[int, int, int], ...]


@lru_cache(maxsize=128)
def mineshaft_layout(seed: int) -> MineshaftLayout:
    """A central chamber, two main galleries and four staggered side tunnels.

Each branch joins the main gallery with three clear blocks of width.  Support
frames are kept away from junctions, and the center walking lane stays open.
Rails intentionally have occasional missing pieces in this abandoned mine.
"""

    columns = {(x, z): 4 for x in range(-3, 4) for z in range(-3, 4)}
    # start x/z, direction x/z, length; no dependence on Python's hash/RNG.
    west = 22 + (seed >> 4) % 5
    east = 22 + (seed >> 8) % 5
    paths = [(0, 0, -1, 0, west), (0, 0, 1, 0, east)]
    branches = []
    for index, x in enumerate((-16, -8, 8, 16)):
        direction = 1 if ((seed >> (12 + index)) & 1) else -1
        length = 12 + (seed >> (20 + 4 * index)) % 9
        branch = (x, 0, 0, direction, length)
        paths.append(branch)
        branches.append(branch)
    for x, z, dx, dz, length in paths:
        for step in range(length + 1):
            for side in (-1, 0, 1):
                key = x + dx * step - dz * side, z + dz * step + dx * side
                columns[key] = max(columns.get(key, 0), 3)

    decorations: dict[tuple[int, int, int], tuple[int, int]] = {}
    for index, (x, z, dx, dz, length) in enumerate(paths):
        yaw = 1 if dx else 0  # Native rail texture runs north/south at yaw 0.
        for step in range(4, length):
            px, pz = x + dx * step, z + dz * step
            if (step + (seed >> (index * 3))) % 11 != 0:
                decorations[(px, 1, pz)] = RAIL, yaw
        for step in range(5, length, 5):
            px, pz = x + dx * step, z + dz * step
            # A frame must not close a side-gallery mouth or the chamber.
            if abs(px) <= 3 and abs(pz) <= 3:
                continue
            if dx and any(abs(px - branch[0]) <= 2 for branch in branches):
                continue
            for side in (-1, 1):
                sx, sz = px - dz * side, pz + dx * side
                for height in (1, 2):
                    decorations[(sx, height, sz)] = OAK_FENCE_POST, 0
            for side in (-1, 0, 1):
                decorations[(px - dz * side, 3, pz + dx * side)] = PLANKS, 0
            # Web beside the frame, hanging above a side of the walkway.
            side = 1 if (seed + step + index) & 1 else -1
            decorations[(px + dx - dz * side, 2, pz + dz + dx * side)] = COBWEB, 0
        # Sparse standing torches on the gallery side leave its center clear.
        if index < 2:
            decorations[(dx * 4, 1, 1)] = VILLAGE_TORCH, 0

    # A chest in the chamber and another in a branch dead end.  Both are clear
    # of supports and have room above to open.  Keep one low web at another end.
    _, _, _, direction, length = branches[1]
    chests = ((-2, 1, 2), (branches[1][0] + 1, 1, direction * (length - 1)))
    for x, y, z in chests:
        decorations[(x, y, z)] = CHEST, 2
        decorations.pop((x, y + 1, z), None)
    x, _, _, direction, length = branches[3]
    decorations[(x, 1, direction * (length - 1))] = COBWEB, 0
    return MineshaftLayout(
        tuple((x, z, height) for (x, z), height in sorted(columns.items())),
        tuple((*position, block, yaw) for position, (block, yaw) in sorted(decorations.items())),
        chests,
    )
