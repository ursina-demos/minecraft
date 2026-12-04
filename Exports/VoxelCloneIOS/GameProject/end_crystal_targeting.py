"""Combat bounds for the visible End crystal above its nonsolid anchor cell.

The lower volume covers the stone pedestal. The upper volume covers the
floating beacon and its three orbiting shards throughout their animation.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence

from block_types import END_CRYSTAL
from voxel_raycast import RaycastHit

Cell = tuple[int, int, int]
Vec3 = tuple[float, float, float]


def crystal_bounds(position: Sequence[int]) -> tuple[tuple[Vec3, Vec3], ...]:
    x, y, z = position
    return (
        ((x - .25, y, z - .25), (x + 1.25, y + .5, z + 1.25)),
        ((x - .4, y + .7, z - .4), (x + 1.4, y + 3.3, z + 1.4)),
    )


def crystal_positions(world) -> tuple[Cell, ...]:
    """Share the world's bounded, revision-cached visible-object discovery."""
    query = getattr(world, "active_end_object_visual_states", None)
    if callable(query):
        records = query()
    else:
        plans = getattr(getattr(world, "generator", None), "crystal_plans", None)
        records = plans() if callable(plans) else ()
    positions = []
    seen = set()
    for record in records:
        if isinstance(record, Mapping):
            if record.get("block_id", END_CRYSTAL) != END_CRYSTAL:
                continue
            position = record.get("position", ())
        else:
            position = getattr(record, "position", ())
        cell = tuple(map(int, position))
        if len(cell) == 3 and cell not in seen:
            positions.append(cell)
            seen.add(cell)
        if len(positions) >= 64:
            break
    return tuple(positions)


def _box_hit(origin: Vec3, direction: Vec3, bounds, limit: float):
    near, far = 0.0, limit
    normal = (0, 0, 0)
    for axis, (value, delta, low, high) in enumerate(zip(origin, direction, *bounds)):
        if abs(delta) <= 1e-12:
            if value < low or value > high:
                return None
            continue
        first, second = (low - value) / delta, (high - value) / delta
        if first > second:
            first, second = second, first
        if first > near:
            near = first
            face = [0, 0, 0]
            face[axis] = -1 if delta > 0 else 1
            normal = tuple(face)
        far = min(far, second)
        if near > far:
            return None
    return near, normal


def raycast_end_crystals(
    world, origin: Iterable[float], direction: Iterable[float], max_distance: float,
    *, positions: Iterable[Cell] | None = None,
) -> RaycastHit | None:
    """Return the nearest live crystal; callers arbitrate walls and mobs."""
    origin, direction = tuple(map(float, origin)), tuple(map(float, direction))
    limit = float(max_distance)
    if (len(origin) != 3 or len(direction) != 3 or limit < 0.0
            or not all(math.isfinite(v) for v in (*origin, *direction, limit))):
        return None
    length = math.hypot(*direction)
    if length <= 1e-12:
        return None
    direction = tuple(v / length for v in direction)
    nearest = None
    loaded = getattr(world, "_fluid_cell_loaded", None)
    for cell in crystal_positions(world) if positions is None else positions:
        best = None
        for bounds in crystal_bounds(cell):
            hit = _box_hit(origin, direction, bounds, limit)
            if hit is not None and (best is None or hit[0] < best[0]):
                best = hit
        if best is None:
            continue
        if callable(loaded) and not loaded(cell[0], cell[2]):
            continue
        if world.get_block(*cell) != END_CRYSTAL:
            continue
        distance, normal = best
        if nearest is None or distance < nearest.distance:
            nearest = RaycastHit(tuple(cell), None, normal, distance, END_CRYSTAL)
            limit = distance
    return nearest
