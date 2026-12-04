"""Pure End portal geometry and the short flight of a searching Ender Eye."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import math


Position = tuple[int, int, int]
Getter = Callable[[int, int, int], int]


@dataclass(frozen=True, slots=True)
class EndPortalRing:
    center: Position

    @property
    def frames(self) -> tuple[tuple[Position, int], ...]:
        x, y, z = self.center
        # Saved block yaw is south/east/north/west: 0/1/2/3.
        return tuple(
            [((x + offset, y, z - 2), 0) for offset in (-1, 0, 1)]
            + [((x + 2, y, z + offset), 3) for offset in (-1, 0, 1)]
            + [((x + offset, y, z + 2), 2) for offset in (-1, 0, 1)]
            + [((x - 2, y, z + offset), 1) for offset in (-1, 0, 1)]
        )

    @property
    def interior(self) -> tuple[Position, ...]:
        x, y, z = self.center
        return tuple((x + dx, y, z + dz) for dx in (-1, 0, 1) for dz in (-1, 0, 1))


def find_completed_end_portal(
    clicked: Position,
    get_block: Getter,
    get_rotation: Getter,
    *,
    eyed_frame_id: int = 128,
) -> EndPortalRing | None:
    """Find one exact inward-facing twelve-frame ring containing clicked."""

    x, y, z = map(int, clicked)
    offsets = EndPortalRing((0, 0, 0)).frames
    for (dx, _dy, dz), _yaw in offsets:
        ring = EndPortalRing((x - dx, y, z - dz))
        if all(int(get_block(*cell)) == eyed_frame_id and int(get_rotation(*cell)) == yaw
               for cell, yaw in ring.frames):
            return ring
    return None


def searching_eye_target(
    origin: tuple[float, float, float],
    destination: tuple[float, float, float],
) -> tuple[float, float, float]:
    """Lead twelve blocks toward a distant stronghold, or descend at its site."""

    start, finish = tuple(map(float, origin)), tuple(map(float, destination))
    if not all(math.isfinite(value) for value in (*start, *finish)):
        raise ValueError("Eye flight coordinates must be finite")
    dx, dz = finish[0] - start[0], finish[2] - start[2]
    horizontal = math.hypot(dx, dz)
    if horizontal <= 12.0:
        return finish
    return start[0] + dx * 12.0 / horizontal, start[1] + 8.0, start[2] + dz * 12.0 / horizontal


def searching_eye_position(
    start: tuple[float, float, float],
    target: tuple[float, float, float],
    age: float,
) -> tuple[float, float, float]:
    fraction = max(0.0, min(1.0, float(age) / 2.0))
    eased = fraction * fraction * (3.0 - 2.0 * fraction)
    return tuple(float(a) + (float(b) - float(a)) * eased for a, b in zip(start, target))
