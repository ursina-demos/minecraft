"""Small cached player collision boxes for rendered stairs and half slabs.

Purpur collision follows the project’s procedural treads and slabs. Other blocks
keep their existing full-cell solidity and village corners use saved handedness.
"""
from __future__ import annotations

from functools import lru_cache
from itertools import product

from block_types import BLOCK_TYPES, TILE_PURPUR_BLOCK
from end_city_block_models import PURPUR_MODELS, PURPUR_SHAPE_MODELS

FULL_CELL = ((0., 0., 0., 1., 1., 1.),)
_LEGACY_BOXES = {
    "slab_bottom": ((0., 0., 0., 1., .5, 1.),),
    "slab_top": ((0., .5, 0., 1., 1., 1.),),
    "stairs_bottom": ((0., 0., 0., 1., .5, 1.), (0., .5, .5, 1., 1., 1.)),
    "stairs_top": ((0., .5, 0., 1., 1., 1.), (0., 0., .5, 1., .5, 1.)),
    "stairs_outer_left": ((0., 0., 0., 1., .5, 1.), (0., .5, .5, .5, 1., 1.)),
    "stairs_outer_right": ((0., 0., 0., 1., .5, 1.), (.5, .5, .5, 1., 1., 1.)),
}


def _rotate_box(bounds, yaw, pitch=0):
    corners = []
    for side in product((0, 1), repeat=3):
        x, y, z = (bounds[axis + 3 * side[axis]] for axis in range(3))
        for _ in range(pitch):
            y, z = 1-z, y
        for _ in range(yaw & 3):
            x, z = z, 1-x
        corners.append((x, y, z))
    return (tuple(min(point[axis] for point in corners) for axis in range(3))
            + tuple(max(point[axis] for point in corners) for axis in range(3)))


@lru_cache(maxsize=256)
def player_collision_boxes(block_id: int, yaw: int = 0):
    """Return local solid component AABBs; caller decides block solidity."""
    block = BLOCK_TYPES.get(block_id)
    if block is None:
        return FULL_CELL
    if (block.shape in PURPUR_SHAPE_MODELS
            and all(tile == TILE_PURPUR_BLOCK for tile in block.tiles)):
        model, rotation, pitch = PURPUR_SHAPE_MODELS[block.shape]
        return tuple(_rotate_box(tuple(value / 16 for value in bounds),
                                 rotation + yaw, pitch)
                     for bounds, _faces in PURPUR_MODELS[model])
    return tuple(_rotate_box(bounds, yaw)
                 for bounds in _LEGACY_BOXES.get(block.shape, FULL_CELL))
