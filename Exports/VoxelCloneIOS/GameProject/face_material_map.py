"""Compact per-face material lookup used by cross-texture greedy meshing.

A greedy rectangle may cover many original voxel faces with different atlas
textures and different quarter-turn rotations.  One unsigned short per face
stores that original material identity.  The fragment shader reconstructs the
source face from the interpolated chunk-local position and performs one nearest
lookup in this map before sampling the block atlas.

Unsigned-short layout (zero is reserved for an unused face-map cell)::

    stored = 1 + tile_index + tile_stride * uv_quarter_turn

The texture stays 256 texels wide so every orientation region remains row
aligned.  Its height is exactly the number of used rows; clamp + nearest
sampling without mipmaps is supported by the project's OpenGL ES 2+ target and
avoids uploading unused padding for every chunk.
"""

from __future__ import annotations

from array import array

from block_types import MAX_ATLAS_TILE_INDEX
from settings import CHUNK_HEIGHT, CHUNK_SIZE_X, CHUNK_SIZE_Z

FACE_MAP_WIDTH = 256

# One cell for every boundary between voxels, including both outer chunk sides.
X_FACE_COUNT = (CHUNK_SIZE_X + 1) * CHUNK_HEIGHT * CHUNK_SIZE_Z
Y_FACE_COUNT = CHUNK_SIZE_X * (CHUNK_HEIGHT + 1) * CHUNK_SIZE_Z
Z_FACE_COUNT = CHUNK_SIZE_X * CHUNK_HEIGHT * (CHUNK_SIZE_Z + 1)

X_FACE_OFFSET = 0
Y_FACE_OFFSET = X_FACE_COUNT
Z_FACE_OFFSET = X_FACE_COUNT + Y_FACE_COUNT
FACE_MAP_USED_CELLS = X_FACE_COUNT + Y_FACE_COUNT + Z_FACE_COUNT

if any(count % FACE_MAP_WIDTH for count in (X_FACE_COUNT, Y_FACE_COUNT, Z_FACE_COUNT)):
    raise RuntimeError("Face-map orientation regions must end on full texture rows")

FACE_MAP_HEIGHT = FACE_MAP_USED_CELLS // FACE_MAP_WIDTH
FACE_MAP_CAPACITY = FACE_MAP_WIDTH * FACE_MAP_HEIGHT

X_FACE_ROWS_PER_PLANE = (CHUNK_HEIGHT * CHUNK_SIZE_Z) // FACE_MAP_WIDTH
Y_FACE_ROWS_PER_PLANE = (CHUNK_SIZE_X * CHUNK_SIZE_Z) // FACE_MAP_WIDTH
Z_FACE_ROWS_PER_PLANE = (CHUNK_HEIGHT * CHUNK_SIZE_X) // FACE_MAP_WIDTH
X_FACE_ROW_OFFSET = X_FACE_OFFSET // FACE_MAP_WIDTH
Y_FACE_ROW_OFFSET = Y_FACE_OFFSET // FACE_MAP_WIDTH
Z_FACE_ROW_OFFSET = Z_FACE_OFFSET // FACE_MAP_WIDTH

# Zero remains the face-map's empty sentinel.  Unsigned-short storage lets the
# atlas grow beyond its original 63 usable tiles without changing the public
# material encoding or the shader's tile/rotation decomposition.
MATERIAL_TILE_STRIDE = MAX_ATLAS_TILE_INDEX + 1
ROTATION_MASK = 0x03
MAX_STORED_MATERIAL = 1 + MAX_ATLAS_TILE_INDEX + ROTATION_MASK * MATERIAL_TILE_STRIDE
FACE_MATERIAL_TYPECODE = "H"
FACE_MATERIAL_MAX = 0xFFFF

if MAX_STORED_MATERIAL > FACE_MATERIAL_MAX:
    raise RuntimeError(
        "Atlas material/rotation encoding exceeds unsigned-short storage"
    )

if FACE_MAP_USED_CELLS > FACE_MAP_CAPACITY:
    raise RuntimeError(
        "Face material map is too small for the configured chunk dimensions"
    )


def new_face_material_buffer() -> array:
    """Return a zeroed unsigned-short face map with the configured extent."""

    return array(FACE_MATERIAL_TYPECODE, [0]) * FACE_MAP_CAPACITY


def encode_face_material(tile_index: int, uv_rotation: int) -> int:
    """Encode one atlas tile and quarter-turn in a non-zero unsigned short."""

    tile = int(tile_index)
    if not 0 <= tile <= MAX_ATLAS_TILE_INDEX:
        raise ValueError(f"Atlas tile {tile} is outside the usable 0..{MAX_ATLAS_TILE_INDEX} range")
    rotation = int(uv_rotation) & ROTATION_MASK
    stored = 1 + tile + rotation * MATERIAL_TILE_STRIDE
    if stored > FACE_MATERIAL_MAX:
        raise ValueError("Encoded face material exceeds unsigned-short storage")
    return stored


def decode_face_material(stored: int) -> tuple[int, int]:
    """Return ``(tile_index, uv_rotation)`` from one stored map texel."""

    value = int(stored)
    if not 1 <= value <= MAX_STORED_MATERIAL:
        raise ValueError(f"Invalid stored face material value: {value}")
    packed = value - 1
    rotation, tile = divmod(packed, MATERIAL_TILE_STRIDE)
    return tile, rotation & ROTATION_MASK


def x_face_index(face_plane: int, y: int, z: int) -> int:
    """Index an X-normal face at plane ``0..CHUNK_SIZE_X``."""

    plane = int(face_plane)
    iy = int(y)
    iz = int(z)
    if not 0 <= plane <= CHUNK_SIZE_X:
        raise IndexError("X face plane outside chunk")
    if not 0 <= iy < CHUNK_HEIGHT or not 0 <= iz < CHUNK_SIZE_Z:
        raise IndexError("X face coordinates outside chunk")
    return X_FACE_OFFSET + ((plane * CHUNK_HEIGHT + iy) * CHUNK_SIZE_Z + iz)


def y_face_index(x: int, face_plane: int, z: int) -> int:
    """Index a Y-normal face at plane ``0..CHUNK_HEIGHT``."""

    ix = int(x)
    plane = int(face_plane)
    iz = int(z)
    if not 0 <= ix < CHUNK_SIZE_X:
        raise IndexError("Y face X coordinate outside chunk")
    if not 0 <= plane <= CHUNK_HEIGHT or not 0 <= iz < CHUNK_SIZE_Z:
        raise IndexError("Y face coordinates outside chunk")
    return Y_FACE_OFFSET + ((plane * CHUNK_SIZE_Z + iz) * CHUNK_SIZE_X + ix)


def z_face_index(x: int, y: int, face_plane: int) -> int:
    """Index a Z-normal face at plane ``0..CHUNK_SIZE_Z``."""

    ix = int(x)
    iy = int(y)
    plane = int(face_plane)
    if not 0 <= ix < CHUNK_SIZE_X or not 0 <= iy < CHUNK_HEIGHT:
        raise IndexError("Z face coordinates outside chunk")
    if not 0 <= plane <= CHUNK_SIZE_Z:
        raise IndexError("Z face plane outside chunk")
    return Z_FACE_OFFSET + ((plane * CHUNK_HEIGHT + iy) * CHUNK_SIZE_X + ix)


def face_map_uv(index: int) -> tuple[float, float]:
    """Return the centre UV for a linear face-map index (mainly for tests)."""

    cell = int(index)
    if not 0 <= cell < FACE_MAP_CAPACITY:
        raise IndexError("Face material map index outside texture")
    x = cell % FACE_MAP_WIDTH
    y = cell // FACE_MAP_WIDTH
    return (x + 0.5) / FACE_MAP_WIDTH, (y + 0.5) / FACE_MAP_HEIGHT
