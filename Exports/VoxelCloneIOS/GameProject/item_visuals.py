"""Shared atlas geometry for miniature dropped and first-person blocks."""

from functools import lru_cache
import math

from ursina import Mesh, Shader

from block_types import BLOCK_TYPES, FACE_COUNT, END_CRYSTAL, ITEM_FRAME, OAK_DOOR


# These placeable blocks have dedicated item sprites instead of atlas cube icons.
BLOCK_ITEM_SPRITE_KEYS = {OAK_DOOR: "oak_door", ITEM_FRAME: "item_frame", END_CRYSTAL: "end_crystal"}


@lru_cache(maxsize=1)
def item_cutout_shader() -> Shader:
    """Explicit GLSL 1.20 avoids Ursina's newer default on Cocoa OpenGL 2.1."""

    return Shader(language=Shader.GLSL, vertex="""#version 120
uniform mat4 p3d_ModelViewProjectionMatrix;
attribute vec4 p3d_Vertex;
attribute vec4 p3d_Color;
attribute vec2 p3d_MultiTexCoord0;
varying vec4 item_color;
varying vec2 item_uv;
void main() {
    gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex;
    item_color = p3d_Color;
    item_uv = p3d_MultiTexCoord0;
}
""", fragment="""#version 120
uniform sampler2D p3d_Texture0;
uniform vec4 p3d_ColorScale;
uniform float item_has_texture;
uniform float item_brightness;
varying vec4 item_color;
varying vec2 item_uv;
void main() {
    vec4 texel = vec4(1.0);
    if (item_has_texture > .5) texel = texture2D(p3d_Texture0, item_uv);
    if (texel.a < .1) discard;
    gl_FragColor = texel * item_color * p3d_ColorScale;
    gl_FragColor.rgb *= item_brightness;
}
""")


def configure_item_shader(entity, texture, *, brightness: float = 1.0) -> None:
    entity.shader = item_cutout_shader()
    entity.set_shader_input("item_has_texture", float(texture is not None))
    entity.set_shader_input("item_brightness", float(brightness))


def assign_item_model(entity, model) -> None:
    """Instance cached geometry, so a new pickup cannot steal an older mesh."""

    if isinstance(model, Mesh):
        entity.item_mesh = model
        entity.model = model.instanceTo(entity)
    else:
        entity.item_mesh = None
        entity.model = model


def _make_custom_item_mesh(block_id: int) -> Mesh:
    """Bake production custom geometry and its atlas UVs into an item mesh.

    A cot item combines both halves of the procedural world mesh. Explicit
    tile-local UVs remain attached to cutout surfaces and painted details.
    """

    from block_types import BED, BED_HEAD, RENDER_OPAQUE
    from face_material_map import MATERIAL_TILE_STRIDE, new_face_material_buffer
    from greedy_mesher import _emit_custom_shape

    output = {}
    face_map = new_face_material_buffer()
    _emit_custom_shape(output, face_map, block_id=block_id, yaw=0,
                       local_x=0, y=0, local_z=0)
    if block_id == BED:
        _emit_custom_shape(output, face_map, block_id=BED_HEAD, yaw=0,
                           local_x=0, y=0, local_z=1)
    buffers = output[RENDER_OPAQUE]
    positions = [buffers.vertex_at(index) for index in range(buffers.vertex_count)]
    center = tuple((min(p[axis] for p in positions) + max(p[axis] for p in positions)) / 2
                   for axis in range(3))
    vertices, normals, colours, uvs = [], [], [], []
    used_tiles = set()
    for start in range(0, len(positions), 4):
        packed_normal = buffers.normal_at(start)
        length = math.sqrt(sum(component * component for component in packed_normal))
        normal = tuple(component / length for component in packed_normal)
        axis = max(range(3), key=lambda candidate: abs(normal[candidate]))
        packed_material = (length - 2.0) * 2048
        material = math.floor(packed_material + .5)
        mirror = packed_material - material > .125
        tile, rotation = (material - 1) % MATERIAL_TILE_STRIDE, (material - 1) // MATERIAL_TILE_STRIDE
        used_tiles.add(tile)
        if buffers.uv_at(start) is not None:
            # Preserve tile-local UVs supplied by the mesh builder.
            tile_uvs = [buffers.uv_at(index) for index in range(start, start + 4)]
        else:
            projected = []
            for position in positions[start:start + 4]:
                u, v = ((position[2], position[1]) if axis == 0 else
                        (position[0], position[2]) if axis == 1 else
                        (position[0], position[1]))
                if mirror:
                    u = -u
                for _ in range(rotation):
                    u, v = v, -u
                projected.append((u, v))
            # Choose the cell using the quad center, preserving 0/1 endpoints
            # that a naive per-vertex fract() would collapse to one coordinate.
            cell_u = math.floor(sum(uv[0] for uv in projected) / 4 + 1e-5)
            cell_v = math.floor(sum(uv[1] for uv in projected) / 4 + 1e-5)
            tile_uvs = [(u - cell_u, v - cell_v) for u, v in projected]
        shade = (.72 if axis == 0 else (1.0 if normal[1] > 0 else .5)
                 if axis == 1 else .86)
        for position, (u, v) in zip(positions[start:start + 4], tile_uvs):
            vertices.append(tuple(position[index] - center[index] for index in range(3)))
            normals.append(normal)
            colours.append((shade, shade, shade, 1.0))
            u, v = max(.000625, min(.999375, u)), max(.000625, min(.999375, v))
            uvs.append(((tile % 16 + u) / 16, (15 - tile // 16 + v) / 16))
    mesh = Mesh(vertices=vertices, uvs=uvs, triangles=list(buffers.triangles),
                colors=colours, normals=normals, mode="triangle", static=True)
    mesh.block_item_id = block_id
    mesh.block_item_tiles = tuple(sorted(used_tiles))
    return mesh


@lru_cache(maxsize=192)
def make_block_item_mesh(block_id: int) -> Mesh:
    """A centered cube with each registry face using its own atlas material.

    The inventory used to stretch only a block's top texture over every face.
    Direct atlas UVs preserve grass sides, logs, furnace fronts and TNT labels.
    The world atlas has 16 columns and stores tile zero at its top left.
    """

    block = BLOCK_TYPES[int(block_id)]
    if block.shape not in ("cube", "skull"):
        return _make_custom_item_mesh(int(block_id))
    # Each quad winds outwards, in registry order -X +X -Y +Y -Z +Z.
    faces = (
        ((-.5, -.5, -.5), (-.5, -.5, .5), (-.5, .5, .5), (-.5, .5, -.5)),
        ((.5, -.5, .5), (.5, -.5, -.5), (.5, .5, -.5), (.5, .5, .5)),
        ((-.5, -.5, -.5), (.5, -.5, -.5), (.5, -.5, .5), (-.5, -.5, .5)),
        ((-.5, .5, .5), (.5, .5, .5), (.5, .5, -.5), (-.5, .5, -.5)),
        ((.5, -.5, -.5), (-.5, -.5, -.5), (-.5, .5, -.5), (.5, .5, -.5)),
        ((-.5, -.5, .5), (.5, -.5, .5), (.5, .5, .5), (-.5, .5, .5)),
    )
    vertices, uvs, triangles, colours, normals = [], [], [], [], []
    face_shade = (.72, .72, .5, 1.0, .86, .86)
    face_normals = ((-1, 0, 0), (1, 0, 0), (0, -1, 0), (0, 1, 0), (0, 0, -1), (0, 0, 1))
    for face in range(FACE_COUNT):
        tile = int(block.tiles[face])
        col, row = tile % 16, tile // 16
        # Subpixel inset prevents atlas bleed without visibly cropping pixels.
        inset = 0.01 / 256
        left, right = col / 16 + inset, (col + 1) / 16 - inset
        top, bottom = 1 - row / 16 - inset, 1 - (row + 1) / 16 + inset
        if block.shape == "skull":
            # Skull atlas crops are placed where the half-voxel world model
            # projects its faces. Recover the original 8x8 art for the item.
            left, right = (col + .25) / 16 + inset, (col + .75) / 16 - inset
            if face in (2, 3):
                top = 1 - (row + .25) / 16 - inset
                bottom = 1 - (row + .75) / 16 + inset
            else:
                top = 1 - (row + .5) / 16 - inset
        start = len(vertices)
        vertices.extend(faces[face])
        colours.extend([(face_shade[face],) * 3 + (1.0,)] * 4)
        normals.extend([face_normals[face]] * 4)
        uvs.extend(((left, bottom), (right, bottom), (right, top), (left, top)))
        triangles.extend((start, start + 2, start + 1, start, start + 3, start + 2))
    mesh = Mesh(vertices=vertices, uvs=uvs, triangles=triangles, colors=colours,
                normals=normals, mode="triangle", static=True)
    mesh.block_item_id = int(block_id)
    mesh.block_item_tiles = tuple(block.tiles)
    return mesh
