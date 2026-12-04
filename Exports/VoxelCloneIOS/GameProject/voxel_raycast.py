"""Collider-free Amanatides-and-Woo voxel traversal and AABB helpers."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable, Sequence

from block_types import is_targetable_block

Int3 = tuple[int, int, int]
BlockGetter = Callable[[int, int, int], int]
BlockPredicate = Callable[[int], bool]


@dataclass(frozen=True, slots=True)
class RaycastHit:
    voxel: Int3
    previous: Int3 | None
    normal: Int3
    distance: float
    block_id: int


def _axis_dda(origin: float, direction: float, voxel: int) -> tuple[int, float, float]:
    if direction > 0.0:
        return 1, ((voxel + 1.0) - origin) / direction, 1.0 / direction
    if direction < 0.0:
        return -1, (origin - voxel) / -direction, 1.0 / -direction
    return 0, math.inf, math.inf


def voxel_dda(
    origin: Sequence[float],
    direction: Sequence[float],
    max_distance: float,
    get_block: BlockGetter,
    is_targetable: BlockPredicate = is_targetable_block,
) -> RaycastHit | None:
    if len(origin) != 3 or len(direction) != 3:
        raise ValueError("origin and direction must contain exactly three values")
    if max_distance < 0.0:
        raise ValueError("max_distance must be non-negative")

    ox, oy, oz = map(float, origin)
    dx, dy, dz = map(float, direction)
    length = math.sqrt(dx * dx + dy * dy + dz * dz)
    if length <= 1e-12:
        return None
    dx /= length
    dy /= length
    dz /= length

    vx = math.floor(ox)
    vy = math.floor(oy)
    vz = math.floor(oz)
    starting_block = get_block(vx, vy, vz)
    if is_targetable(starting_block):
        return RaycastHit((vx, vy, vz), None, (0, 0, 0), 0.0, starting_block)

    step_x, t_max_x, t_delta_x = _axis_dda(ox, dx, vx)
    step_y, t_max_y, t_delta_y = _axis_dda(oy, dy, vy)
    step_z, t_max_z, t_delta_z = _axis_dda(oz, dz, vz)

    previous: Int3 = (vx, vy, vz)
    while True:
        # Stable X -> Y -> Z tie order avoids edge-dependent flicker.
        if t_max_x <= t_max_y and t_max_x <= t_max_z:
            distance = t_max_x
            if distance > max_distance:
                return None
            previous = (vx, vy, vz)
            vx += step_x
            normal = (-step_x, 0, 0)
            t_max_x += t_delta_x
        elif t_max_y <= t_max_z:
            distance = t_max_y
            if distance > max_distance:
                return None
            previous = (vx, vy, vz)
            vy += step_y
            normal = (0, -step_y, 0)
            t_max_y += t_delta_y
        else:
            distance = t_max_z
            if distance > max_distance:
                return None
            previous = (vx, vy, vz)
            vz += step_z
            normal = (0, 0, -step_z)
            t_max_z += t_delta_z

        block_id = get_block(vx, vy, vz)
        if is_targetable(block_id):
            return RaycastHit((vx, vy, vz), previous, normal, distance, block_id)


def aabb_intersects_block(
    minimum: Sequence[float],
    maximum: Sequence[float],
    block_position: Sequence[int],
) -> bool:
    if len(minimum) != 3 or len(maximum) != 3 or len(block_position) != 3:
        raise ValueError("AABB and block vectors must contain three components")
    min_x, min_y, min_z = map(float, minimum)
    max_x, max_y, max_z = map(float, maximum)
    block_x, block_y, block_z = map(int, block_position)
    return (
        min_x < block_x + 1
        and max_x > block_x
        and min_y < block_y + 1
        and max_y > block_y
        and min_z < block_z + 1
        and max_z > block_z
    )
