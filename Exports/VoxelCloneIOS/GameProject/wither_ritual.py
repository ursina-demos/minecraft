"""Recognize a Wither summoning structure without changing the world."""

from dataclasses import dataclass
from typing import Callable

from block_types import AIR, SOUL_SAND, SOUL_SOIL, WITHER_SKELETON_SKULL

Cell = tuple[int, int, int]


@dataclass(frozen=True, slots=True)
class WitherRitual:
    blocks: tuple[Cell, ...]
    spawn_position: tuple[float, float, float]


def find_wither_ritual(last_skull: Cell, get_block: Callable[..., int]) -> WitherRitual | None:
    """Accept either horizontal axis, mixed soul blocks, and any last skull.

    The three skulls sit on a three-wide soul-block shoulder, with one soul
    block below its center. The two bottom corners must be air, as in Java.
    """

    x, y, z = map(int, last_skull)
    if get_block(x, y, z) != WITHER_SKELETON_SKULL:
        return None
    soul = (SOUL_SAND, SOUL_SOIL)
    for dx, dz in ((1, 0), (0, 1)):
        for offset in (-1, 0, 1):
            cx, cz = x - dx * offset, z - dz * offset
            skulls = tuple((cx + dx * side, y, cz + dz * side) for side in (-1, 0, 1))
            shoulders = tuple((bx, by - 1, bz) for bx, by, bz in skulls)
            stem = (cx, y - 2, cz)
            corners = ((cx - dx, y - 2, cz - dz), (cx + dx, y - 2, cz + dz))
            if (all(get_block(*cell) == WITHER_SKELETON_SKULL for cell in skulls)
                    and all(get_block(*cell) in soul for cell in (*shoulders, stem))
                    and all(get_block(*cell) == AIR for cell in corners)):
                return WitherRitual((*skulls, *shoulders, stem), (cx + .5, y - 2 + .01, cz + .5))
    return None
