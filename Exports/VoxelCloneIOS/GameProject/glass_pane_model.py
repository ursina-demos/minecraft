"""A framed glass partition assembled from a mullion, rails and panes."""

from __future__ import annotations

from collections.abc import Mapping
from functools import lru_cache

from block_types import BLOCK_TYPES
from end_block_models import NativeBlockQuad


# The axis and sign point outward from the central mullion.
_DIRECTIONS = {"north": (2, -1), "east": (0, 1), "south": (2, 1), "west": (0, -1)}
HORIZONTAL_FACES = tuple(_DIRECTIONS)
_FRAME_TEXTURE = "glass_pane_top"


def pane_connections(neighbors: Mapping[str, int]) -> frozenset[str]:
    """Connect to other panes and full-height solid neighbors."""
    return frozenset(
        face for face in HORIZONTAL_FACES
        if (block := BLOCK_TYPES.get(neighbors.get(face))) is not None
        and (block.shape == "pane" or (block.shape == "cube" and block.solid))
    )


def _prism(lo, hi, texture, joint=None):
    """Emit a post or rail and omit the end hidden by its central joint."""
    for axis in range(3):
        horizontal, vertical = ((2, 1), (0, 2), (0, 1))[axis]
        for sign in (-1, 1):
            cullface = None
            if joint is not None:
                direction, length_axis, outward_sign = joint
                if axis == length_axis:
                    if sign != outward_sign:
                        continue
                    cullface = direction
            normal = [0, 0, 0]
            normal[axis] = sign
            positions = []
            uvs = []
            for right, high in ((False, False), (True, False), (True, True), (False, True)):
                point = list(lo)
                point[axis] = hi[axis] if sign > 0 else lo[axis]
                point[horizontal] = hi[horizontal] if right else lo[horizontal]
                point[vertical] = hi[vertical] if high else lo[vertical]
                positions.append(tuple(point))
                uvs.append((point[horizontal], point[vertical]))
            yield NativeBlockQuad(tuple(positions), tuple(normal), texture, tuple(uvs), cullface)


@lru_cache(maxsize=16)
def pane_model_quads(connections: frozenset[str]) -> tuple[NativeBlockQuad, ...]:
    """Return one mullion with a glazed panel toward each connected cell."""
    left, right = 0.41, 0.59
    result = list(_prism((left, 0.0, left), (right, 1.0, right), _FRAME_TEXTURE))
    for direction, (axis, sign) in _DIRECTIONS.items():
        if direction not in connections:
            continue
        start, end = (0.0, left) if sign < 0 else (right, 1.0)
        for bottom, top, half_width, texture in (
            (0.0, 0.09, 0.07, _FRAME_TEXTURE),
            (0.09, 0.91, 0.025, "glass"),
            (0.91, 1.0, 0.07, _FRAME_TEXTURE),
        ):
            lo = [0.5 - half_width, bottom, 0.5 - half_width]
            hi = [0.5 + half_width, top, 0.5 + half_width]
            lo[axis], hi[axis] = start, end
            result.extend(_prism(lo, hi, texture, (direction, axis, sign)))
    return tuple(result)
