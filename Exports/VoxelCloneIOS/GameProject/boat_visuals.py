"""A riveted river skiff with a tapered bow and two hand-built paddles."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

BOAT_TEXTURE_PATH = Path(__file__).parent / "assets/textures/entity/boat/oak.png"
BOAT_TEXTURE_SIZE = (32, 32)
HULL_WIDTH, HULL_LENGTH, HULL_HEIGHT = 1.35, 1.70, .55
_PADDLES = (("port", -1.0), ("starboard", 1.0))


@lru_cache(maxsize=3)
def boat_mesh_data(role="hull"):
    vertices, uv, indices, colors = [], [], [], []

    def facet(points, shade=1.0):
        first = len(vertices)
        vertices.extend(points)
        colors.extend([(shade, shade, shade, 1.)] * len(points))
        uv.extend(((.01, .01), (.99, .01), (.99, .99), (.01, .99))[:len(points)])
        for k in range(1, len(points) - 1):
            indices.extend((first, first+k+1, first+k))

    if role == "hull":
        # Five cross sections shape the flared sides and the reverse-rake prow.
        stations = ((-.85,.29,.46), (-.60,.55,.42), (.12,.675,.40),
                    (.63,.49,.45), (.85,.12,.55))
        floor_y = .11
        for sign in (-1, 1):
            def section(z, width, height):
                return ((sign*width*.70, .01, z),
                        (sign*width, height, z),
                        (sign*(width-.055), height, z),
                        (sign*width*.63, floor_y, z))
            strips = [section(*s) for s in stations]
            for a, b in zip(strips, strips[1:]):
                for i, brightness in enumerate((.77, 1., .87)):
                    facet((a[i], b[i], b[i+1], a[i+1]), brightness)

        for (z0, w0, _), (z1, w1, _) in zip(stations, stations[1:]):
            for h, width_ratio, brightness in ((.01,.70,.65),(floor_y,.63,.94)):
                facet(((-w0*width_ratio,h,z0), (w0*width_ratio,h,z0),
                       (w1*width_ratio,h,z1), (-w1*width_ratio,h,z1)), brightness)
        for z, w, h in (stations[0], stations[-1]):
            facet(((-w*.70,.01,z), (w*.70,.01,z), (w,h,z), (-w,h,z)), .85)
        # A narrow cross bench at each seat leaves the open interior visible.
        for z, half in ((-.37,.44), (.31,.50)):
            f, b = z+.066, z-.066
            facet(((-half,.29,b),(half,.29,b),(half,.29,f),(-half,.29,f)),1.)
            facet(((-half,.29,b),(half,.29,b),(half,.24,b),(-half,.24,b)),.77)
            facet(((-half,.24,f),(half,.24,f),(half,.29,f),(-half,.29,f)),.72)
    else:
        side_by_name = dict(_PADDLES)
        if role not in side_by_name:
            raise ValueError(f"Unknown skiff part: {role}")
        side = side_by_name[role]
        # The loom widens into a flat blade, then tapers to a blunt tip.
        profile = ((-.09, .022), (.30, .022), (.48, .092),
                   (.64, .074), (.70, .015))

        def blade_section(distance, half_width):
            x = side * distance
            y = -.41 * distance
            return ((x, y-.022, -half_width), (x, y-.022, half_width),
                    (x, y+.022, half_width), (x, y+.022, -half_width))

        sections = [blade_section(distance, half_width) for distance, half_width in profile]
        for a, b in zip(sections, sections[1:]):
            for edge, sharpness in enumerate((.82, .78, 1., .78)):
                other = (edge + 1) % 4
                facet((a[edge], b[edge], b[other], a[other]), sharpness)
        facet(sections[0], .72)
        facet(sections[-1], .72)
    return tuple(map(tuple,(vertices,uv,indices,colors)))


@lru_cache(maxsize=3)
def _mesh(role):
    from ursina import Mesh
    vertices, uv, indices, colors = boat_mesh_data(role)
    return Mesh(vertices=list(vertices), uvs=list(uv), triangles=list(indices),
                colors=list(colors), mode="triangle", static=True)


@lru_cache(maxsize=1)
def _texture():
    from ursina import Texture
    return Texture(str(BOAT_TEXTURE_PATH), filtering="nearest")


def build_boat_visual(parent=None):
    from ursina import Entity, color
    from item_visuals import assign_item_model, configure_item_shader
    root = Entity(name="river_skiff", model=None, collider=None,
                  **({"parent":parent} if parent is not None else {}))
    texture = _texture()

    def part(parent_node, role):
        node = Entity(parent=parent_node, name=role, model=None, collider=None,
                      double_sided=True, texture=texture, color=color.white)
        assign_item_model(node, _mesh(role))
        configure_item_shader(node, texture)
        node.boat_mesh_role = role
        return node

    parts = [part(root, "hull")]
    pivots = []
    for role, side in _PADDLES:
        pivot = Entity(parent=root, position=(.59*side,.39,-.08),
                       model=None, collider=None)
        pivots.append(pivot)
        parts.append(part(pivot, role))
    root.boat_oars, root.boat_parts = tuple(pivots), tuple(parts)
    root.boat_texture_size = BOAT_TEXTURE_SIZE
    return root
