"""Procedural half-block slabs and solid four-tread masonry steps."""
from functools import lru_cache

from end_block_models import box_part, model_quads


def _step_parts(turn, inverted):
    parts = []
    for tread in range(4):
        y0, y1 = 4 * tread, 4 * (tread + 1)
        if inverted:
            y0, y1 = 16 - y1, 16 - y0
        edge = 4 * tread
        for_left = turn.endswith("left")
        if turn == "straight":
            spans = [(0, edge, 16, 16)]
        elif turn.startswith("outer"):
            low, high = (0, 16 - edge) if for_left else (edge, 16)
            spans = [(low, edge, high, 16)]
        else:
            spans = [(0, edge, 16, 16)]
            if edge:
                low, high = (0, 16 - edge) if for_left else (edge, 16)
                spans.append((low, 0, high, edge))
        for x0, z0, x1, z1 in spans:
            parts.append(box_part((x0, y0, z0, x1, y1, z1), "purpur_block"))
    return tuple(parts)


# The same solid elements feed player collision and mesh generation.
PURPUR_MODELS = {
    "slab_bottom": (box_part((0, 0, 0, 16, 8, 16), "purpur_block"),),
    "slab_top": (box_part((0, 8, 0, 16, 16, 16), "purpur_block"),),
}
for half in ("bottom", "top"):
    for turn in ("straight", "outer_left", "outer_right", "inner_left", "inner_right"):
        if turn == "straight":
            name = f"stairs_{half}"
        elif half == "top":
            name = f"stairs_top_{turn}"
        else:
            name = f"stairs_{turn}"
        PURPUR_MODELS[name] = _step_parts(turn, half == "top")
PURPUR_SHAPE_MODELS = {name: (name, 0, 0) for name in PURPUR_MODELS}
NATIVE_PURPUR_SHAPES = frozenset(PURPUR_MODELS)


@lru_cache(maxsize=48)
def purpur_model_quads(shape, yaw=0):
    return model_quads(shape, yaw=yaw, models=PURPUR_MODELS)
