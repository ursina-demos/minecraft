"""Time-sliceable greedy meshing across textures and UV rotations.

Geometry merging depends only on coplanarity, outward normal and render class.
Atlas tile identity and per-voxel quarter-turn rotation are deliberately *not*
part of the greedy key.  Instead, every original visible voxel face writes one
unsigned short into a compact chunk face-material map.  The shader uses that map
to select and rotate the correct atlas tile inside a large merged rectangle.

This preserves true greedy rectangles even for checkerboards of different block
textures or randomly rotated grass tops, without baking atlas pixels on the CPU.
"""

from __future__ import annotations

from array import array
from collections import defaultdict
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
import math
from typing import Callable, Generator, Iterable

from block_types import (
    AIR,
    BED_HEAD_BLOCK_IDS,
    BLOCK_TYPES,
    FACE_NEG_X,
    FACE_NEG_Y,
    FACE_NEG_Z,
    FACE_POS_X,
    FACE_POS_Y,
    FACE_POS_Z,
    LAVA,
    MISSING_BLOCK,
    OAK_DOOR_TOP,
    OAK_DOOR_TOP_OPEN,
    RENDER_GLASS,
    RENDER_NONE,
    RENDER_OPAQUE,
    RENDER_WATER,
    TILE_BREWING_STAND_BASE,
    TILE_DARK_LOG_SIDE,
    TILE_PLANKS,
    TILE_IRON_BLOCK,
    TILE_GOLD_BLOCK,
    TILE_GLOWSTONE,
    TILE_GRINDSTONE_ROUND,
    TILE_GRINDSTONE_SIDE,
    TILE_PURPUR_BLOCK,
    VILLAGE_WHITE_BED,
    VILLAGE_WHITE_BED_HEAD,
    VILLAGE_YELLOW_BED,
    VILLAGE_YELLOW_BED_HEAD,
    WATER,
    tile_for_world_face,
    uv_rotation_for_world_face,
)
from bed_model import BED_LEG_TILE_SPECS, BED_MATTRESS_BOX
from end_block_models import (
    DIRECTION_OFFSETS, NATIVE_END_SHAPES, block_model_quads, chorus_connections,
)
from end_city_block_models import NATIVE_PURPUR_SHAPES, purpur_model_quads
from end_city_decor_models import NATIVE_CITY_DECOR_SHAPES, end_city_decor_model_quads
from glass_pane_model import pane_connections, pane_model_quads
from chunk import Chunk, ChunkCoord, world_to_chunk
from face_material_map import (
    FACE_MAP_CAPACITY,
    Y_FACE_OFFSET,
    Z_FACE_OFFSET,
    encode_face_material,
    new_face_material_buffer,
    x_face_index,
    y_face_index,
    z_face_index,
)
from settings import (
    CHUNK_HEIGHT,
    CHUNK_SIZE_X,
    CHUNK_SIZE_Z,
    MAX_GREEDY_QUADS_PER_STEP,
)
from water_surface import FluidCorners, fluid_corner_heights

NeighborValue = int | tuple[int, int]
NeighborGetter = Callable[[int, int, int], NeighborValue]
FluidHeightGetter = Callable[[int, int, int, int], float]
DirtyFaceCell = tuple[int, int, int, int]

# Hot-loop lookup tables avoid dataclass/dict access for every mask cell.
_GROUP = [RENDER_NONE] * 256
_OCCLUDES = [False] * 256
for _block_id, _block in BLOCK_TYPES.items():
    if 0 <= _block_id < 256:
        # Sub-voxel/custom models are emitted in a dedicated pass below.  To
        # the greedy cube scanner they behave like non-occluding air, so a
        # neighboring full cube keeps the portions of its face visible through
        # a stair, slab, pane, ladder, door or other cutout/detail model.  Only
        # full voxel cubes may remove an adjacent cube face; this remains true
        # even if a future custom registry entry accidentally sets occludes.
        _GROUP[_block_id] = (
            _block.render_group
            if _block.shape == "cube" and _block.render_group != RENDER_GLASS
            else RENDER_NONE
        )
        _OCCLUDES[_block_id] = _block.full_face_occluder
# Water and lava have their own level-aware non-greedy pass below.  Treating
# them as empty during the cube scan both suppresses full-height liquid cubes
# and preserves the complete face of a solid block bordering either liquid.
for _fluid_id in (WATER, LAVA):
    _GROUP[_fluid_id] = RENDER_NONE
_OCCLUDES[MISSING_BLOCK] = True
_GLASS_CUBES = frozenset(
    block_id for block_id, block in BLOCK_TYPES.items()
    if block.shape == "cube" and block.render_group == RENDER_GLASS
)


def _uses_native_purpur_model(block) -> bool:
    return (block.shape in NATIVE_PURPUR_SHAPES
            and all(tile == TILE_PURPUR_BLOCK for tile in block.tiles))


def _uses_native_model(block) -> bool:
    return (block.shape in NATIVE_END_SHAPES or block.shape == "pane"
            or block.shape in NATIVE_CITY_DECOR_SHAPES
            or _uses_native_purpur_model(block))

# A stored material value is already in the exact format consumed by the GPU
# map.  Precomputation keeps the scan loops cheap.
_MATERIAL = [[[0] * 6 for _ in range(4)] for _ in range(256)]
for _block_id, _block in BLOCK_TYPES.items():
    if not 0 <= _block_id < 256:
        continue
    for _yaw in range(4):
        for _face in range(6):
            _MATERIAL[_block_id][_yaw][_face] = encode_face_material(
                tile_for_world_face(_block_id, _face, _yaw),
                uv_rotation_for_world_face(_block_id, _face, _yaw),
            )

_POS_FACE = (FACE_POS_X, FACE_POS_Y, FACE_POS_Z)
_NEG_FACE = (FACE_NEG_X, FACE_NEG_Y, FACE_NEG_Z)
_MATERIAL_PACKED_MASK = 0xFFFF
_VERTEX_FLOATS = 6  # interleaved position.xyz + normal.xyz
_VERTICES_PER_QUAD = 4
_INDICES_PER_QUAD = 6
_NORMAL_MATERIAL_SCALE = 2048.0
_NORMAL_UV_MIRROR_BIAS = 0.25

# Geometry is expressed directly in local block units. Shaped blocks turn with
# the saved yaw, so the ladder and wall fixtures attach to the same wall.
_STEP_BASE = (0, 0, 0, 1, .5, 1)
_DOOR_PANEL = ((0, 0, 0, 1, 1, .14),)
_FENCE = ((.40, 0, .40, .60, .85, .60), (.35, .85, .35, .65, .96, .65))
_WALL = ((.25, 0, .24, .75, .85, .76), (.20, .85, .19, .80, 1, .81))
_SHAPE_BOXES = {
    "slab_bottom": (_STEP_BASE,),
    "stairs_bottom": (_STEP_BASE, (0, .5, .5, 1, 1, 1)),
    "stairs_top": ((0, .5, 0, 1, 1, 1), (0, 0, .5, 1, .5, 1)),
    "stairs_outer_left": (_STEP_BASE, (0, .5, .5, .5, 1, 1)),
    "stairs_outer_right": (_STEP_BASE, (.5, .5, .5, 1, 1, 1)),
    "door": _DOOR_PANEL,
    "door_open": _DOOR_PANEL,
    "fence_post": _FENCE,
    "fence_end": _FENCE + ((.46, .42, .60, .54, .69, 1),),
    "fence_straight": _FENCE + ((.46, .42, 0, .54, .69, 1),),
    "wall_post": _WALL,
    "wall_end": _WALL + ((.34, 0, .76, .66, .72, 1),),
    "torch": ((.46, 0, .46, .54, .49, .54), (.39, .49, .39, .61, .65, .61)),
    "wall_torch": ((.42, .31, 0, .58, .42, .26), (.39, .42, .13, .61, .59, .35)),
    "lantern": (
        (.32, 0, .32, .68, .10, .68), (.38, .10, .38, .62, .43, .62),
        (.31, .43, .31, .69, .50, .69), (.45, .50, .45, .55, .59, .55),
    ),
    "pressure_plate": ((.11, 0, .16, .89, .04, .84),),
    "iron_bars": (
        *((x, 0, .47, x+.065, 1, .53) for x in (.17, .50, .80)),
        (0, .45, .43, 1, .54, .57),
    ),
    "grindstone": (
        (.16, 0, .22, .84, .12, .78), (.23, .12, .33, .34, .70, .67),
        (.66, .12, .33, .77, .70, .67), (.34, .39, .22, .66, .76, .78),
        (.34, .76, .33, .66, .88, .67),
    ),
    "lectern": (
        (.20, 0, .25, .80, .10, .75), (.24, .10, .38, .36, .69, .62),
        (.64, .10, .38, .76, .69, .62), (.08, .69, .12, .92, .78, .88),
        (.08, .78, .77, .92, .84, .88),
    ),
    "brewing_stand": (
        (.12, 0, .32, .88, .12, .68), (.44, .12, .42, .56, .78, .58),
        (.20, .59, .46, .80, .66, .54), (.19, .22, .38, .32, .59, .62),
        (.68, .22, .38, .81, .59, .62),
    ),
    "skull": ((.23, .18, .27, .77, .53, .73), (.31, 0, .31, .69, .18, .64)),
    "cactus": ((.21, 0, .26, .79, 1, .74), (.28, .04, .20, .39, .93, .26),
               (.62, .15, .74, .73, .98, .80)),
    "ladder": ((.16, 0, .01, .25, 1, .11), (.75, 0, .01, .84, 1, .11),
               *((.25, y, .05, .75, y+.075, .14) for y in (.11, .38, .65, .92))),
    "rail": (
        *((.08, .006, z, .92, .055, z+.09) for z in (.12, .46, .79)),
        (.18, .055, 0, .26, .11, 1), (.74, .055, 0, .82, .11, 1),
    ),
}

# Optional coatings for the separate pieces of a model. Other shapes use
# the block registry's oriented material for each face.
_COMPONENT_TILES = {
    "grindstone": (TILE_DARK_LOG_SIDE, TILE_PLANKS, TILE_PLANKS,
                   TILE_GRINDSTONE_SIDE, TILE_GRINDSTONE_ROUND),
    "brewing_stand": (TILE_BREWING_STAND_BASE, TILE_IRON_BLOCK, TILE_IRON_BLOCK,
                      TILE_GOLD_BLOCK, TILE_GOLD_BLOCK),
    "rail": (TILE_DARK_LOG_SIDE,) * 3 + (TILE_IRON_BLOCK,) * 2,
    "iron_bars": (TILE_IRON_BLOCK,) * 4,
    "ladder": (TILE_PLANKS,) * 6,
    "torch": (TILE_PLANKS, TILE_GLOWSTONE),
    "wall_torch": (TILE_DARK_LOG_SIDE, TILE_GLOWSTONE),
    "lantern": (TILE_DARK_LOG_SIDE, TILE_GLOWSTONE, TILE_DARK_LOG_SIDE, TILE_IRON_BLOCK),
}

_MODEL_FACE_IDS = {
    "west": FACE_NEG_X, "east": FACE_POS_X,
    "down": FACE_NEG_Y, "up": FACE_POS_Y,
    "north": FACE_NEG_Z, "south": FACE_POS_Z,
}

def _float_buffer() -> array:
    return array("f")


def _index_buffer() -> array:
    return array("I")


# Visibility depends only on the two block IDs.  Code layout is deliberately
# geometry_key + 1, where geometry_key is (positive normal, water class):
#   1 = B opaque/-normal, 2 = A opaque/+normal,
#   3 = B water/-normal,  4 = A water/+normal.
# A 64-KiB byte LUT replaces repeated branch/dictionary work for every scanned
# voxel interface.  Rotation is read only for the rare face that is visible.
_FACE_GEOMETRY = bytearray(256 * 256)
for _a_block in range(256):
    _a_group = _GROUP[_a_block]
    _a_occludes = _OCCLUDES[_a_block]
    _row = _a_block << 8
    for _b_block in range(256):
        _b_group = _GROUP[_b_block]
        if _a_group == RENDER_OPAQUE and not _OCCLUDES[_b_block]:
            _FACE_GEOMETRY[_row | _b_block] = 2
        elif _b_group == RENDER_OPAQUE and not _a_occludes:
            _FACE_GEOMETRY[_row | _b_block] = 1
        elif (
            _a_group == RENDER_WATER
            and _b_group == RENDER_NONE
            and not _OCCLUDES[_b_block]
        ):
            _FACE_GEOMETRY[_row | _b_block] = 4
        elif (
            _b_group == RENDER_WATER
            and _a_group == RENDER_NONE
            and not _a_occludes
        ):
            _FACE_GEOMETRY[_row | _b_block] = 3


@dataclass(slots=True)
class MeshBuffers:
    # Packed data goes straight through Ursina's vertex_buffer fast path.  The
    # previous tuple lists were flattened and copied several times by Mesh(),
    # causing large final-upload spikes and roughly 8x higher Python RAM use.
    vertex_buffer: array = field(default_factory=_float_buffer)
    triangles: array = field(default_factory=_index_buffer)
    quad_count: int = 0
    vertex_stride: int = _VERTEX_FLOATS

    @property
    def vertex_format(self) -> str:
        return "p3f,n3f,t2f" if self.vertex_stride == 8 else "p3f,n3f"

    def _enable_explicit_uvs(self) -> None:
        """Add UVs only to chunks containing a native block-model face.

        Ordinary terrain retains its compact six-float representation.  A
        zero UV marks existing projected faces; native U is stored as U+2 so
        the shader also recognizes absent UV attributes on ordinary meshes.
        """
        if self.vertex_stride == 8:
            return
        expanded = _float_buffer()
        for offset in range(0, len(self.vertex_buffer), _VERTEX_FLOATS):
            expanded.extend(self.vertex_buffer[offset:offset + _VERTEX_FLOATS])
            expanded.extend((0.0, 0.0))
        self.vertex_buffer = expanded
        self.vertex_stride = 8

    def uv_at(self, index: int) -> tuple[float, float] | None:
        if self.vertex_stride != 8:
            return None
        offset = int(index) * self.vertex_stride + 6
        u, v = self.vertex_buffer[offset:offset + 2]
        return (u - 2.0, v) if u >= 1.5 else None

    @property
    def triangle_count(self) -> int:
        return self.quad_count * 2

    @property
    def vertex_count(self) -> int:
        return len(self.vertex_buffer) // self.vertex_stride

    @property
    def has_geometry(self) -> bool:
        return self.quad_count > 0

    def vertex_at(self, index: int) -> tuple[float, float, float]:
        offset = int(index) * self.vertex_stride
        return tuple(self.vertex_buffer[offset : offset + 3])  # type: ignore[return-value]

    def normal_at(self, index: int) -> tuple[float, float, float]:
        offset = int(index) * self.vertex_stride + 3
        return tuple(self.vertex_buffer[offset : offset + 3])  # type: ignore[return-value]

    def pop_quad_batch(self, max_quads: int) -> MeshBuffers:
        """Remove and return a local-indexed batch from the buffer tail."""

        limit = int(max_quads)
        if limit < 1:
            raise ValueError("max_quads must be positive")
        take = min(limit, self.quad_count)
        if take == 0:
            return MeshBuffers(vertex_stride=self.vertex_stride)

        first_quad = self.quad_count - take
        first_vertex = first_quad * _VERTICES_PER_QUAD
        first_float = first_vertex * self.vertex_stride
        first_index = first_quad * _INDICES_PER_QUAD
        batch = MeshBuffers(
            vertex_buffer=self.vertex_buffer[first_float:],
            triangles=array(
                "I",
                (
                    index - first_vertex
                    for index in self.triangles[first_index:]
                ),
            ),
            quad_count=take,
            vertex_stride=self.vertex_stride,
        )
        del self.vertex_buffer[first_float:]
        del self.triangles[first_index:]
        self.quad_count = first_quad
        return batch

    def add_quad(
        self,
        *,
        face_plane: float,
        axis: int,
        u: float,
        v: float,
        width: float,
        height: float,
        normal_sign: int,
        material_override: int = 0,
        mirror_u: bool = False,
    ) -> None:
        plane = float(face_plane)
        u0, v0 = float(u), float(v)
        u1, v1 = u0 + float(width), v0 + float(height)
        sign = int(normal_sign)
        stored_material = int(material_override)
        if stored_material < 0:
            raise ValueError("Material override cannot be negative")
        if mirror_u and stored_material == 0:
            raise ValueError("Mirrored UVs require a material override")
        packed_material = stored_material + (
            _NORMAL_UV_MIRROR_BIAS if mirror_u else 0.0
        )
        normal_magnitude = (
            2.0 + packed_material / _NORMAL_MATERIAL_SCALE
            if stored_material
            else 1.0
        )
        if axis == 0:
            positions = (
                (plane, v0, u0),
                (plane, v0, u1),
                (plane, v1, u1),
                (plane, v1, u0),
            )
            normal = (sign * normal_magnitude, 0, 0)
            base_cross_sign = -1
        elif axis == 1:
            positions = (
                (u0, plane, v0),
                (u1, plane, v0),
                (u1, plane, v1),
                (u0, plane, v1),
            )
            normal = (0, sign * normal_magnitude, 0)
            base_cross_sign = -1
        elif axis == 2:
            positions = (
                (u0, v0, plane),
                (u1, v0, plane),
                (u1, v1, plane),
                (u0, v1, plane),
            )
            normal = (0, 0, sign * normal_magnitude)
            base_cross_sign = 1
        else:
            raise ValueError(f"Invalid face axis: {axis}")

        start = self.vertex_count
        nx, ny, nz = normal
        p0, p1, p2, p3 = positions
        if self.vertex_stride == 8:
            for position in positions:
                self.vertex_buffer.extend((*position, nx, ny, nz, 0.0, 0.0))
        else:
            self.vertex_buffer.extend(
                (*p0, nx, ny, nz, *p1, nx, ny, nz,
                 *p2, nx, ny, nz, *p3, nx, ny, nz)
            )
        # Ursina configures Panda3D as ``y-up-left``.  That coordinate system is
        # left-handed, so visible front-face winding is opposite the ordinary
        # right-handed cross product used below for explicit normals.
        reverse = sign == base_cross_sign
        if reverse:
            self.triangles.extend(
                (start, start + 2, start + 1, start, start + 3, start + 2)
            )
        else:
            self.triangles.extend(
                (start, start + 1, start + 2, start, start + 2, start + 3)
            )

        self.quad_count += 1

    def add_oriented_quad(
        self,
        positions: tuple[
            tuple[float, float, float],
            tuple[float, float, float],
            tuple[float, float, float],
            tuple[float, float, float],
        ],
        normal: tuple[float, float, float],
        *,
        material_override: int = 0,
        mirror_u: bool = False,
        uvs: tuple[tuple[float, float], ...] | None = None,
    ) -> None:
        """Append one planar quad whose normal need not be axis-aligned.

        As with :meth:`add_quad`, a non-zero material is packed into the
        normal's magnitude.  The shader restores a unit normal before lighting
        and uses the face-material map only as this quad's visibility gate.
        """

        if uvs is not None:
            if len(uvs) != 4:
                raise ValueError("A model quad requires four UV pairs")
            self._enable_explicit_uvs()
        start = self.vertex_count
        nx, ny, nz = (float(component) for component in normal)
        source_length = math.sqrt(nx * nx + ny * ny + nz * nz)
        if source_length <= 1.0e-10:
            raise ValueError("Oriented quad normal cannot be zero")
        nx, ny, nz = nx / source_length, ny / source_length, nz / source_length
        stored_material = int(material_override)
        if stored_material < 0:
            raise ValueError("Material override cannot be negative")
        if mirror_u and stored_material == 0:
            raise ValueError("Mirrored UVs require a material override")
        packed_material = stored_material + (
            _NORMAL_UV_MIRROR_BIAS if mirror_u else 0.0
        )
        normal_magnitude = (
            2.0 + packed_material / _NORMAL_MATERIAL_SCALE
            if stored_material
            else 1.0
        )
        stored_normal = (
            nx * normal_magnitude,
            ny * normal_magnitude,
            nz * normal_magnitude,
        )
        for vertex, (px, py, pz) in enumerate(positions):
            self.vertex_buffer.extend((px, py, pz, *stored_normal))
            if self.vertex_stride == 8:
                self.vertex_buffer.extend(
                    (2.0 + uvs[vertex][0], uvs[vertex][1])
                    if uvs is not None else (0.0, 0.0)
                )

        p0, p1, p2, _p3 = positions
        edge_1 = tuple(p1[index] - p0[index] for index in range(3))
        edge_2 = tuple(p2[index] - p0[index] for index in range(3))
        cross = (
            edge_1[1] * edge_2[2] - edge_1[2] * edge_2[1],
            edge_1[2] * edge_2[0] - edge_1[0] * edge_2[2],
            edge_1[0] * edge_2[1] - edge_1[1] * edge_2[0],
        )
        cross_dot_normal = cross[0] * nx + cross[1] * ny + cross[2] * nz
        if abs(cross_dot_normal) < 1.0e-10:
            raise ValueError("Oriented quad is degenerate")

        # Panda's y-up-left convention expects the right-handed triangle
        # cross-product to point opposite the explicit outward normal.
        if cross_dot_normal > 0.0:
            self.triangles.extend(
                (start, start + 2, start + 1, start, start + 3, start + 2)
            )
        else:
            self.triangles.extend(
                (start, start + 1, start + 2, start, start + 2, start + 3)
            )
        self.quad_count += 1


def _rotate_shape_box(
    box: tuple[float, float, float, float, float, float],
    yaw: int,
) -> tuple[float, float, float, float, float, float]:
    x0, y0, z0, x1, y1, z1 = box
    rotation = int(yaw) & 3

    def rotate_xz(x: float, z: float) -> tuple[float, float]:
        if rotation == 1:
            return z, 1.0 - x
        if rotation == 2:
            return 1.0 - x, 1.0 - z
        if rotation == 3:
            return 1.0 - z, x
        return x, z

    corners = (
        rotate_xz(x0, z0),
        rotate_xz(x0, z1),
        rotate_xz(x1, z0),
        rotate_xz(x1, z1),
    )
    xs = tuple(point[0] for point in corners)
    zs = tuple(point[1] for point in corners)
    return min(xs), y0, min(zs), max(xs), y1, max(zs)


def _rotate_shape_face(face: int, yaw: int) -> int:
    """Rotate one model-local face into the same yaw frame as its box."""

    selected = int(face)
    if selected in (FACE_NEG_Y, FACE_POS_Y):
        return selected
    normal_x, normal_z = {
        FACE_NEG_X: (-1, 0),
        FACE_POS_X: (1, 0),
        FACE_NEG_Z: (0, -1),
        FACE_POS_Z: (0, 1),
    }[selected]
    rotation = int(yaw) & 3
    if rotation == 1:
        world_x, world_z = normal_z, -normal_x
    elif rotation == 2:
        world_x, world_z = -normal_x, -normal_z
    elif rotation == 3:
        world_x, world_z = -normal_z, normal_x
    else:
        world_x, world_z = normal_x, normal_z
    return {
        (-1, 0): FACE_NEG_X,
        (1, 0): FACE_POS_X,
        (0, -1): FACE_NEG_Z,
        (0, 1): FACE_POS_Z,
    }[(world_x, world_z)]


def _set_custom_face_gate(
    face_materials: array,
    map_index: int,
    material: int,
) -> None:
    """Make a custom quad maskable without stealing a cube's map material."""

    if face_materials[map_index] == 0:
        face_materials[map_index] = int(material) & _MATERIAL_PACKED_MASK


def _custom_face_map_plane(axis: int, plane: float, normal_sign: int) -> int:
    """Match the atlas shader's boundary lookup for fractional model faces.

    Upward horizontal faces use the upper voxel boundary and downward faces
    the lower one. Rounding a 1/16-high pressure-plate top to the nearest
    boundary registers the bottom gate, so GLSL discards the entire tabletop.
    X/Z planes retain their existing nearest-boundary addressing.
    """

    if axis == 1:
        return (
            math.ceil(float(plane) - 0.00001)
            if normal_sign > 0
            else math.floor(float(plane) + 0.00001)
        )
    return math.floor(float(plane) + 0.5)


def _oriented_face_gate_indices(
    positions: tuple[
        tuple[float, float, float],
        tuple[float, float, float],
        tuple[float, float, float],
        tuple[float, float, float],
    ],
    normal: tuple[float, float, float],
) -> tuple[int, ...]:
    """Return every face-map cell the shader can address across one quad.

    A tilted wall torch can cross a voxel-cell edge.  Registering only its
    centre cell makes the face-map visibility lookup discard the overhanging
    fragments.  The GLSL addressing functions are monotone on each projected
    coordinate, so conservative integer spans cover the whole quad; callers
    still preserve any material already owned by neighboring cube geometry.
    """

    coordinates = tuple(
        tuple(position[axis] for position in positions) for axis in range(3)
    )

    def span(transformed_minimum: int, transformed_maximum: int) -> range:
        return range(
            min(transformed_minimum, transformed_maximum),
            max(transformed_minimum, transformed_maximum) + 1,
        )

    def cell_span(axis: int) -> range:
        values = coordinates[axis]
        maximum = (CHUNK_SIZE_X, CHUNK_HEIGHT, CHUNK_SIZE_Z)[axis] - 1
        return span(
            max(0, min(maximum, math.floor(min(values) + 0.00001))),
            max(0, min(maximum, math.floor(max(values) + 0.00001))),
        )

    dominant_axis = max(range(3), key=lambda axis: abs(normal[axis]))
    indices: set[int] = set()
    if dominant_axis == 0:
        planes = span(
            max(0, min(CHUNK_SIZE_X, math.floor(min(coordinates[0]) + 0.5))),
            max(0, min(CHUNK_SIZE_X, math.floor(max(coordinates[0]) + 0.5))),
        )
        for plane in planes:
            for cell_y in cell_span(1):
                for cell_z in cell_span(2):
                    if (
                        0 <= plane <= CHUNK_SIZE_X
                        and 0 <= cell_y < CHUNK_HEIGHT
                        and 0 <= cell_z < CHUNK_SIZE_Z
                    ):
                        indices.add(x_face_index(plane, cell_y, cell_z))
    elif dominant_axis == 1:
        y_values = coordinates[1]
        plane_for = (
            (lambda value: math.ceil(value - 0.00001))
            if normal[1] > 0.0
            else (lambda value: math.floor(value + 0.00001))
        )
        planes = span(max(0, min(CHUNK_HEIGHT, plane_for(min(y_values)))),
                      max(0, min(CHUNK_HEIGHT, plane_for(max(y_values)))))
        for plane in planes:
            for cell_x in cell_span(0):
                for cell_z in cell_span(2):
                    if (
                        0 <= plane <= CHUNK_HEIGHT
                        and 0 <= cell_x < CHUNK_SIZE_X
                        and 0 <= cell_z < CHUNK_SIZE_Z
                    ):
                        indices.add(y_face_index(cell_x, plane, cell_z))
    else:
        planes = span(
            max(0, min(CHUNK_SIZE_Z, math.floor(min(coordinates[2]) + 0.5))),
            max(0, min(CHUNK_SIZE_Z, math.floor(max(coordinates[2]) + 0.5))),
        )
        for plane in planes:
            for cell_x in cell_span(0):
                for cell_y in cell_span(1):
                    if (
                        0 <= plane <= CHUNK_SIZE_Z
                        and 0 <= cell_x < CHUNK_SIZE_X
                        and 0 <= cell_y < CHUNK_HEIGHT
                    ):
                        indices.add(z_face_index(cell_x, cell_y, plane))
    return tuple(sorted(indices))


def _projected_model_uv(local_face: int, rotation: int) -> tuple[int, bool]:
    """Undo model yaw in the shader's axis-dependent world projection."""

    if local_face in (FACE_NEG_Y, FACE_POS_Y):
        return (-rotation) & 3, False
    if local_face in (FACE_NEG_X, FACE_POS_X):
        return 0, rotation in (2, 3)
    return 0, rotation in (1, 2)


def _emit_bed_shape(
    output: dict[int, MeshBuffers],
    face_materials: array,
    *,
    block_id: int,
    yaw: int,
    local_x: int,
    y: int,
    local_z: int,
) -> None:
    """Mesh one half of the cot and leave its interior seam open."""

    block = BLOCK_TYPES[block_id]
    part = "head" if block_id in BED_HEAD_BLOCK_IDS else "foot"
    colour = (
        "white" if block_id in (VILLAGE_WHITE_BED, VILLAGE_WHITE_BED_HEAD)
        else "yellow" if block_id in (VILLAGE_YELLOW_BED, VILLAGE_YELLOW_BED_HEAD)
        else "red"
    )
    rotation = (int(yaw) + 2) & 3
    buffers = output.setdefault(RENDER_OPAQUE, MeshBuffers())

    # Bed registry side slots are stored in east/west order.
    source_tiles = {
        FACE_NEG_X: block.tiles[FACE_POS_X],
        FACE_POS_X: block.tiles[FACE_NEG_X],
        FACE_NEG_Y: block.tiles[FACE_NEG_Y],
        FACE_POS_Y: block.tiles[FACE_POS_Y],
        FACE_NEG_Z: block.tiles[FACE_NEG_Z],
        FACE_POS_Z: block.tiles[FACE_POS_Z],
    }
    mattress_faces = (
        FACE_NEG_Y, FACE_POS_Y, FACE_NEG_X, FACE_POS_X,
        FACE_NEG_Z if part == "head" else FACE_POS_Z,
    )
    elements = []
    for face in mattress_faces:
        uv_rotation, mirror_u = _projected_model_uv(face, rotation)
        if face == FACE_POS_Y:
            # Keep the pillow at the outer end of the head panel.
            uv_rotation, mirror_u = (rotation + 2) & 3, True
        elif face in (FACE_POS_X, FACE_NEG_Z):
            mirror_u = not mirror_u
        elements.append((BED_MATTRESS_BOX, face, source_tiles[face],
                         uv_rotation, mirror_u))
    for spec in BED_LEG_TILE_SPECS:
        if spec["colour"] != colour or spec["part"] != part:
            continue
        face = _MODEL_FACE_IDS[str(spec["face"])]
        uv_rotation, mirror_u = _projected_model_uv(face, rotation)
        elements.append((spec["box"], face, int(spec["tile_index"]),
                         uv_rotation, mirror_u))

    for pixel_box, local_face, tile, uv_rotation, mirror_u in elements:
        raw_box = tuple(float(value) / 16.0 for value in pixel_box)
        bx0, by0, bz0, bx1, by1, bz1 = _rotate_shape_box(raw_box, rotation)
        x0, x1 = local_x + bx0, local_x + bx1
        y0, y1 = y + by0, y + by1
        z0, z1 = local_z + bz0, local_z + bz1
        world_face = _rotate_shape_face(local_face, rotation)
        face_geometry = {
            FACE_NEG_X: (0, x0, z0, y0, z1-z0, y1-y0, -1),
            FACE_POS_X: (0, x1, z0, y0, z1-z0, y1-y0, 1),
            FACE_NEG_Y: (1, y0, x0, z0, x1-x0, z1-z0, -1),
            FACE_POS_Y: (1, y1, x0, z0, x1-x0, z1-z0, 1),
            FACE_NEG_Z: (2, z0, x0, y0, x1-x0, y1-y0, -1),
            FACE_POS_Z: (2, z1, x0, y0, x1-x0, y1-y0, 1),
        }
        axis, plane, u, v, width, height, sign = face_geometry[world_face]
        map_plane = _custom_face_map_plane(axis, plane, sign)
        if axis == 0:
            map_index = x_face_index(map_plane, y, local_z)
        elif axis == 1:
            map_index = y_face_index(local_x, map_plane, local_z)
        else:
            map_index = z_face_index(local_x, y, map_plane)
        material = encode_face_material(tile, uv_rotation)
        _set_custom_face_gate(face_materials, map_index, material)
        buffers.add_quad(
            face_plane=plane, axis=axis, u=u, v=v, width=width,
            height=height, normal_sign=sign, material_override=material,
            mirror_u=mirror_u,
        )


def _emit_cross_shape(
    output: dict[int, MeshBuffers],
    face_materials: array,
    *,
    block_id: int,
    local_x: int,
    y: int,
    local_z: int,
) -> None:
    """Three two-sided petals present the cutout from every camera angle."""
    buffers = output.setdefault(RENDER_OPAQUE, MeshBuffers())
    material = encode_face_material(BLOCK_TYPES[block_id].tiles[FACE_POS_Y], 0)
    uvs = ((0., 0.), (1., 0.), (1., 1.), (0., 1.))
    for petal in range(3):
        angle = math.radians(15 + petal * 60)
        dx, dz = .45 * math.cos(angle), .45 * math.sin(angle)
        left = (local_x + .5 - dx, local_z + .5 - dz)
        right = (local_x + .5 + dx, local_z + .5 + dz)
        positions = ((left[0], y, left[1]), (right[0], y, right[1]),
                     (right[0], y + .95, right[1]), (left[0], y + .95, left[1]))
        for side in (-1, 1):
            normal = (side * math.sin(angle), 0., -side * math.cos(angle))
            for index in _oriented_face_gate_indices(positions, normal):
                _set_custom_face_gate(face_materials, index, material)
            buffers.add_oriented_quad(positions, normal, material_override=material, uvs=uvs)


def _emit_native_end_shape(
    output: dict[int, MeshBuffers],
    face_materials: array,
    *,
    block_id: int,
    yaw: int,
    local_x: int,
    y: int,
    local_z: int,
    neighbors: Mapping[str, int] | None = None,
    variant_seed: int = 0,
) -> None:
    """Append procedural model faces with independent per-vertex UVs."""
    from block_types import TILE_NAMES

    neighbors = neighbors or {}
    block = BLOCK_TYPES[block_id]
    shape = block.shape
    connections = chorus_connections(neighbors) if shape == "chorus_plant" else frozenset()
    buffers = output.setdefault(block.render_group, MeshBuffers())
    if shape == "pane":
        quads = pane_model_quads(pane_connections(neighbors))
    elif _uses_native_purpur_model(block):
        quads = purpur_model_quads(shape, int(yaw) & 3)
    elif shape in NATIVE_CITY_DECOR_SHAPES:
        quads = end_city_decor_model_quads(shape, int(yaw) & 3)
    else:
        quads = block_model_quads(shape, int(yaw) & 3, connections, variant_seed)
    for quad in quads:
        if quad.cullface:
            neighbor_id = neighbors.get(quad.cullface, AIR)
            neighbor = BLOCK_TYPES.get(neighbor_id)
            if _OCCLUDES[neighbor_id] or (
                shape == "pane" and neighbor is not None and neighbor.shape == "pane"
            ):
                # The thin edge caps shared by connected panes are internal.
                # Keep the broad glass faces and the cubes behind their holes.
                continue
        positions = tuple((local_x + px, y + py, local_z + pz)
                          for px, py, pz in quad.positions)
        tile = (
            BLOCK_TYPES[block_id].tiles[
                FACE_POS_Z if quad.texture == "glass" else FACE_POS_Y
            ] if shape == "pane" else TILE_NAMES.index(quad.texture)
        )
        material = encode_face_material(tile, 0)
        for map_index in _oriented_face_gate_indices(positions, quad.normal):
            _set_custom_face_gate(face_materials, map_index, material)
        buffers.add_oriented_quad(positions, quad.normal,
                                  material_override=material, uvs=quad.uvs)


def _emit_custom_shape(
    output: dict[int, MeshBuffers],
    face_materials: array,
    *,
    block_id: int,
    yaw: int,
    local_x: int,
    y: int,
    local_z: int,
    render_bottom: bool = True,
    render_top: bool = True,
    native_neighbors: Mapping[str, int] | None = None,
    native_variant_seed: int = 0,
) -> None:
    block = BLOCK_TYPES[block_id]
    if _uses_native_model(block):
        _emit_native_end_shape(
            output, face_materials, block_id=block_id, yaw=yaw,
            local_x=local_x, y=y, local_z=local_z,
            neighbors=native_neighbors, variant_seed=native_variant_seed,
        )
        return
    if block.shape == "cross":
        _emit_cross_shape(
            output, face_materials, block_id=block_id,
            local_x=local_x, y=y, local_z=local_z,
        )
        return
    if block.shape == "bed":
        _emit_bed_shape(
            output, face_materials, block_id=block_id, yaw=yaw,
            local_x=local_x, y=y, local_z=local_z,
        )
        return

    boxes = _SHAPE_BOXES.get(block.shape)
    if not boxes:
        return

    buffers = output.get(RENDER_OPAQUE)
    if buffers is None:
        buffers = MeshBuffers()
        output[RENDER_OPAQUE] = buffers

    # Door openness is persisted in the block ID, not in the two-bit yaw.  A
    # +1 box rotation is the mesher equivalent of DoorAnimationState's -90
    # degree left-hinge swing in Ursina's coordinate convention.  It places
    # the open slab on the correct cell edge for every saved facing.
    rotation = (
        (int(yaw) + 1) & 3
        if block.shape == "door_open"
        else int(yaw) & 3
    )
    for box_index, raw_box in enumerate(boxes):
        bx0, by0, bz0, bx1, by1, bz1 = _rotate_shape_box(raw_box, rotation)
        x0, x1 = local_x + bx0, local_x + bx1
        y0, y1 = y + by0, y + by1
        z0, z1 = local_z + bz0, local_z + bz1

        faces = (
            (0, x0, z0, y0, z1 - z0, y1 - y0, -1, FACE_NEG_X),
            (0, x1, z0, y0, z1 - z0, y1 - y0, 1, FACE_POS_X),
            (1, y0, x0, z0, x1 - x0, z1 - z0, -1, FACE_NEG_Y),
            (1, y1, x0, z0, x1 - x0, z1 - z0, 1, FACE_POS_Y),
            (2, z0, x0, y0, x1 - x0, y1 - y0, -1, FACE_NEG_Z),
            (2, z1, x0, y0, x1 - x0, y1 - y0, 1, FACE_POS_Z),
        )
        if block.shape in ("door", "door_open"):
            # A door is stored as two independently textured voxel halves.  Box
            # caps must not paint the floor or double the shared seam.  Only the
            # upper half owns the physical panel's single exterior top cap.
            upper_half = block_id in (OAK_DOOR_TOP, OAK_DOOR_TOP_OPEN)
            faces = tuple(
                entry
                for entry in faces
                if entry[0] != 1
                or (upper_half and entry[-1] == FACE_POS_Y)
            )

        coatings = _COMPONENT_TILES.get(block.shape)
        for axis, plane, u, v, width, height, sign, face in faces:
            # Custom elements can overlap the same boundary-map texel and can
            # also share it with an ordinary neighboring cube.  Every custom
            # quad therefore carries its own material in the normal magnitude;
            # the shared map cell is only a maskable visibility gate and never
            # replaces an already registered cube material.
            if axis == 1 and ((sign < 0 and by0 == 0 and not render_bottom)
                            or (sign > 0 and by1 == 1 and not render_top)):
                continue
            face_plane = _custom_face_map_plane(axis, plane, sign)
            if axis == 0:
                map_index = x_face_index(face_plane, y, local_z)
            elif axis == 1:
                map_index = y_face_index(local_x, face_plane, local_z)
            else:
                map_index = z_face_index(local_x, y, face_plane)
            material = _MATERIAL[block_id][rotation][face]
            if coatings:
                material = encode_face_material(
                    coatings[box_index], uv_rotation_for_world_face(block_id, face, rotation),
                )
            _set_custom_face_gate(face_materials, map_index, material)
            buffers.add_quad(
                face_plane=plane,
                axis=axis,
                u=u,
                v=v,
                width=width,
                height=height,
                normal_sign=sign,
                material_override=material,
            )


@dataclass(slots=True)
class ChunkMesh(Mapping[int, MeshBuffers]):
    """Grouped geometry plus 16-bit metadata for every possible voxel face.

    The mapping methods intentionally preserve the old dict-like mesher API, so
    existing code can still use ``mesh[RENDER_OPAQUE]`` and ``mesh.values()``.
    """

    groups: dict[int, MeshBuffers]
    face_materials: array

    def __post_init__(self) -> None:
        if len(self.face_materials) != FACE_MAP_CAPACITY:
            raise ValueError("Face material map has an invalid texel count")

    def __getitem__(self, key: int) -> MeshBuffers:
        return self.groups[key]

    def __iter__(self) -> Iterator[int]:
        return iter(self.groups)

    def __len__(self) -> int:
        return len(self.groups)


# Descriptor layout after subtracting one:
# bits 0..15: non-zero unsigned-short material payload minus one
# bit 16: positive-normal flag
# bit 17: water render-class flag
# Zero itself remains the empty-mask sentinel.
def _pack_face_descriptor(
    block_id: int,
    rotation: int,
    face: int,
    normal_sign: int,
) -> int:
    yaw = int(rotation) & 3
    material_packed = _MATERIAL[block_id][yaw][face] - 1
    positive = 1 if normal_sign > 0 else 0
    water = 1 if _GROUP[block_id] == RENDER_WATER else 0
    packed = material_packed | (positive << 16) | (water << 17)
    return packed + 1


def _stored_material(descriptor: int) -> int:
    return 1 + ((int(descriptor) - 1) & _MATERIAL_PACKED_MASK)


def _visible_face_descriptor(
    a_block: int,
    a_rotation: int,
    b_block: int,
    b_rotation: int,
    axis: int,
    *,
    allow_a: bool = True,
    allow_b: bool = True,
) -> int:
    """Choose one visible face, restricted to blocks owned by this chunk."""

    code = _FACE_GEOMETRY[(int(a_block) << 8) | int(b_block)]
    if code == 0:
        return 0
    # Odd codes belong to B; even codes belong to A.
    if code & 1:
        if not allow_b:
            return 0
        return _pack_face_descriptor(b_block, b_rotation, _NEG_FACE[axis], -1)
    if not allow_a:
        return 0
    return _pack_face_descriptor(a_block, a_rotation, _POS_FACE[axis], 1)


def _decode_neighbor(value: NeighborValue) -> tuple[int, int]:
    if isinstance(value, tuple):
        return int(value[0]) & 0xFF, int(value[1]) & 3
    return int(value) & 0xFF, 0


def _emit_glass_cell(
    output: dict[int, MeshBuffers],
    face_materials: array,
    *,
    block_id: int,
    yaw: int,
    local_x: int,
    y: int,
    local_z: int,
    neighbors: Mapping[str, int],
) -> None:
    """Emit sortable translucent cube faces without suppressing rear solids.

    Glass stays outside the compact opaque greedy mask. Its independently
    sorted face quads keep the exact source alpha and carry their own material
    when an opaque face shares a visibility-map cell at a glass/solid boundary.
    """
    buffers = output.setdefault(RENDER_GLASS, MeshBuffers())
    x, z = local_x, local_z
    faces = (
        ('west', 0, x, z, y, -1, FACE_NEG_X),
        ('east', 0, x+1, z, y, 1, FACE_POS_X),
        ('down', 1, y, x, z, -1, FACE_NEG_Y),
        ('up', 1, y+1, x, z, 1, FACE_POS_Y),
        ('north', 2, z, x, y, -1, FACE_NEG_Z),
        ('south', 2, z+1, x, y, 1, FACE_POS_Z),
    )
    for name, axis, plane, u, v, sign, face in faces:
        neighbor = neighbors.get(name, AIR)
        if neighbor == block_id or _OCCLUDES[neighbor]:
            continue
        if axis == 0:
            index = x_face_index(plane, y, z)
        elif axis == 1:
            index = y_face_index(x, plane, z)
        else:
            index = z_face_index(x, y, plane)
        material = _MATERIAL[block_id][int(yaw) & 3][face]
        _set_custom_face_gate(face_materials, index, material)
        buffers.add_quad(face_plane=plane, axis=axis, u=u, v=v,
                         width=1.0, height=1.0, normal_sign=sign,
                         material_override=material)


def _emit_dirty_glass_boundary(
    output: dict[int, MeshBuffers],
    face_materials: array,
    *,
    axis: int,
    face_plane: int,
    u: int,
    v: int,
    map_index: int,
    a_block: int,
    a_rotation: int,
    b_block: int,
    b_rotation: int,
    allow_a: bool,
    allow_b: bool,
) -> None:
    """Redraw just the glass faces masked by one changed voxel boundary."""
    for block_id, yaw, neighbor, allowed, sign, face in (
        (a_block, a_rotation, b_block, allow_a, 1, _POS_FACE[axis]),
        (b_block, b_rotation, a_block, allow_b, -1, _NEG_FACE[axis]),
    ):
        if (not allowed or block_id not in _GLASS_CUBES
                or neighbor == block_id or _OCCLUDES[neighbor]):
            continue
        material = _MATERIAL[block_id][int(yaw) & 3][face]
        _set_custom_face_gate(face_materials, map_index, material)
        buffers = output.setdefault(RENDER_GLASS, MeshBuffers())
        buffers.add_quad(face_plane=face_plane, axis=axis, u=u, v=v,
                         width=1.0, height=1.0, normal_sign=sign,
                         material_override=material)


_FLUID_BLOCKS = frozenset((WATER, LAVA))


def _fluid_render_group(block_id: int) -> int:
    # Water retains its translucent animated pass.  Lava intentionally keeps
    # the registry's opaque pass while sharing the same level-aware geometry.
    return RENDER_WATER if int(block_id) == WATER else BLOCK_TYPES[LAVA].render_group


def _emit_fluid_face(
    output: dict[int, MeshBuffers],
    face_materials: array,
    *,
    block_id: int,
    rotation: int,
    face: int,
    map_index: int,
    local_x: float,
    y: int,
    local_z: float,
    corners: FluidCorners,
) -> None:
    """Emit a sloped top or the trapezoid on its exterior bank edge."""

    x, z = local_x, local_z
    h00, h10, h11, h01 = (y + height for height in corners)
    if face == FACE_POS_Y:
        positions = ((x, h00, z), (x + 1, h10, z),
                     (x + 1, h11, z + 1), (x, h01, z + 1))
        normal = (0.0, 1.0, 0.0)
    elif face == FACE_NEG_Y:
        positions = ((x, y, z), (x + 1, y, z),
                     (x + 1, y, z + 1), (x, y, z + 1))
        normal = (0.0, -1.0, 0.0)
    elif face in (FACE_NEG_X, FACE_POS_X):
        plane = x if face == FACE_NEG_X else x + 1
        low, high = (h00, h01) if face == FACE_NEG_X else (h10, h11)
        positions = ((plane, y, z), (plane, y, z + 1),
                     (plane, high, z + 1), (plane, low, z))
        normal = (-1.0 if face == FACE_NEG_X else 1.0, 0.0, 0.0)
    else:
        plane = z if face == FACE_NEG_Z else z + 1
        low, high = (h00, h10) if face == FACE_NEG_Z else (h01, h11)
        positions = ((x, y, plane), (x + 1, y, plane),
                     (x + 1, high, plane), (x, low, plane))
        normal = (0.0, 0.0, -1.0 if face == FACE_NEG_Z else 1.0)

    material = _MATERIAL[block_id][rotation & 3][face]
    # A non-occluding neighbor can own its opposite face at the same map
    # interface. Preserve that material and pack the liquid tile in its vertices,
    # preventing either surface from borrowing the other's atlas texture.
    if not face_materials[map_index]:
        face_materials[map_index] = material
    render_group = _fluid_render_group(block_id)
    buffers = output.get(render_group)
    if buffers is None:
        buffers = MeshBuffers()
        output[render_group] = buffers
    # The normal carries the face-map/UV projection axis. Keep it +Y on the
    # top, even for a steep geometric slope, so its tile and dirty mask still
    # address the upper voxel face. Triangles use the shared 00-to-11 diagonal.
    buffers.add_oriented_quad(positions, normal, material_override=material)


def _emit_fluid_cell(
    output: dict[int, MeshBuffers],
    face_materials: array,
    *,
    block_id: int,
    rotation: int,
    local_x: int,
    y: int,
    local_z: int,
    origin_x: int,
    origin_z: int,
    get_world_neighbor: NeighborGetter,
    get_fluid_height: FluidHeightGetter | None,
) -> None:
    world_x, world_z = origin_x + local_x, origin_z + local_z
    corners = fluid_corner_heights(
        get_world_neighbor, get_fluid_height, world_x, y, world_z, block_id
    )
    for dx, dy, dz, face, map_index in (
        (0, 1, 0, FACE_POS_Y, y_face_index(local_x, y + 1, local_z)),
        (0, -1, 0, FACE_NEG_Y, y_face_index(local_x, y, local_z)),
        (-1, 0, 0, FACE_NEG_X, x_face_index(local_x, y, local_z)),
        (1, 0, 0, FACE_POS_X, x_face_index(local_x + 1, y, local_z)),
        (0, 0, -1, FACE_NEG_Z, z_face_index(local_x, y, local_z)),
        (0, 0, 1, FACE_POS_Z, z_face_index(local_x, y, local_z + 1)),
    ):
        neighbor, _rotation = _decode_neighbor(
            get_world_neighbor(world_x + dx, y + dy, world_z + dz)
        )
        # Shared corner heights meet exactly; there is no internal vertical
        # skirt between matching liquid cells, regardless of original depths.
        if neighbor in _FLUID_BLOCKS or _OCCLUDES[neighbor]:
            continue
        _emit_fluid_face(
            output, face_materials, block_id=block_id, rotation=rotation, face=face,
            map_index=map_index, local_x=local_x, y=y, local_z=local_z,
            corners=corners,
        )


def _emit_dirty_fluid_boundary(
    output: dict[int, MeshBuffers],
    face_materials: array,
    *,
    axis: int,
    face_plane: int,
    u: int,
    v: int,
    map_index: int,
    a_position: tuple[int, int, int],
    a_block: int,
    a_rotation: int,
    b_position: tuple[int, int, int],
    b_block: int,
    b_rotation: int,
    allow_a: bool,
    allow_b: bool,
    get_world_neighbor: NeighborGetter,
    get_fluid_height: FluidHeightGetter | None,
) -> None:
    """Emit the liquid portion of one dirty voxel interface."""

    a_is_fluid = a_block in _FLUID_BLOCKS
    b_is_fluid = b_block in _FLUID_BLOCKS
    if not a_is_fluid and not b_is_fluid:
        return

    if (a_is_fluid and allow_a
            and b_block not in _FLUID_BLOCKS and not _OCCLUDES[b_block]):
        position, block_id, rotation, face = (
            a_position, a_block, a_rotation, _POS_FACE[axis]
        )
    elif (b_is_fluid and allow_b
            and a_block not in _FLUID_BLOCKS and not _OCCLUDES[a_block]):
        position, block_id, rotation, face = (
            b_position, b_block, b_rotation, _NEG_FACE[axis]
        )
    else:
        return
    if axis == 0:
        local_x = face_plane - int(face == FACE_POS_X)
        local_z = u
    elif axis == 1:
        local_x, local_z = u, v
    else:
        local_x = u
        local_z = face_plane - int(face == FACE_POS_Z)
    _emit_fluid_face(
        output, face_materials, block_id=block_id, rotation=rotation, face=face,
        map_index=map_index, local_x=local_x, y=position[1],
        local_z=local_z, corners=fluid_corner_heights(
            get_world_neighbor, get_fluid_height, *position, block_id
        ),
    )


def affected_dirty_face_cells(
    world_x: int,
    y: int,
    world_z: int,
) -> dict[ChunkCoord, set[DirtyFaceCell]]:
    """Return all chunk-local face cells whose visibility an edit can change.

    A single voxel edit can only affect the six interfaces surrounding that
    voxel.  At an X/Z chunk boundary the same world-space interface is tracked
    in both adjacent chunks, because the old visible face may have belonged to
    either chunk.  A face cell is ``(axis, plane, u, v)`` using the same in-plane
    axes as :class:`MeshBuffers` and the material-map shader.
    """

    voxel_x = int(world_x)
    voxel_y = int(y)
    voxel_z = int(world_z)
    result: defaultdict[ChunkCoord, set[DirtyFaceCell]] = defaultdict(set)

    if not 0 <= voxel_y < CHUNK_HEIGHT:
        return {}

    # X-normal interfaces: U=Z and V=Y.
    for world_plane in (voxel_x, voxel_x + 1):
        adjacent = {
            world_to_chunk(world_plane - 1, voxel_z),
            world_to_chunk(world_plane, voxel_z),
        }
        for coord in adjacent:
            origin_x = coord[0] * CHUNK_SIZE_X
            origin_z = coord[1] * CHUNK_SIZE_Z
            plane = world_plane - origin_x
            local_z = voxel_z - origin_z
            if 0 <= plane <= CHUNK_SIZE_X and 0 <= local_z < CHUNK_SIZE_Z:
                result[coord].add((0, plane, local_z, voxel_y))

    # Y-normal interfaces never cross the single vertical chunk layer: U=X,
    # V=Z and the face plane itself is already chunk-local.
    coord = world_to_chunk(voxel_x, voxel_z)
    origin_x = coord[0] * CHUNK_SIZE_X
    origin_z = coord[1] * CHUNK_SIZE_Z
    local_x = voxel_x - origin_x
    local_z = voxel_z - origin_z
    result[coord].add((1, voxel_y, local_x, local_z))
    result[coord].add((1, voxel_y + 1, local_x, local_z))

    # Z-normal interfaces: U=X and V=Y.
    for world_plane in (voxel_z, voxel_z + 1):
        adjacent = {
            world_to_chunk(voxel_x, world_plane - 1),
            world_to_chunk(voxel_x, world_plane),
        }
        for neighbor_coord in adjacent:
            neighbor_origin_x = neighbor_coord[0] * CHUNK_SIZE_X
            neighbor_origin_z = neighbor_coord[1] * CHUNK_SIZE_Z
            plane = world_plane - neighbor_origin_z
            neighbor_local_x = voxel_x - neighbor_origin_x
            if (
                0 <= plane <= CHUNK_SIZE_Z
                and 0 <= neighbor_local_x < CHUNK_SIZE_X
            ):
                result[neighbor_coord].add(
                    (2, plane, neighbor_local_x, voxel_y)
                )

    return dict(result)


def dirty_face_cell_index(cell: DirtyFaceCell) -> int:
    """Return the material-map index addressed by one dirty face cell."""

    axis, face_plane, u, v = (int(value) for value in cell)
    if axis == 0:
        return x_face_index(face_plane, v, u)
    if axis == 1:
        return y_face_index(u, face_plane, v)
    if axis == 2:
        return z_face_index(u, v, face_plane)
    raise ValueError(f"Invalid dirty face axis: {axis}")


def build_dirty_preview_mesh(
    chunk: Chunk,
    cells: Iterable[DirtyFaceCell],
    get_world_neighbor: NeighborGetter,
    get_fluid_height: FluidHeightGetter | None = None,
) -> ChunkMesh:
    """Build exact, non-greedy geometry only for edited face-map cells.

    The regular chunk mesh remains on screen.  Its affected material-map cells
    are masked by :class:`ChunkRenderer`, while this tiny overlay supplies the
    current faces immediately.  The full cross-texture greedy rebuild can then
    continue under the normal per-frame budget without visible stale blocks.
    """

    origin_x = chunk.chunk_x * CHUNK_SIZE_X
    origin_z = chunk.chunk_z * CHUNK_SIZE_Z
    output: dict[int, MeshBuffers] = {}
    face_materials = new_face_material_buffer()

    for cell in sorted(set(cells)):
        axis, face_plane, u, v = (int(value) for value in cell)

        if axis == 0:
            # X face: U=Z, V=Y.
            map_index = x_face_index(face_plane, v, u)
            a_position = (origin_x + face_plane - 1, v, origin_z + u)
            b_position = (origin_x + face_plane, v, origin_z + u)
            a_block, a_rotation = _decode_neighbor(
                get_world_neighbor(*a_position)
            )
            b_block, b_rotation = _decode_neighbor(
                get_world_neighbor(*b_position)
            )
            allow_a = face_plane > 0
            allow_b = face_plane < CHUNK_SIZE_X
            descriptor = _visible_face_descriptor(
                a_block,
                a_rotation,
                b_block,
                b_rotation,
                axis,
                allow_a=allow_a,
                allow_b=allow_b,
            )

        elif axis == 1:
            # Y face: U=X, V=Z.
            map_index = y_face_index(u, face_plane, v)
            a_position = (origin_x + u, face_plane - 1, origin_z + v)
            b_position = (origin_x + u, face_plane, origin_z + v)
            a_block, a_rotation = _decode_neighbor(
                get_world_neighbor(*a_position)
            )
            b_block, b_rotation = _decode_neighbor(
                get_world_neighbor(*b_position)
            )
            allow_a = face_plane > 0
            allow_b = face_plane < CHUNK_HEIGHT
            descriptor = _visible_face_descriptor(
                a_block,
                a_rotation,
                b_block,
                b_rotation,
                axis,
                allow_a=allow_a,
                allow_b=allow_b,
            )

        elif axis == 2:
            # Z face: U=X, V=Y.
            map_index = z_face_index(u, v, face_plane)
            a_position = (origin_x + u, v, origin_z + face_plane - 1)
            b_position = (origin_x + u, v, origin_z + face_plane)
            a_block, a_rotation = _decode_neighbor(
                get_world_neighbor(*a_position)
            )
            b_block, b_rotation = _decode_neighbor(
                get_world_neighbor(*b_position)
            )
            allow_a = face_plane > 0
            allow_b = face_plane < CHUNK_SIZE_Z
            descriptor = _visible_face_descriptor(
                a_block,
                a_rotation,
                b_block,
                b_rotation,
                axis,
                allow_a=allow_a,
                allow_b=allow_b,
            )

        else:
            raise ValueError(f"Invalid dirty face axis: {axis}")

        _emit_dirty_glass_boundary(
            output, face_materials, axis=axis, face_plane=face_plane,
            u=u, v=v, map_index=map_index,
            a_block=a_block, a_rotation=a_rotation,
            b_block=b_block, b_rotation=b_rotation,
            allow_a=allow_a, allow_b=allow_b,
        )
        _emit_dirty_fluid_boundary(
            output,
            face_materials,
            axis=axis,
            face_plane=face_plane,
            u=u,
            v=v,
            map_index=map_index,
            a_position=a_position,
            a_block=a_block,
            a_rotation=a_rotation,
            b_position=b_position,
            b_block=b_block,
            b_rotation=b_rotation,
            allow_a=allow_a,
            allow_b=allow_b,
            get_world_neighbor=get_world_neighbor,
            get_fluid_height=get_fluid_height,
        )
        if descriptor:
            face_materials[map_index] = _stored_material(descriptor)
            geometry_key = (descriptor - 1) >> 16
            normal_sign = 1 if (geometry_key & 1) else -1
            render_group = RENDER_WATER if (geometry_key & 2) else RENDER_OPAQUE
            buffers = output.get(render_group)
            if buffers is None:
                buffers = MeshBuffers()
                output[render_group] = buffers
            buffers.add_quad(
                face_plane=face_plane,
                axis=axis,
                u=u,
                v=v,
                width=1,
                height=1,
                normal_sign=normal_sign,
            )

    return ChunkMesh(output, face_materials)


def _emit_mask_job(
    mask: bytearray,
    mask_width: int,
    mask_height: int,
    *,
    face_plane: int,
    axis: int,
    output: dict[int, MeshBuffers],
) -> Generator[None, None, None]:
    """Greedily merge all cells with the same normal and render class.

    The scan mask already contains only four geometry codes; per-cell material
    values were copied into the face map while the mask was built.  Yielding
    after a bounded number of emitted quads prevents a checkerboard plane from
    becoming one multi-millisecond, unbudgeted generator step.
    """

    v = 0
    quads_since_yield = 0
    zero_row = bytes(mask_width)
    while v < mask_height:
        u = 0
        row = v * mask_width
        while u < mask_width:
            geometry_code = mask[row + u]
            if geometry_code == 0:
                u += 1
                continue

            geometry_key = geometry_code - 1

            width = 1
            while u + width < mask_width:
                if mask[row + u + width] != geometry_code:
                    break
                width += 1

            height = 1
            while v + height < mask_height:
                next_row = (v + height) * mask_width + u
                matches = True
                for offset in range(width):
                    if mask[next_row + offset] != geometry_code:
                        matches = False
                        break
                if not matches:
                    break
                height += 1

            normal_sign = 1 if (geometry_key & 1) else -1
            render_group = RENDER_WATER if (geometry_key & 2) else RENDER_OPAQUE
            buffers = output.get(render_group)
            if buffers is None:
                buffers = MeshBuffers()
                output[render_group] = buffers
            buffers.add_quad(
                face_plane=face_plane,
                axis=axis,
                u=u,
                v=v,
                width=width,
                height=height,
                normal_sign=normal_sign,
            )

            # The current row will be skipped by u += width.  Only future rows
            # need clearing to prevent duplicate rectangles.
            for clear_v in range(1, height):
                clear_row = (v + clear_v) * mask_width + u
                mask[clear_row : clear_row + width] = zero_row[:width]
            u += width
            quads_since_yield += 1
            if quads_since_yield >= MAX_GREEDY_QUADS_PER_STEP:
                quads_since_yield = 0
                yield
        v += 1


def build_chunk_mesh_job(
    chunk: Chunk,
    get_world_neighbor: NeighborGetter,
    get_fluid_height: FluidHeightGetter | None = None,
) -> Generator[None, None, ChunkMesh]:
    """Yield after bounded mask work and return geometry plus face materials."""

    blocks = chunk.blocks
    rotations = chunk.rotations
    column_tops = chunk.column_tops
    layer_counts = chunk.layer_counts
    origin_x = chunk.chunk_x * CHUNK_SIZE_X
    origin_z = chunk.chunk_z * CHUNK_SIZE_Z
    output: dict[int, MeshBuffers] = {}
    face_materials = new_face_material_buffer()
    highest_y = max(column_tops, default=0) - 1
    if highest_y < 0:
        return ChunkMesh(output, face_materials)
    stride_x = CHUNK_HEIGHT * CHUNK_SIZE_Z
    geometry_lut = _FACE_GEOMETRY
    materials = _MATERIAL

    def get_mesh_neighbor(
        world_x: int,
        y: int,
        world_z: int,
    ) -> NeighborValue:
        local_x = int(world_x) - origin_x
        local_z = int(world_z) - origin_z
        if (
            0 <= local_x < CHUNK_SIZE_X
            and 0 <= int(y) < CHUNK_HEIGHT
            and 0 <= local_z < CHUNK_SIZE_Z
        ):
            index = (
                local_x * stride_x
                + local_z * CHUNK_HEIGHT
                + int(y)
            )
            return blocks[index], rotations[index]
        return get_world_neighbor(int(world_x), int(y), int(world_z))

    # X boundaries.  U=Z and V=Y keeps vertical texture orientation upright.
    for boundary_x in range(-1, CHUNK_SIZE_X):
        b_x = boundary_x + 1
        face_plane = boundary_x + 1
        plane_material_offset = face_plane * CHUNK_HEIGHT * CHUNK_SIZE_Z
        owned_x = []
        if boundary_x >= 0:
            owned_x.append(boundary_x)
        if b_x < CHUNK_SIZE_X:
            owned_x.append(b_x)
        plane_height = max(
            (
                column_tops[x * CHUNK_SIZE_Z + z]
                for x in owned_x
                for z in range(CHUNK_SIZE_Z)
            ),
            default=0,
        )
        if plane_height == 0:
            yield
            continue

        mask_x = bytearray(CHUNK_SIZE_Z * plane_height)
        allow_a = boundary_x >= 0
        allow_b = b_x < CHUNK_SIZE_X
        a_x_offset = boundary_x * stride_x
        b_x_offset = b_x * stride_x
        for z in range(CHUNK_SIZE_Z):
            z_offset = z * CHUNK_HEIGHT
            column_height = max(
                (column_tops[x * CHUNK_SIZE_Z + z] for x in owned_x),
                default=0,
            )
            for y in range(column_height):
                if boundary_x < 0:
                    a_block, a_rotation = _decode_neighbor(
                        get_world_neighbor(origin_x - 1, y, origin_z + z)
                    )
                else:
                    a_index = a_x_offset + z_offset + y
                    a_block = blocks[a_index]

                if b_x >= CHUNK_SIZE_X:
                    b_block, b_rotation = _decode_neighbor(
                        get_world_neighbor(origin_x + CHUNK_SIZE_X, y, origin_z + z)
                    )
                else:
                    b_index = b_x_offset + z_offset + y
                    b_block = blocks[b_index]

                code = geometry_lut[(a_block << 8) | b_block]
                if code and ((code & 1 and not allow_b) or (not code & 1 and not allow_a)):
                    code = 0
                mask_index = y * CHUNK_SIZE_Z + z
                mask_x[mask_index] = code
                if code:
                    if code & 1:
                        rotation = b_rotation if not allow_b else rotations[b_index]
                        material = materials[b_block][rotation & 3][FACE_NEG_X]
                    else:
                        rotation = a_rotation if not allow_a else rotations[a_index]
                        material = materials[a_block][rotation & 3][FACE_POS_X]
                    face_materials[plane_material_offset + mask_index] = material
            if (z & 3) == 3:
                yield

        yield from _emit_mask_job(
            mask_x,
            CHUNK_SIZE_Z,
            plane_height,
            face_plane=face_plane,
            axis=0,
            output=output,
        )
        yield

    # Y boundaries.  U=X and V=Z.  Only bottom/top slices query outside data.
    for boundary_y in range(-1, highest_y + 1):
        b_y = boundary_y + 1
        a_count = layer_counts[boundary_y] if boundary_y >= 0 else 0
        b_count = layer_counts[b_y] if b_y < CHUNK_HEIGHT else 0
        if a_count == 0 and b_count == 0:
            yield
            continue
        face_plane = boundary_y + 1
        plane_material_offset = (
            Y_FACE_OFFSET + face_plane * CHUNK_SIZE_Z * CHUNK_SIZE_X
        )
        mask_y = bytearray(CHUNK_SIZE_X * CHUNK_SIZE_Z)
        allow_a = boundary_y >= 0
        allow_b = b_y < CHUNK_HEIGHT
        for x in range(CHUNK_SIZE_X):
            x_offset = x * stride_x
            for z in range(CHUNK_SIZE_Z):
                z_offset = z * CHUNK_HEIGHT
                if boundary_y < 0:
                    a_block, a_rotation = _decode_neighbor(
                        get_world_neighbor(origin_x + x, -1, origin_z + z)
                    )
                else:
                    a_index = x_offset + z_offset + boundary_y
                    a_block = blocks[a_index]

                if b_y >= CHUNK_HEIGHT:
                    b_block, b_rotation = _decode_neighbor(
                        get_world_neighbor(origin_x + x, CHUNK_HEIGHT, origin_z + z)
                    )
                else:
                    b_index = x_offset + z_offset + b_y
                    b_block = blocks[b_index]

                code = geometry_lut[(a_block << 8) | b_block]
                if code and ((code & 1 and not allow_b) or (not code & 1 and not allow_a)):
                    code = 0
                mask_index = z * CHUNK_SIZE_X + x
                mask_y[mask_index] = code
                if code:
                    if code & 1:
                        rotation = b_rotation if not allow_b else rotations[b_index]
                        material = materials[b_block][rotation & 3][FACE_NEG_Y]
                    else:
                        rotation = a_rotation if not allow_a else rotations[a_index]
                        material = materials[a_block][rotation & 3][FACE_POS_Y]
                    face_materials[plane_material_offset + mask_index] = material
            if (x & 3) == 3:
                yield

        yield from _emit_mask_job(
            mask_y,
            CHUNK_SIZE_X,
            CHUNK_SIZE_Z,
            face_plane=face_plane,
            axis=1,
            output=output,
        )
        yield

    # Z boundaries.  U=X and V=Y, so side textures are upright.
    for boundary_z in range(-1, CHUNK_SIZE_Z):
        b_z = boundary_z + 1
        face_plane = boundary_z + 1
        plane_material_offset = (
            Z_FACE_OFFSET + face_plane * CHUNK_HEIGHT * CHUNK_SIZE_X
        )
        owned_z = []
        if boundary_z >= 0:
            owned_z.append(boundary_z)
        if b_z < CHUNK_SIZE_Z:
            owned_z.append(b_z)
        plane_height = max(
            (
                column_tops[x * CHUNK_SIZE_Z + z]
                for x in range(CHUNK_SIZE_X)
                for z in owned_z
            ),
            default=0,
        )
        if plane_height == 0:
            yield
            continue

        mask_z = bytearray(CHUNK_SIZE_X * plane_height)
        allow_a = boundary_z >= 0
        allow_b = b_z < CHUNK_SIZE_Z
        a_z_offset = boundary_z * CHUNK_HEIGHT
        b_z_offset = b_z * CHUNK_HEIGHT
        for x in range(CHUNK_SIZE_X):
            x_offset = x * stride_x
            column_height = max(
                (column_tops[x * CHUNK_SIZE_Z + z] for z in owned_z),
                default=0,
            )
            for y in range(column_height):
                if boundary_z < 0:
                    a_block, a_rotation = _decode_neighbor(
                        get_world_neighbor(origin_x + x, y, origin_z - 1)
                    )
                else:
                    a_index = x_offset + a_z_offset + y
                    a_block = blocks[a_index]

                if b_z >= CHUNK_SIZE_Z:
                    b_block, b_rotation = _decode_neighbor(
                        get_world_neighbor(origin_x + x, y, origin_z + CHUNK_SIZE_Z)
                    )
                else:
                    b_index = x_offset + b_z_offset + y
                    b_block = blocks[b_index]

                code = geometry_lut[(a_block << 8) | b_block]
                if code and ((code & 1 and not allow_b) or (not code & 1 and not allow_a)):
                    code = 0
                mask_index = y * CHUNK_SIZE_X + x
                mask_z[mask_index] = code
                if code:
                    if code & 1:
                        rotation = b_rotation if not allow_b else rotations[b_index]
                        material = materials[b_block][rotation & 3][FACE_NEG_Z]
                    else:
                        rotation = a_rotation if not allow_a else rotations[a_index]
                        material = materials[a_block][rotation & 3][FACE_POS_Z]
                    face_materials[plane_material_offset + mask_index] = material
            if (x & 3) == 3:
                yield

        yield from _emit_mask_job(
            mask_z,
            CHUNK_SIZE_X,
            plane_height,
            face_plane=face_plane,
            axis=2,
            output=output,
        )
        yield

    # The regular masks intentionally skipped custom block models.  Emit their
    # model planes/component boxes only after all greedy surfaces are complete;
    # this keeps the hot terrain scan unchanged for ordinary chunks.
    custom_since_yield = 0
    for x in range(CHUNK_SIZE_X):
        x_offset = x * stride_x
        for z in range(CHUNK_SIZE_Z):
            z_offset = z * CHUNK_HEIGHT
            for y in range(column_tops[x * CHUNK_SIZE_Z + z]):
                index = x_offset + z_offset + y
                block_id = blocks[index]
                block = BLOCK_TYPES.get(block_id)
                if block is None or block.shape == "cube" or not block.renderable:
                    continue
                render_bottom = True
                render_top = True
                if block.shape in ("cactus", "grindstone"):
                    if y > 0:
                        below = blocks[index - 1]
                    else:
                        below, _below_rotation = _decode_neighbor(
                            get_world_neighbor(origin_x + x, -1, origin_z + z)
                        )
                    if y + 1 < CHUNK_HEIGHT:
                        above = blocks[index + 1]
                    else:
                        above, _above_rotation = _decode_neighbor(
                            get_world_neighbor(
                                origin_x + x,
                                CHUNK_HEIGHT,
                                origin_z + z,
                            )
                        )
                    # Skip detail caps coplanar with a neighboring solid face.
                    render_bottom = not _OCCLUDES[below]
                    render_top = not _OCCLUDES[above]
                _emit_custom_shape(
                    output,
                    face_materials,
                    block_id=block_id,
                    yaw=rotations[index],
                    local_x=x,
                    y=y,
                    local_z=z,
                    render_bottom=render_bottom,
                    render_top=render_top,
                    native_neighbors=(
                        {face: _decode_neighbor(get_mesh_neighbor(
                            origin_x + x + dx, y + dy, origin_z + z + dz,
                        ))[0] for face, (dx, dy, dz) in DIRECTION_OFFSETS.items()}
                        if _uses_native_model(block) else None
                    ),
                    native_variant_seed=(
                        ((origin_x+x)*73428767 ^ y*912931 ^ (origin_z+z)*42317861) & 0xFFFFFFFF
                        if block.shape == "chorus_plant" else 0
                    ),
                )
                custom_since_yield += 1
                if custom_since_yield >= MAX_GREEDY_QUADS_PER_STEP:
                    custom_since_yield = 0
                    yield

    # Fluids and true-alpha glass bypass the opaque greedy masks. Their saved
    # block IDs remain unchanged; standalone glass faces remain independently
    # sortable while fluid depths become joined slopes and exposed skirts.
    fluid_cells_since_yield = 0
    fluid_cells_per_step = max(1, MAX_GREEDY_QUADS_PER_STEP // 6)
    for x in range(CHUNK_SIZE_X):
        x_offset = x * stride_x
        for z in range(CHUNK_SIZE_Z):
            z_offset = z * CHUNK_HEIGHT
            for y in range(column_tops[x * CHUNK_SIZE_Z + z]):
                index = x_offset + z_offset + y
                block_id = blocks[index]
                if block_id in _GLASS_CUBES:
                    _emit_glass_cell(
                        output, face_materials, block_id=block_id,
                        yaw=rotations[index], local_x=x, y=y, local_z=z,
                        neighbors={face: _decode_neighbor(get_mesh_neighbor(
                            origin_x+x+dx, y+dy, origin_z+z+dz,
                        ))[0] for face, (dx, dy, dz) in DIRECTION_OFFSETS.items()},
                    )
                    fluid_cells_since_yield += 1
                    if fluid_cells_since_yield >= fluid_cells_per_step:
                        fluid_cells_since_yield = 0
                        yield
                    continue
                if block_id not in _FLUID_BLOCKS:
                    continue
                world_x = origin_x + x
                world_z = origin_z + z
                if all(
                    _decode_neighbor(
                        get_mesh_neighbor(world_x + dx, y + dy, world_z + dz)
                    )[0] == block_id
                    for dx, dy, dz in (
                        (-1, 0, 0), (1, 0, 0), (0, -1, 0),
                        (0, 1, 0), (0, 0, -1), (0, 0, 1),
                    )
                ):
                    continue
                _emit_fluid_cell(
                    output,
                    face_materials,
                    block_id=block_id,
                    rotation=rotations[index],
                    local_x=x,
                    y=y,
                    local_z=z,
                    origin_x=origin_x,
                    origin_z=origin_z,
                    get_world_neighbor=get_mesh_neighbor,
                    get_fluid_height=get_fluid_height,
                )
                fluid_cells_since_yield += 1
                if fluid_cells_since_yield >= fluid_cells_per_step:
                    fluid_cells_since_yield = 0
                    yield

    return ChunkMesh(output, face_materials)


def build_chunk_mesh(
    chunk: Chunk,
    get_world_neighbor: NeighborGetter,
    get_fluid_height: FluidHeightGetter | None = None,
) -> ChunkMesh:
    """Synchronous helper used by tests and offline tools."""

    job = build_chunk_mesh_job(chunk, get_world_neighbor, get_fluid_height)
    while True:
        try:
            next(job)
        except StopIteration as finished:
            return finished.value


def total_quads(groups: Iterable[MeshBuffers]) -> int:
    return sum(group.quad_count for group in groups)
