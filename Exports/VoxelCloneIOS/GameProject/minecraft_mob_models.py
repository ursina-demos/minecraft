"""Bake the project's creature shapes for rendering, targeting and equipment."""

from dataclasses import dataclass
from functools import lru_cache

from mob_blueprints import BLUEPRINT_BY_KEY

MODEL_KEYS = frozenset(BLUEPRINT_BY_KEY) | {"wolf_angry"}
ANIM_BIPED_RIGHT_ARM = 2.0
Vec3 = tuple[float, float, float]


@dataclass(frozen=True)
class BakedFace:
    vertices: tuple
    uvs: tuple


@dataclass(frozen=True)
class BakedCube:
    name: str
    faces: tuple
    animation_pivot: Vec3
    animation_role: float


@dataclass(frozen=True)
class BakedMobModel:
    cubes: tuple
    bounds_min: Vec3
    bounds_max: Vec3

    @property
    def cube_count(self):
        return len(self.cubes)


# Swatches are always stored left-to-right, starting at the top of the atlas.
def swatch_uvs(index):
    x, y = index % 8 * 8, index // 8 * 8
    u0, u1 = (x + .5) / 64, (x + 7.5) / 64
    v0, v1 = 1 - (y + 7.5) / 64, 1 - (y + .5) / 64
    return ((u0, v0), (u1, v0), (u1, v1), (u0, v1))


def box_faces(center, size, index):
    lo = [a - b * .5 for a, b in zip(center, size)]
    hi = [a + b * .5 for a, b in zip(center, size)]
    x, y, z = lo
    X, Y, Z = hi
    corners = ((x,y,z), (X,y,z), (X,Y,z), (x,Y,z),
               (x,y,Z), (X,y,Z), (X,Y,Z), (x,Y,Z))
    indices = ((0,3,2,1), (4,5,6,7), (0,4,7,3), (1,2,6,5), (0,1,5,4), (3,7,6,2))
    uvs = swatch_uvs(index)
    return tuple(BakedFace(tuple(corners[i] for i in face), uvs) for face in indices)


def _joint(species, part, by_name):
    name = part.name
    prefix, _, suffix = name.partition("_")
    parent = {"boot": "leg_", "hand": "arm_", "root": "leg_"}.get(prefix, prefix + "_") + suffix
    if name.startswith(("arm_band_", "leg_band_")):
        parent = prefix + "_" + name[-1]
    limb_roles = {"arm_r":2, "arm_l":3, "leg_r":4, "leg_l":5,
                  "leg_br":6, "leg_bl":7, "leg_fr":8, "leg_fl":9,
                  "wing_r":14, "wing_l":15}
    if species == "enderman" and name.startswith(("leg_", "shin_", "boot_")):
        # Distinguish the shins for the folded seat pose. Standing uses ordinary leg roles.
        side = name[-1]
        hip = by_name["leg_" + side]
        x, y, z = hip.center
        role = 34 if name in ("leg_r", "leg_l") else 36
        return role + int(side == "l"), (x, y + hip.size[1] / 2, z)
    if species == "creeper" and parent.startswith("leg_"):
        limb = by_name[parent]
        x, y, z = limb.center
        role = 4 if parent in ("leg_fr", "leg_bl") else 5
        return role, (x, y + limb.size[1] / 2, z)
    if species == "shulker":
        return (24 if name in ("lid", "crest") else 25 if name == "head" else 0), part.center
    if species == "silverfish":
        return 26 + (int(name[-1]) if name.startswith("segment") else 0), part.center
    if species == "spider" and name.startswith("leg_"):
        side, step = name[-2], int(name[-1])
        return 16 + (3 - step) * 2 + int(side == "l"), part.center
    if parent in limb_roles:
        rest = by_name[parent]
        role = limb_roles[parent]
        if species == "iron_golem" and 2 <= role <= 5:
            role += 8
        x, y, z = rest.center
        return role, (x, y + rest.size[1] * .5, z)
    if "head" in by_name and (name in {"head", "visor", "brow", "bill", "peak", "nose", "jaw"} or
                              name.startswith(("eye_", "fin_", "ear_", "horn_", "vent_"))):
        return 1, by_name["head"].center
    return 0, part.center


@lru_cache(maxsize=None)
def bake_mob_model(key):
    blueprint = BLUEPRINT_BY_KEY["wolf" if key == "wolf_angry" else key]
    by_name = {part.name: part for part in blueprint.parts}
    scale = blueprint.scale
    cubes = []
    for index, part in enumerate(blueprint.parts):
        role, pivot = _joint(blueprint.key, part, by_name)
        center = tuple(v * scale for v in part.center)
        size = tuple(v * scale for v in part.size)
        cubes.append(BakedCube(part.name, box_faces(center, size, index),
                               tuple(v * scale for v in pivot), float(role)))
    return BakedMobModel(tuple(cubes),
        tuple(min((p.center[i] - p.size[i] / 2) * scale for p in blueprint.parts) for i in range(3)),
        tuple(max((p.center[i] + p.size[i] / 2) * scale for p in blueprint.parts) for i in range(3)))


def build_end_dragon_visual(parent, *, texture=None, shader=None):
    """Assemble separate articulated meshes around world-space hinge points."""
    from ursina import Entity, Mesh
    from render_shaders import create_mob_shader, initialize_mob_shader_inputs

    initialize_mob_shader_inputs(parent)
    shader = shader or create_mob_shader()
    root = Entity(parent=parent, name="river_drake")
    nodes, pivots = {}, {}
    for index, piece in enumerate(BLUEPRINT_BY_KEY["ender_dragon"].parts):
        name = piece.name
        x, y, z = piece.center
        joint_parent = None
        if name.startswith("wing_") or name.startswith("tip_"):
            sign = 1 if x > 0 else -1
            x -= sign * piece.size[0] * .5
            if name.startswith("tip_"):
                joint_parent = "wing_" + name[-1]
        elif name == "snout" or name.startswith(("fin_", "eye_")):
            joint_parent = "head"
        elif name.startswith("tail"):
            segment = int(name[4:])
            z += piece.size[2] * .48
            joint_parent = f"tail{segment - 1}" if segment else None
        hinge = (x, y, z)
        pivots[name] = hinge
        origin = pivots[joint_parent] if joint_parent else (0, 0, 0)
        local_hinge = tuple(p-o for p,o in zip(hinge, origin))
        offset = tuple(p-o for p,o in zip(piece.center, hinge))
        vertices, uvs, triangles = [], [], []
        for face in box_faces(offset, piece.size, index):
            start = len(vertices)
            vertices.extend(face.vertices)
            uvs.extend(face.uvs)
            triangles.extend(start+i for i in (0,2,1,0,3,2))
        mesh = Mesh(vertices=vertices, triangles=triangles, uvs=uvs,
                    colors=[(0,0,0,0)] * len(vertices), mode="triangle", static=True)
        node = Entity(parent=nodes[joint_parent] if joint_parent else root, name=name,
                      position=local_hinge, model=mesh, shader=shader)
        if texture is not None:
            node.texture = texture
        node.clear_transparency()
        mesh.clear_transparency()
        nodes[name] = node
    return root, nodes
