"""Shared liquid geometry and exact queries for its two surface triangles.

The four corner heights belong to world-grid vertices, so neighboring cells
and chunks always join at the same edge.  Runtime flow depths remain unchanged.
"""

from __future__ import annotations

import math
from collections.abc import Callable

from block_types import WATER

BlockGetter = Callable[[int, int, int], int | tuple[int, int]]
HeightGetter = Callable[[int, int, int, int], float]
FluidCorners = tuple[float, float, float, float]
WaterCorners = FluidCorners
_DEFAULT_HEIGHT = 8.0 / 9.0
_MIN_HEIGHT = 1.0 / 9.0


def fluid_corner_heights(
    get_block: BlockGetter,
    get_height: HeightGetter | None,
    x: int,
    y: int,
    z: int,
    fluid: int = WATER,
) -> FluidCorners:
    """Return local heights in 00, 10, 11, 01 order for a known liquid cell.

Only the same liquid contributes to a vertex; solid banks, cutouts and air
do not lower an isolated source.  A covered neighboring column reaches the
upper cell boundary, which joins waterfalls without holes.  Reading samples
in world-coordinate order also makes both sides of negative chunk boundaries
bit-for-bit identical before vertex-buffer conversion.
"""

    samples: dict[tuple[int, int], tuple[float, bool] | None] = {}

    def block_at(px: int, py: int, pz: int) -> int:
        value = get_block(px, py, pz)
        return int(value[0] if isinstance(value, tuple) else value)

    def sample(px: int, pz: int) -> tuple[float, bool] | None:
        key = (px, pz)
        if key not in samples:
            if block_at(px, y, pz) != fluid:
                samples[key] = None
            elif block_at(px, y + 1, pz) == fluid:
                samples[key] = (1.0, True)
            else:
                value = (
                    _DEFAULT_HEIGHT if get_height is None
                    else float(get_height(px, y, pz, fluid))
                )
                # Coarse LOD copies need the same source-height fallback as
                # the other liquid mesh when no full-resolution cell exists.
                if not math.isfinite(value) or value <= 0.0:
                    value = _DEFAULT_HEIGHT
                samples[key] = (max(_MIN_HEIGHT, min(1.0, value)), False)
        return samples[key]

    result: list[float] = []
    for vx, vz in ((x, z), (x + 1, z), (x + 1, z + 1), (x, z + 1)):
        values = [
            value
            for px in (vx - 1, vx)
            for pz in (vz - 1, vz)
            if (value := sample(px, pz)) is not None
        ]
        if any(covered for _height, covered in values):
            result.append(1.0)
        elif values:
            result.append(sum(height for height, _covered in values) / len(values))
        else:
            result.append(_DEFAULT_HEIGHT)
    return tuple(result)  # type: ignore[return-value]


def fluid_surface_height(corners: FluidCorners, u: float, v: float) -> float:
    """Sample the mesh's fixed 00-to-11 diagonal, in cell-local X/Z."""

    u = max(0.0, min(1.0, float(u)))
    v = max(0.0, min(1.0, float(v)))
    h00, h10, h11, h01 = corners
    if u >= v:
        return h00 + u * (h10 - h00) + v * (h11 - h10)
    return h00 + u * (h11 - h01) + v * (h01 - h00)


def fluid_box_overlap_volume(
    corners: FluidCorners,
    min_x: float,
    min_y: float,
    min_z: float,
    max_x: float,
    max_y: float,
    max_z: float,
) -> float:
    """Integrate liquid inside a box in cell-local coordinates, exactly.

Clipping the two planar triangles against the box and its horizontal bounds
avoids center-sample errors near a sloped waterline or a shallow shore.
"""

    x0, x1 = max(0.0, min_x), min(1.0, max_x)
    z0, z1 = max(0.0, min_z), min(1.0, max_z)
    low, high = max(0.0, min_y), min(1.0, max_y)
    if x1 <= x0 or z1 <= z0 or high <= low:
        return 0.0
    h00, h10, h11, h01 = corners
    triangles = (
        [(0.0, 0.0, h00), (1.0, 0.0, h10), (1.0, 1.0, h11)],
        [(0.0, 0.0, h00), (1.0, 1.0, h11), (0.0, 1.0, h01)],
    )

    def clip(polygon, coordinate: int, boundary: float, sign: int):
        if not polygon:
            return []
        result = []
        previous = polygon[-1]
        previous_distance = sign * (previous[coordinate] - boundary)
        for current in polygon:
            distance = sign * (current[coordinate] - boundary)
            if (distance >= 0.0) != (previous_distance >= 0.0):
                fraction = previous_distance / (previous_distance - distance)
                result.append(tuple(
                    previous[index] + fraction * (current[index] - previous[index])
                    for index in range(3)
                ))
            if distance >= 0.0:
                result.append(current)
            previous, previous_distance = current, distance
        return result

    def integral_above(polygon, level: float) -> float:
        polygon = clip(polygon, 2, level, 1)
        if len(polygon) < 3:
            return 0.0
        a = polygon[0]
        total = 0.0
        for index in range(1, len(polygon) - 1):
            b, c = polygon[index], polygon[index + 1]
            area = abs((b[0] - a[0]) * (c[1] - a[1])
                       - (b[1] - a[1]) * (c[0] - a[0])) * 0.5
            total += area * ((a[2] + b[2] + c[2]) / 3.0 - level)
        return total

    volume = 0.0
    for polygon in triangles:
        for coordinate, boundary, sign in ((0, x0, 1), (0, x1, -1),
                                            (1, z0, 1), (1, z1, -1)):
            polygon = clip(polygon, coordinate, boundary, sign)
        volume += integral_above(polygon, low) - integral_above(polygon, high)
    return max(0.0, min((x1 - x0) * (z1 - z0) * (high - low), volume))


# Retain the established water API for callers outside the shared mesher.
water_corner_heights = fluid_corner_heights
water_surface_height = fluid_surface_height
water_box_overlap_volume = fluid_box_overlap_volume
