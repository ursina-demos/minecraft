"""Immutable End-city architecture shared by chunk generation and gameplay.

The complete layout is planned in local coordinates before any chunk is read.
This keeps stairs, loot, guardians and the ship identical across stream edges.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from block_types import (
    AIR, CHEST, END_ROD, END_STONE_BRICKS, GLASS_PANE, ITEM_FRAME_ELYTRA,
    PURPUR_BLOCK, PURPUR_PILLAR, PURPUR_SLAB, PURPUR_STAIRS,
)

END_CITY_GRID_SIZE = 384
END_CITY_RADIUS = 128
END_CITY_STARTER_CENTER = (320, 0)
END_CITY_BASE_Y = 24


@dataclass(frozen=True, slots=True)
class EndCityPlan:
    center_x: int
    center_z: int
    base_y: int
    yaw: int
    seed: int
    starter: bool = False
    kind: str = "end_city"

    def rotate(self, x: int, z: int) -> tuple[int, int]:
        for _ in range(self.yaw & 3):
            x, z = z, -x
        return x, z

    def position(self, x: int, y: int, z: int) -> tuple[int, int, int]:
        x, z = self.rotate(x, z)
        return self.center_x + x, self.base_y + y, self.center_z + z


@dataclass(frozen=True, slots=True)
class EndCityChestInfo:
    position: tuple[int, int, int]
    kind: str
    seed: int


@dataclass(frozen=True, slots=True)
class EndItemFrameInfo:
    position: tuple[int, int, int]
    item_id: str
    seed: int
    rotation: int = 0


@dataclass(frozen=True, slots=True)
class EndCityLayout:
    blocks: tuple[tuple[int, int, int, int, int], ...]
    chests: tuple[tuple[int, int, int, str], ...]
    shulkers: tuple[tuple[int, int, int], ...]
    item_frames: tuple[tuple[int, int, int, int], ...]


@lru_cache(maxsize=128)
def end_city_layout(seed: int) -> EndCityLayout:
    """Construct two walkable towers, a gangway and a moored skyship."""
    blocks: dict[tuple[int, int, int], tuple[int, int]] = {}

    def put(x: int, y: int, z: int, block: int, yaw: int = 0) -> None:
        blocks[x, y, z] = block, yaw

    def box(x0, x1, y0, y1, z0, z1, block, yaw=0):
        for x in range(x0, x1 + 1):
            for z in range(z0, z1 + 1):
                for y in range(y0, y1 + 1):
                    put(x, y, z, block, yaw)

    def tower(cx: int, cz: int, top: int, radius: int = 5):
        box(cx-radius, cx+radius, 0, top, cz-radius, cz+radius, AIR)
        for y in range(top + 1):
            for x in range(cx-radius, cx+radius+1):
                for z in range(cz-radius, cz+radius+1):
                    edge = abs(x-cx) == radius or abs(z-cz) == radius
                    floor = y % 7 == 0
                    if edge or floor:
                        block = END_STONE_BRICKS if y % 7 in (1, 2, 3, 4) else PURPUR_BLOCK
                        if abs(x-cx) == radius and abs(z-cz) == radius:
                            block = PURPUR_PILLAR
                        put(x, y, z, block)
                    if edge and y % 7 in (3, 4) and (
                        (abs(x-cx) <= 1 and abs(z-cz) == radius)
                        or (abs(z-cz) <= 1 and abs(x-cx) == radius)
                    ):
                        put(x, y, z, GLASS_PANE)
        # Purpur eaves and a stepped pagoda roof make the skyline distinctive.
        box(cx-radius-1, cx+radius+1, top+1, top+1, cz-radius-1, cz+radius+1, PURPUR_SLAB)
        box(cx-radius+1, cx+radius-1, top+2, top+2, cz-radius+1, cz+radius-1, PURPUR_BLOCK)
        box(cx-radius+2, cx+radius-2, top+3, top+3, cz-radius+2, cz+radius-2, PURPUR_SLAB)
        for dx, dz in ((-radius, -radius), (radius, -radius), (-radius, radius), (radius, radius)):
            put(cx+dx, top+2, cz+dz, END_ROD)

    tower(0, 0, 21)
    tower(-16, 16, 14)

    # A constellation of lights above each roof identifies this city from afar.
    # Alternating column heights keep the skyline legible through End fog.
    for index, (cx, cz, roof) in enumerate(((0, 0, 24), (-16, 16, 17))):
        for corner, (dx, dz) in enumerate(((-2, -2), (2, -2), (2, 2), (-2, 2))):
            height = 1 + ((seed >> (index * 8 + corner * 2)) & 3)
            box(cx + dx, cx + dx, roof + 1, roof + height, cz + dz, cz + dz, PURPUR_PILLAR)
            put(cx + dx, roof + height + 1, cz + dz, END_ROD)

    # Ground entrances are wide enough for the complete player collision body.
    box(-5, -5, 1, 3, -1, 1, AIR)
    box(-17, -15, 1, 3, 11, 11, AIR)

    def stair_run(cx: int, cz: int, start: int, reverse: bool):
        for step in range(7):
            x = cx + (3-step if reverse else -3+step)
            y = start + step + 1
            # Each stair rises half a block above the preceding tread first.
            for z in (cz, cz+1):
                put(x, y, z, PURPUR_STAIRS, 3 if reverse else 1)
                for clear_y in range(y+1, y+4):
                    put(x, clear_y, z, AIR)
        end_x = cx + (-3 if reverse else 3)
        # Landing at the upper floor, including the quarter turn to next run.
        for z in range(-2, 4):
            if z in (cz, cz+1):
                continue
            put(end_x, start+7, z if cx == 0 else z+cz+2, PURPUR_BLOCK)
            for clear_y in range(start+8, start+11):
                put(end_x, clear_y, z if cx == 0 else z+cz+2, AIR)

    stair_run(0, -3, 0, False)
    stair_run(0, 2, 7, True)
    stair_run(0, -3, 14, False)
    # Side tower uses a simple run ending beside its treasure gallery.
    for step in range(7):
        x = -19 + step
        for z in (13, 14):
            put(x, step+1, z, PURPUR_STAIRS, 1)
            for y in range(step+2, step+5):
                put(x, y, z, AIR)

    # L-shaped bridge to side tower, level with the first main gallery.
    for x in range(-16, -4):
        for z in range(-1, 2):
            put(x, 7, z, PURPUR_BLOCK)
            box(x, x, 8, 10, z, z, AIR)
    for z in range(0, 12):
        for x in range(-17, -14):
            put(x, 7, z, PURPUR_BLOCK)
            box(x, x, 8, 10, z, z, AIR)
    box(-17, -15, 8, 10, 11, 11, AIR)
    for x, z in ((-10, 0), (-16, 6)):
        box(x, x, 0, 6, z, z, PURPUR_PILLAR)

    # Upper ship gangway: full three-block deck and low raised side edges.
    box(5, 21, 14, 14, -1, 1, PURPUR_BLOCK)
    box(5, 21, 15, 18, -1, 1, AIR)
    for x in range(7, 21):
        put(x, 15, -2, PURPUR_SLAB)
        put(x, 15, 2, PURPUR_SLAB)

    # A long pointed hull, raised deck, sheltered treasure cabin and mast.
    for x in range(19, 36):
        width = 1 if x in (19, 35) else (2 if x in (20, 34) else 3)
        for z in range(-width, width+1):
            put(x, 14, z, PURPUR_BLOCK)
            if abs(z) <= max(0, width-1):
                put(x, 13, z, PURPUR_BLOCK)
            if abs(z) == width:
                put(x, 15, z, PURPUR_SLAB)
        put(x, 12, 0, PURPUR_PILLAR, 1)
    box(26, 32, 15, 18, -2, 2, AIR)
    for x in range(26, 33):
        for y in range(15, 19):
            for z in (-2, 2):
                put(x, y, z, END_STONE_BRICKS)
    box(32, 32, 15, 18, -2, 2, END_STONE_BRICKS)
    box(26, 32, 19, 19, -3, 3, PURPUR_SLAB)
    box(24, 24, 15, 24, -2, -2, PURPUR_PILLAR)
    box(23, 25, 22, 22, -2, -2, PURPUR_PILLAR, 1)
    put(24, 25, -2, END_ROD)
    put(34, 16, 0, END_ROD)

    chests = ((3, 1, 3, "end_city"), (-2, 8, 1, "end_city"),
              (-2, 15, -1, "end_city"), (-16, 8, 18, "end_city"),
              (28, 15, 1, "end_ship"), (30, 15, -1, "end_ship"))
    for x, y, z, _kind in chests:
        put(x, y, z, CHEST, 2)
        put(x, y+1, z, AIR)
    frames = ((31, 16, 0, 3),)
    for x, y, z, yaw in frames:
        put(x, y, z, ITEM_FRAME_ELYTRA, yaw)
    for x, y, z in ((2, 1, -4), (2, 8, 4), (2, 15, 4), (-19, 8, 18), (27, 15, -1)):
        put(x, y, z, END_ROD)
    shulkers = ((-4, 1, 3), (4, 8, 3), (4, 15, 3),
                (-19, 8, 19), (22, 15, 1), (33, 15, 1))
    return EndCityLayout(
        tuple((*pos, block, yaw) for pos, (block, yaw) in sorted(blocks.items())),
        chests, shulkers, frames,
    )

def legacy_end_city_reward_aliases(plan: EndCityPlan) -> dict[str, dict[tuple[int, int, int], tuple[int, int, int]]]:
    """The public procedural layout retains the project's original reward coordinates."""
    return {"chest": {}, "frame": {}, "shulker": {}}
