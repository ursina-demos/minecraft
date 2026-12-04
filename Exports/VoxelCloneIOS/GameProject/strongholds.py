"""Immutable underground stronghold layouts and stable portal/chest identity.

All coordinates in a layout are relative to its main junction.  The terrain
generator supplies a stone-brick floor, walls and ceiling around ``columns``;
decorations only replace blocks inside that protected volume.  A plan never
depends on loaded chunks, so its portal survives chunk seams and reloads.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from block_types import (
    BOOKSHELF,
    CHEST,
    CRACKED_STONE_BRICKS,
    END_PORTAL_FRAME,
    LAVA,
    MOSSY_STONE_BRICKS,
    SPAWNER,
    STONE_BRICKS,
    VILLAGE_IRON_BARS,
    VILLAGE_TORCH,
)

STRONGHOLD_GRID_SIZE = 512
STRONGHOLD_MAX_RADIUS = 30
STRONGHOLD_SURFACE_COVER = 4
STRONGHOLD_PORTAL_CENTER = (0, 1, 22)
STRONGHOLD_SPAWNER_POSITION = (0, 1, 18)


@dataclass(frozen=True, slots=True)
class StrongholdChestInfo:
    position: tuple[int, int, int]
    kind: str
    seed: int


@dataclass(frozen=True, slots=True)
class StrongholdPlan:
    center_x: int
    center_z: int
    floor_y: int
    yaw: int
    seed: int
    starter: bool = False

    def rotate(self, x: int, z: int) -> tuple[int, int]:
        for _ in range(self.yaw & 3):
            x, z = z, -x
        return x, z

    def position(self, x: int, y: int, z: int) -> tuple[int, int, int]:
        x, z = self.rotate(x, z)
        return self.center_x + x, self.floor_y + y, self.center_z + z

    @property
    def portal_center(self) -> tuple[int, int, int]:
        return self.position(*STRONGHOLD_PORTAL_CENTER)

    @property
    def spawner_position(self) -> tuple[int, int, int]:
        return self.position(*STRONGHOLD_SPAWNER_POSITION)

    @property
    def frame_positions(self) -> tuple[tuple[tuple[int, int, int], int], ...]:
        return tuple(
            (self.position(x, y, z), (yaw + self.yaw) & 3)
            for x, y, z, yaw in stronghold_layout(self.seed).portal_frames
        )


@dataclass(frozen=True, slots=True)
class StrongholdLayout:
    # (local x, local z, clear height above the stone-brick floor)
    columns: tuple[tuple[int, int, int], ...]
    # (local x, height above floor, local z, block ID, local yaw)
    decorations: tuple[tuple[int, int, int, int, int], ...]
    chests: tuple[tuple[int, int, int], ...]
    # 12 inward-facing frames around a 3 x 3 interior. Yaw 0 faces +Z.
    portal_frames: tuple[tuple[int, int, int, int], ...]


@lru_cache(maxsize=128)
def stronghold_layout(seed: int) -> StrongholdLayout:
    """Connected halls, a tall library, prison, store rooms and portal room.

The central walking lanes and all room entrances remain two blocks high.
The inactive portal has an ordinary solid floor.  Its lava is contained in
stone basins outside the frame and cannot spread into the approach corridor.
"""

    columns: dict[tuple[int, int], int] = {}

    def room(x0: int, x1: int, z0: int, z1: int, height: int = 4) -> None:
        for x in range(x0, x1 + 1):
            for z in range(z0, z1 + 1):
                columns[(x, z)] = max(columns.get((x, z), 0), height)

    room(-2, 2, -23, 18)  # Main north/south hall.
    room(-5, 5, -5, 5, 5)  # Four-way junction.
    room(-5, 5, -25, -18, 5)  # Entrance hall.
    room(-16, 16, -1, 1)  # Library and prison connectors.
    room(-26, -12, -8, 8, 7)  # Library: its roof is at floor + 8.
    room(12, 25, -5, 7)  # Prison.
    room(-18, -2, -19, -17)  # Western storeroom connector.
    room(-22, -14, -23, -13, 5)
    room(2, 17, -14, -12)  # Eastern storeroom connector.
    room(13, 22, -18, -8, 5)
    room(-7, 7, 15, 29, 7)  # Portal room with room to walk around the frame.

    decorations: dict[tuple[int, int, int], tuple[int, int]] = {}

    def place(x: int, y: int, z: int, block: int, yaw: int = 0) -> None:
        decorations[(x, y, z)] = block, yaw

    # Age the floor without removing support or introducing trip hazards.
    for x, z in columns:
        value = (x * 73428767 + z * 91227153 + seed * 31) & 0xFFFFFFFF
        if value % 19 == 0:
            place(x, 0, z, MOSSY_STONE_BRICKS)
        elif value % 23 == 0:
            place(x, 0, z, CRACKED_STONE_BRICKS)

    # Library perimeter shelves and two stacks leave three-block-wide aisles.
    for x in range(-25, -12):
        for z in (-7, 7):
            for y in range(1, 5):
                place(x, y, z, BOOKSHELF)
    for z in range(-6, 7):
        for y in range(1, 5):
            place(-25, y, z, BOOKSHELF)
    for x in (-21, -17):
        for z in range(-4, 5):
            if z == 0:  # A crossing through every stack connects the aisles.
                continue
            for y in range(1, 4):
                place(x, y, z, BOOKSHELF)
    for x, z in ((-23, -5), (-23, 5), (-14, -5), (-14, 5)):
        place(x, 1, z, VILLAGE_TORCH)

    # Three small cells. Each barred partition has an open two-block doorway,
    # allowing both the cell interiors and the prison aisle to remain reachable.
    for z in range(-4, 7):
        if z in (-2, 3):
            continue
        for y in (1, 2, 3):
            place(19, y, z, VILLAGE_IRON_BARS, 1)
    for x in range(20, 25):
        if x == 22:
            continue
        for y in (1, 2, 3):
            place(x, y, 1, VILLAGE_IRON_BARS)
    for x, z in ((14, -3), (14, 5), (23, -3), (23, 5)):
        place(x, 1, z, VILLAGE_TORCH)

    # Pillars sit at room edges; corridors and junctions retain their full width.
    for x, z, height in (
        (-4, -4, 5), (4, -4, 5), (-4, 4, 5), (4, 4, 5),
        (-4, -24, 5), (4, -24, 5), (-21, -22, 5), (-15, -22, 5),
        (14, -17, 5), (21, -17, 5), (-6, 16, 7), (6, 16, 7),
        (-6, 28, 7), (6, 28, 7),
    ):
        for y in range(1, height + 1):
            place(x, y, z, MOSSY_STONE_BRICKS if (x + z + seed) % 3 == 0 else STONE_BRICKS)

    for x, z in (
        (-1, -8), (1, -16), (-1, 10), (1, 14),
        (-8, -1), (8, 1), (-12, -19), (9, -12),
        (-6, 18), (6, 18), (-6, 26), (6, 26),
    ):
        place(x, 1, z, VILLAGE_TORCH)

    # Small lava basins flank the portal. A solid bottom and a complete one-
    # block-high brick rim bound every lava source on all horizontal sides.
    for x0, x1 in ((-6, -3), (3, 6)):
        for x in range(x0, x1 + 1):
            for z in range(19, 26):
                place(x, 0, z, STONE_BRICKS)
                boundary = x in (x0, x1) or z in (19, 25)
                place(x, 1, z, STONE_BRICKS if boundary else LAVA)

    frames = tuple(
        [(x, 1, 20, 0) for x in (-1, 0, 1)]
        + [(2, 1, z, 3) for z in (21, 22, 23)]
        + [(x, 1, 24, 2) for x in (-1, 0, 1)]
        + [(-2, 1, z, 1) for z in (21, 22, 23)]
    )
    for x, y, z, yaw in frames:
        place(x, y, z, END_PORTAL_FRAME, yaw)
    # One silverfish cage guards the approach while both side lanes and the
    # secret-teleport landing at local (0, 1, 17) remain clear.
    place(*STRONGHOLD_SPAWNER_POSITION, SPAWNER)
    for x in range(-2, 3):
        for z in range(20, 25):
            place(x, 0, z, STONE_BRICKS)

    # The library chest is accessible from the cross aisle, and storeroom
    # chests have space both above them and in front of them for opening.
    variant = (seed >> 7) & 1
    chests = ((-14, 1, 4), (-20, 1, -15 - variant), (20, 1, -10 - variant))
    for x, y, z in chests:
        place(x, y, z, CHEST, 2)
        decorations.pop((x, y + 1, z), None)

    return StrongholdLayout(
        tuple((x, z, height) for (x, z), height in sorted(columns.items())),
        tuple((*position, block, yaw) for position, (block, yaw) in sorted(decorations.items())),
        chests,
        frames,
    )
