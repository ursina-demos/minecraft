"""Bounded Chorus Fruit destination search against actual loaded voxels.

The local 26.3-snapshot-10 TeleportRandomlyConsumeEffect samples each axis
within a diameter of 16 and tries 16 times; LivingEntity.randomTeleport then
searches downward for ground. This engine snaps feet to the supporting voxel
and checks the whole player footprint because its movement uses voxel AABBs.
"""

from __future__ import annotations

import math
from typing import Callable, Protocol, Sequence

from block_types import (
    BLOCK_TYPES, CACTUS, END_CRYSTAL, END_GATEWAY, END_PORTAL, FIRE,
    LAVA, MAGMA_BLOCK, MISSING_BLOCK, NETHER_PORTAL, WATER, is_solid_block,
)
from settings import CHUNK_HEIGHT


CHORUS_TELEPORT_ATTEMPTS = 16
CHORUS_TELEPORT_DIAMETER = 16.0
CHORUS_FRUIT_COOLDOWN = 1.0
_EPSILON = 0.001
_UNSAFE_BLOCKS = frozenset((
    WATER, LAVA, FIRE, CACTUS, MAGMA_BLOCK, NETHER_PORTAL, END_PORTAL,
    END_GATEWAY, END_CRYSTAL, MISSING_BLOCK,
))


class RandomSource(Protocol):
    def random(self) -> float: ...


Position = tuple[float, float, float]


def find_chorus_destination(
    origin: Sequence[float],
    get_block: Callable[[int, int, int], int],
    is_loaded: Callable[[int, int], bool],
    *,
    rng: RandomSource,
    width: float = 0.62,
    height: float = 1.8,
    world_height: int = CHUNK_HEIGHT,
    occupied: Callable[[Position], bool] | None = None,
) -> Position | None:
    """Return a supported, dry, loaded player position, without changing state.

    At most sixteen candidate columns are considered. A blocked landing rejects
    that attempt rather than tunnelling down through the obstruction. Unknown
    cells, liquids, hazards and body overlap reject the complete destination.
    """

    try:
        origin_x, origin_y, origin_z = map(float, origin)
        width, height = float(width), float(height)
        world_height = int(world_height)
    except (TypeError, ValueError, OverflowError):
        return None
    if (
        not all(math.isfinite(v) for v in (origin_x, origin_y, origin_z, width, height))
        or width <= 0.0 or height <= 0.0 or world_height <= height + 1.0
    ):
        return None

    def block_at(x: int, y: int, z: int) -> int:
        if not 0 <= y < world_height:
            return MISSING_BLOCK
        try:
            if not is_loaded(x, z):
                return MISSING_BLOCK
            block = int(get_block(x, y, z))
            return block if block in BLOCK_TYPES else MISSING_BLOCK
        except Exception:
            return MISSING_BLOCK

    half_width = width * 0.5
    for _ in range(CHORUS_TELEPORT_ATTEMPTS):
        x = origin_x + (rng.random() - 0.5) * CHORUS_TELEPORT_DIAMETER
        y = min(world_height - 1.0, max(
            0.0, origin_y + (rng.random() - 0.5) * CHORUS_TELEPORT_DIAMETER,
        ))
        z = origin_z + (rng.random() - 0.5) * CHORUS_TELEPORT_DIAMETER
        center_x, center_z = math.floor(x), math.floor(z)
        floor_y = math.floor(y) - 1
        while floor_y >= 0:
            support = block_at(center_x, floor_y, center_z)
            # Do not search through unknown columns, fluids, or other hazards.
            if support in _UNSAFE_BLOCKS or is_solid_block(support):
                break
            floor_y -= 1
        if floor_y < 0 or support in _UNSAFE_BLOCKS or not is_solid_block(support):
            continue
        feet_y = floor_y + 1.0 + _EPSILON
        if feet_y + height > world_height:
            continue
        x_cells = range(math.floor(x - half_width + 1e-5), math.floor(x + half_width - 1e-5) + 1)
        z_cells = range(math.floor(z - half_width + 1e-5), math.floor(z + half_width - 1e-5) + 1)
        y_cells = range(floor_y + 1, math.floor(feet_y + height - 1e-5) + 1)
        supported = all(
            (block := block_at(bx, floor_y, bz)) not in _UNSAFE_BLOCKS
            and is_solid_block(block)
            for bx in x_cells for bz in z_cells
        )
        if not supported:
            continue
        clear = all(
            (block := block_at(bx, by, bz)) not in _UNSAFE_BLOCKS
            and not is_solid_block(block)
            for bx in x_cells for by in y_cells for bz in z_cells
        )
        candidate = (x, feet_y, z)
        if clear and (occupied is None or not occupied(candidate)):
            return candidate
    return None
