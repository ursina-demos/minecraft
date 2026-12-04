"""Optional lossy terrain approximation, enabled only with VOXEL_COARSE_LOD.

Normal rendering uses the source chunks at every distance.  This legacy helper
is retained for users who explicitly prefer a smaller coarse terrain mesh.
"""

from __future__ import annotations

from block_types import AIR, FIRE
from chunk import Chunk, local_index
from settings import CHUNK_HEIGHT, CHUNK_SIZE_X, CHUNK_SIZE_Z, LOD_DOWNSAMPLE


def build_lod_chunk(source: Chunk, factor: int = LOD_DOWNSAMPLE) -> Chunk:
    """Return a render-only coarse copy while keeping the world data untouched.

    Each aligned ``factor × factor`` area copies its lower-median source column
    to the whole cell.  The lower median deliberately rejects isolated tree or
    lamp peaks, while forests and large structures still form a recognisable
    silhouette.  Collision and edits continue to use ``source``.
    """

    step = int(factor)
    if step <= 1:
        return source
    if CHUNK_SIZE_X % step or CHUNK_SIZE_Z % step:
        raise ValueError("LOD factor must divide both horizontal chunk dimensions")

    blocks = bytearray(len(source.blocks))
    rotations = bytearray(len(source.rotations))
    for base_x in range(0, CHUNK_SIZE_X, step):
        for base_z in range(0, CHUNK_SIZE_Z, step):
            candidates: list[tuple[int, int, int]] = []
            for local_x in range(base_x, base_x + step):
                for local_z in range(base_z, base_z + step):
                    column = local_x * CHUNK_SIZE_Z + local_z
                    top = int(source.column_tops[column])
                    start = local_index(local_x, 0, local_z)
                    while top > 0 and source.blocks[start + top - 1] in (AIR, FIRE):
                        top -= 1
                    candidates.append((top, local_x, local_z))
            candidates.sort(key=lambda item: (item[0], item[1], item[2]))
            _top, representative_x, representative_z = candidates[(len(candidates) - 1) // 2]
            source_start = local_index(representative_x, 0, representative_z)
            for local_x in range(base_x, base_x + step):
                for local_z in range(base_z, base_z + step):
                    target_start = local_index(local_x, 0, local_z)
                    blocks[target_start:target_start + CHUNK_HEIGHT] = source.blocks[
                        source_start:source_start + CHUNK_HEIGHT
                    ]
                    rotations[target_start:target_start + CHUNK_HEIGHT] = source.rotations[
                        source_start:source_start + CHUNK_HEIGHT
                    ]

    coarse = Chunk(source.chunk_x, source.chunk_z, blocks=blocks, rotations=rotations)
    coarse.revision = source.revision
    coarse.render_requested = source.render_requested
    coarse.dirty = source.dirty
    return coarse
