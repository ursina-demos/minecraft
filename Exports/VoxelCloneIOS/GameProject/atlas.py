"""Pure-Python atlas helpers shared by the mesher and tests."""

from __future__ import annotations

from functools import lru_cache

from settings import ATLAS_HALF_TEXEL, ATLAS_TILES_X, ATLAS_TILES_Y


@lru_cache(maxsize=ATLAS_TILES_X * ATLAS_TILES_Y)
def tile_rect(tile_index: int) -> tuple[float, float, float, float]:
    """Return an inset OpenGL UV rectangle for a top-origin PNG tile index."""

    tile = int(tile_index)
    if not 0 <= tile < ATLAS_TILES_X * ATLAS_TILES_Y:
        raise ValueError(f"Atlas tile index {tile} is outside the atlas")

    tile_x = tile % ATLAS_TILES_X
    png_row = tile // ATLAS_TILES_X
    gl_row = (ATLAS_TILES_Y - 1) - png_row
    tile_width = 1.0 / ATLAS_TILES_X
    tile_height = 1.0 / ATLAS_TILES_Y

    u0 = tile_x * tile_width + ATLAS_HALF_TEXEL
    v0 = gl_row * tile_height + ATLAS_HALF_TEXEL
    u1 = (tile_x + 1) * tile_width - ATLAS_HALF_TEXEL
    v1 = (gl_row + 1) * tile_height - ATLAS_HALF_TEXEL
    return u0, v0, u1, v1


ATLAS_RECTS = tuple(tile_rect(index) for index in range(ATLAS_TILES_X * ATLAS_TILES_Y))
