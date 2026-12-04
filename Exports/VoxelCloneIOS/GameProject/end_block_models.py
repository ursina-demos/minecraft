"""Small original block sculptures, with saved yaw measured from south towards east."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache


DIRECTION_OFFSETS = {
    "west": (-1, 0, 0), "east": (1, 0, 0), "down": (0, -1, 0),
    "up": (0, 1, 0), "north": (0, 0, -1), "south": (0, 0, 1),
}
_FACE_NAMES = {direction: name for name, direction in DIRECTION_OFFSETS.items()}


@dataclass(frozen=True, slots=True)
class NativeBlockQuad:
    """One face in cell coordinates. The renderer uses the atlas tile by name."""
    positions: tuple
    normal: tuple
    texture: str
    uvs: tuple
    cullface: str | None = None


def box_part(bounds, texture, *, top=None):
    """Describe a solid in sixteenths of a block; tile its faces independently."""
    faces = []
    for face, direction in DIRECTION_OFFSETS.items():
        axis = next(i for i, value in enumerate(direction) if value)
        positive = direction[axis] > 0
        at_boundary = bounds[axis + (3 if positive else 0)] == (16 if positive else 0)
        tile = top if face == "up" and top is not None else texture
        faces.append((face, tile, None, face if at_boundary else None, 0))
    return bounds, tuple(faces)


def _rotate(vector, yaw, pitch):
    x, y, z = vector
    for _ in range(pitch % 4):
        y, z = -z, y
    for _ in range(yaw % 4):
        x, z = z, -x
    return (x, y, z)


def _face_vertices(bounds, normal):
    axis = next(i for i, value in enumerate(normal) if value)
    positive = normal[axis] > 0
    u, v = (axis + 1) % 3, (axis + 2) % 3
    if not positive:
        u, v = v, u
    result = []
    for right, high in ((False, False), (True, False), (True, True), (False, True)):
        point = list(bounds[:3])
        point[axis] = bounds[axis + 3 * positive]
        point[u] = bounds[u + 3 * right]
        point[v] = bounds[v + 3 * high]
        result.append(tuple(n / 16 for n in point))
    return result


def model_quads(name: str, *, yaw: int = 0, pitch: int = 0, models=None):
    parts = _SHAPES[name] if models is None else models[name]
    return _parts_quads(parts, yaw, pitch)


def _parts_quads(parts, yaw=0, pitch=0):
    quads = []
    for bounds, faces in parts:
        for face, tile, rect, cull, turns in faces:
            direction = DIRECTION_OFFSETS[face]
            normal = _rotate(direction, yaw, pitch)
            positions = []
            for vertex in _face_vertices(bounds, direction):
                offset = (coord - .5 for coord in vertex)
                positions.append(tuple(.5 + coord for coord in _rotate(offset, yaw, pitch)))
            u0, v0, u1, v1 = rect if rect is not None else (0, 0, 16, 16)
            uv = tuple((u / 16, 1 - v / 16) for u, v in
                       ((u0, v1), (u1, v1), (u1, v0), (u0, v0)))
            shift = (turns // 90) % 4
            cullface = _FACE_NAMES[_rotate(DIRECTION_OFFSETS[cull], yaw, pitch)] if cull else None
            quads.append(NativeBlockQuad(tuple(positions), normal, tile,
                                         uv[shift:] + uv[:shift], cullface))
    return tuple(quads)


# A fork lantern, a star-shaped flower, a socket plinth and a faceted egg.
_ROD = (
    box_part((4, 0, 4, 12, 2, 12), "purpur_pillar_top"),
    box_part((7, 2, 7, 9, 10, 9), "end_rod"),
    box_part((4, 9, 7, 12, 11, 9), "end_rod"),
    box_part((4, 11, 7, 6, 15, 9), "end_rod"),
    box_part((10, 11, 7, 12, 15, 9), "end_rod"),
)
_FLOWER = (
    box_part((6, 0, 6, 10, 9, 10), "chorus_plant"),
    box_part((2, 7, 5, 14, 11, 11), "chorus_flower"),
    box_part((5, 7, 2, 11, 11, 14), "chorus_flower"),
    box_part((6, 11, 6, 10, 15, 10), "end_rod"),
)
_SOCKET = (
    box_part((0, 0, 0, 16, 7, 16), "end_portal_frame_side", top="end_portal_frame_top"),
    box_part((1, 7, 1, 15, 9, 15), "end_portal_frame_top"),
) + tuple(box_part((x, 9, z, x + 3, 12, z + 3), "end_portal_frame_side")
          for x in (2, 11) for z in (2, 11))
_EGG = tuple(box_part((8 - radius, y0, 8 - radius, 8 + radius, y1, 8 + radius), "dragon_egg")
             for y0, y1, radius in ((0, 2, 3), (2, 5, 5), (5, 9, 6), (9, 12, 5),
                                    (12, 14, 3), (14, 16, 1)))
# Backing sits one sixteenth in from the wall, behind the independent item overlay.
_DISPLAY = (
    box_part((2, 2, 0, 14, 14, .8), "item_frame"),
    box_part((1, 1, 0, 15, 2, 2), "birch_planks"),
    box_part((1, 14, 0, 15, 15, 2), "birch_planks"),
    box_part((1, 2, 0, 2, 14, 2), "birch_planks"),
    box_part((14, 2, 0, 15, 14, 2), "birch_planks"),
)
_SHAPES = {
    "end_rod": _ROD, "chorus_flower": _FLOWER, "dragon_egg": _EGG, "item_frame": _DISPLAY,
    "end_portal_frame": _SOCKET,
    "end_portal_frame_eye": _SOCKET + (
        box_part((5, 9, 5, 11, 12, 11), "end_portal_frame_eye"),
        box_part((7, 12, 7, 9, 14, 9), "end_portal_frame_eye"),
    ),
}
NATIVE_END_SHAPES = frozenset((*_SHAPES, "chorus_plant", "end_rod_horizontal"))


@lru_cache(maxsize=256)
def _branches(connections, thickness):
    parts = [box_part((5, 5, 5, 11, 11, 11), "chorus_plant")]
    for name in sorted(connections):
        direction = DIRECTION_OFFSETS[name]
        axis = next(i for i, step in enumerate(direction) if step)
        low, high = [8 - thickness] * 3, [8 + thickness] * 3
        low[axis], high[axis] = (11, 16) if direction[axis] > 0 else (0, 5)
        parts.append(box_part(tuple(low + high), "chorus_plant"))
    return _parts_quads(parts)


@lru_cache(maxsize=128)
def _posed(shape, yaw):
    if shape == "end_rod_horizontal":
        return model_quads("end_rod", yaw=yaw, pitch=1)
    return model_quads(shape, yaw=yaw)


def block_model_quads(shape, yaw=0, connections=frozenset(), variant_seed=0):
    if shape == "chorus_plant":
        return _branches(connections, 1.5 if variant_seed & 1 else 2)
    return _posed(shape, yaw % 4)


def chorus_connections(neighbors: Mapping[str, int]) -> frozenset[str]:
    from block_types import CHORUS_FLOWER, CHORUS_PLANT, END_STONE
    return frozenset(face for face, block in neighbors.items()
                     if block in (CHORUS_PLANT, CHORUS_FLOWER)
                     or (face == "down" and block == END_STONE))
