"""Small mesh builders for the explorer's equipment and flying darts.

UV rectangles use top-left pixel coordinates. Every piece has a separate
texture patch so the same drawings can also be used in the inventory preview.
"""
from __future__ import annotations

import math


ARMOR_PATCH = {
    "helmet": (0, 0, 14, 14), "chestplate": (16, 0, 14, 16),
    "sleeve": (32, 0, 8, 14), "boot": (42, 0, 8, 12),
    "leg": (52, 0, 8, 16), "waist": (16, 18, 14, 6),
}


def rectangle_uv(patch, sheet):
    x, y, w, h = patch
    # Inset half a texel to avoid borrowing a neighbouring atlas cell.
    l, r = (x + .5) / sheet[0], (x + w - .5) / sheet[0]
    t, b = 1 - (y + .5) / sheet[1], 1 - (y + h - .5) / sheet[1]
    return (l, b), (r, b), (r, t), (l, t)


def append_box(vertices, indices, uvs, center, size, patch, sheet):
    x, y, z = center
    a, b, c = (edge / 2 for edge in size)
    corners = (
        (x-a,y-b,z-c), (x+a,y-b,z-c), (x+a,y+b,z-c), (x-a,y+b,z-c),
        (x-a,y-b,z+c), (x+a,y-b,z+c), (x+a,y+b,z+c), (x-a,y+b,z+c),
    )
    tex = rectangle_uv(patch, sheet)
    for face in ((1,0,3,2), (4,5,6,7), (0,4,7,3), (5,1,2,6),
                 (3,7,6,2), (4,0,1,5)):
        i = len(vertices)
        vertices.extend(corners[n] for n in face)
        uvs.extend(tex)
        indices.extend((i, i+2, i+1, i, i+3, i+2))


def explorer_arm_mesh(armored=False):
    from ursina import Mesh
    vertices, triangles, uvs = [], [], []
    if armored:
        # Segmented bracer; fingers remain free at the tip.
        specs = (((0, -.18, 0), (.97, 1.66, .90), ARMOR_PATCH["sleeve"]),
                 ((0, .66, 0), (1.05, .23, .98), ARMOR_PATCH["waist"]))
        sheet = (64, 32)
    else:
        specs = (((0,.37,0), (.87,1.71,.78), (0,34,11,14)),
                 ((0,-.52,0), (.95,.28,.84), (12,34,8,7)),
                 ((0,-.97,.03), (.77,.69,.74), (23,34,10,10)),
                 ((-.36,-.87,.14), (.22,.42,.33), (23,34,10,10)))
        sheet = (64, 64)
    for center, size, patch in specs:
        append_box(vertices, triangles, uvs, center, size, patch, sheet)
    return Mesh(vertices=vertices, triangles=triangles, uvs=uvs, mode="triangle", static=True)


def make_arrow_mesh():
    """Build a wooden dart with a pyramidal steel point and three fabric vanes."""
    from ursina import Mesh
    vertices, indices, uvs = [], [], []
    sheet = (32, 16)
    append_box(vertices, indices, uvs, (0,0,-.19), (.045,.045,.58),
               (1,1,8,14), sheet)

    def triangle(a, b, c, patch):
        i = len(vertices)
        vertices.extend((a, b, c))
        rect = rectangle_uv(patch, sheet)
        uvs.extend((rect[0], rect[1], rect[2]))
        indices.extend((i, i+1, i+2, i+2, i+1, i))

    rim = ((-.068,0,.06), (0,-.068,.06), (.068,0,.06), (0,.068,.06))
    for j in range(len(rim)):
        triangle(rim[j-1], rim[j], (0,0,.27), (12,1,8,14))
    for j in range(3):
        angle = .31 + j * math.tau / 3
        tip = (.116 * math.cos(angle), .116 * math.sin(angle), -.46)
        triangle((0,0,-.48), tip, (0,0,-.25), (22,1,9,14))
    mesh = Mesh(vertices=vertices, triangles=indices, uvs=uvs, mode="triangle", static=True)
    mesh.arrow_vertex_count, mesh.arrow_index_count = len(vertices), len(indices)
    return mesh
