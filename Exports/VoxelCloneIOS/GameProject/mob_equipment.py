"""Textured gear assembled around each actor's own rig.

Each wearable uses the body's joint metadata, so animation, damage tints and
seat poses remain synchronised without individual attachment update loops.
"""

from __future__ import annotations

from functools import lru_cache
import math
from pathlib import Path

from panda3d.core import PNMImage
from ursina import Entity, Mesh, Texture, color, destroy

from gear_meshes import ARMOR_PATCH, append_box
from minecraft_mob_models import ANIM_BIPED_RIGHT_ARM, bake_mob_model
from render_shaders import create_mob_shader, create_texture_cutout_shader
from settings import ARMOR_LAYER_PATHS, ITEM_TEXTURE_DIR, ITEM_TEXTURE_PATHS


_TEXTURES: dict[str, Texture] = {}
_MESHES: dict[tuple[object, ...], Mesh] = {}
_SHADER = None


def equipment_item(species: str, *, hunter: bool = False) -> str | None:
    """Return the visible weapon for a stable mob role."""

    return {
        "skeleton": "bow",
        "piglin": "crossbow" if hunter else "golden_sword",
        "zombified_piglin": "golden_sword",
        "piglin_brute": "golden_axe",
        "wither_skeleton": "stone_sword",
    }.get(str(species))


def _texture(path: Path) -> Texture | None:
    if not path.is_file():
        return None
    key = str(path.resolve())
    if key not in _TEXTURES:
        _TEXTURES[key] = Texture(key, filtering="nearest")
    return _TEXTURES[key]


def _alive(entity: Entity | None) -> bool:
    if entity is None:
        return False
    empty = getattr(entity, "is_empty", None)
    return not callable(empty) or not empty()


def _make_mesh(vertices, uvs, triangles, colors) -> Mesh:
    mesh = Mesh(vertices=vertices, uvs=uvs, triangles=triangles,
                colors=colors, mode="triangle", static=True)
    mesh.equipment_vertex_count = len(vertices)
    return mesh


def _bounds(cuboid):
    points = [p for face in cuboid.faces for p in face.vertices]
    low = tuple(min(p[i] for p in points) for i in range(3))
    high = tuple(max(p[i] for p in points) for i in range(3))
    return low, high


def _sprite_geometry(path: Path, *, item: str, species: str = ""):
    """Expose sprite faces plus only opaque-to-transparent boundary walls."""

    image = PNMImage()
    if not image.read(str(path)):
        raise OSError(f"Could not read equipment sprite: {path}")
    width, height = image.getXSize(), image.getYSize()
    has_alpha = image.hasAlpha()
    # PNMImage exposes normalized alpha. Round back to the same 8-bit value
    # used by Pillow so the original >= 16 silhouette is unchanged.
    solid = lambda x, y: (0 <= x < width and 0 <= y < height
                          and (not has_alpha
                               or int(image.getAlpha(x, y) * 255 + 0.5) >= 16))
    vertices, uvs, triangles, colors = [], [], [], []
    if species:
        rig = bake_mob_model(species)
        hand = next(c for c in rig.cubes if c.animation_role == ANIM_BIPED_RIGHT_ARM)
        low, high = _bounds(hand)
        pivot = hand.animation_pivot
        grip = ((low[0] + high[0]) / 2, low[1] + .1, high[2] + .02)
        if item == "bow":
            palm = next(cube for cube in rig.cubes if cube.name == "hand_r")
            lo, hi = _bounds(palm)
            grip = tuple((a + b) / 2 for a, b in zip(lo, hi))

    def transform(u, v, depth):
        if not species:
            return (depth, (u - v) * 0.46, (u + v - 1.0) * 0.46)
        if item == "bow":
            # The hand grasps the curved stave near pixel (12, 7).
            # Carry its tip forward; raising the forearm brings it upright.
            du, dv = u - 12.5 / 16, v - 8.5 / 16
            tip = (-.50 * du + .866 * dv) * 1.17
            front = (.866 * du + .50 * dv) * 1.17
            return (grip[0] + depth + .12 * tip,
                    grip[1] + .31 * tip - .94 * front,
                    grip[2] + .94 * tip + .31 * front)
        if item == "crossbow":
            return (grip[0] + (u - .5) * .81,
                    grip[1] + (v - .32) * .81, grip[2] + depth)
        du, dv = u - .24, v - .24
        diagonal = .83 / math.sqrt(2)
        return (grip[0] + (du - dv) * diagonal,
                grip[1] + (du + dv) * diagonal, grip[2] + depth)

    def quad(points, texcoords):
        start = len(vertices)
        vertices.extend(transform(*point) for point in points)
        uvs.extend(texcoords)
        # Double-sided geometry keeps cutout silhouettes visible from
        # either hand-facing side, including mirrored world transforms.
        triangles.extend((start, start + 2, start + 1,
                          start, start + 3, start + 2,
                          start, start + 1, start + 2,
                          start, start + 2, start + 3))
        colors.extend(((*pivot, ANIM_BIPED_RIGHT_ARM)
                       if species else (1.0, 1.0, 1.0, 1.0),) * 4)

    depth = 1.0 / 32.0
    for z in (-depth, depth):
        quad(((0, 0, z), (1, 0, z), (1, 1, z), (0, 1, z)),
             ((0, 0), (1, 0), (1, 1), (0, 1)))
    for y in range(height):
        for x in range(width):
            if not solid(x, y):
                continue
            x0, x1 = x / width, (x + 1) / width
            y0, y1 = 1 - (y + 1) / height, 1 - y / height
            uv = ((x + 0.5) / width, 1 - (y + 0.5) / height)
            for dx, dy, edge in (
                (-1, 0, ((x0, y0), (x0, y1))),
                (1, 0, ((x1, y1), (x1, y0))),
                (0, -1, ((x0, y1), (x1, y1))),
                (0, 1, ((x1, y0), (x0, y0))),
            ):
                if solid(x + dx, y + dy):
                    continue
                a, b = edge
                quad(((*a, -depth), (*b, -depth),
                      (*b, depth), (*a, depth)), (uv,) * 4)
    return vertices, uvs, triangles, colors


@lru_cache(maxsize=None)
def armor_geometry(species: str, piece: str):
    """Fit caps, plates, cuffs and boots to existing joints on this species."""
    outfit = {
        "helmet": (("head", "helmet", .67, .18),),
        "chestplate": (("torso", "chestplate", .91, .03),
                       ("arm_l", "sleeve", .47, .24), ("arm_r", "sleeve", .47, .24)),
        "leggings": (("torso", "waist", .21, -.37),
                     ("leg_l", "leg", .79, .09), ("leg_r", "leg", .79, .09)),
        "boots": (("leg_l", "boot", .46, -.26), ("leg_r", "boot", .46, -.26)),
    }
    if piece not in outfit:
        raise ValueError(f"Unknown armor piece: {piece}")
    rig = {c.name: c for c in bake_mob_model(species).cubes}
    vertices, triangles, uvs, colors = [], [], [], []
    for joint, patch, stretch, offset in outfit[piece]:
        body = rig.get(joint) or (rig.get("body") if joint == "torso" else None)
        if body is None:
            continue
        low, high = _bounds(body)
        dx, dy, dz = (hi - lo for lo, hi in zip(low, high))
        center = ((low[0] + high[0]) / 2, (low[1] + high[1]) / 2 + dy * offset,
                  (low[2] + high[2]) / 2)
        size = (dx + .055, dy * stretch, dz + .055)
        previous = len(vertices)
        append_box(vertices, triangles, uvs, center, size, ARMOR_PATCH[patch], (64, 32))
        colors.extend([(*body.animation_pivot, body.animation_role)] * (len(vertices) - previous))
    return tuple(vertices), tuple(uvs), tuple(triangles), tuple(colors)


def _mesh_entity(parent, mesh, texture, name):
    global _SHADER
    if _SHADER is None:
        _SHADER = create_mob_shader()
    entity = Entity(parent=parent, name=name, model=None,
                    texture=texture, shader=_SHADER, collider=None,
                    color=color.white)
    entity.model = mesh.instanceTo(entity)
    entity.equipment_mesh = mesh
    return entity


def create_mob_equipment(
    parent: Entity, species: str, *, hunter: bool = False,
    armor_material: str | None = None,
) -> list[Entity]:
    """Create weapon and worn armor roots; caller owns their destruction.

    Missing optional texture files omit that item until the asset build is
    complete.  Piglin brutes retain their distinctive native outfit, and
    zombified Piglins never wear armor, including explicit material overrides.
    """

    if not _alive(parent):
        return []
    result = []
    item = equipment_item(species, hunter=hunter)
    if item is not None:
        path = Path(ITEM_TEXTURE_PATHS.get(item, ITEM_TEXTURE_DIR / f"{item}.png"))
        texture = _texture(path)
        if texture is not None:
            cache_key = ("weapon", item, species, str(path), path.stat().st_mtime_ns)
            if cache_key not in _MESHES:
                _MESHES[cache_key] = _make_mesh(*_sprite_geometry(path, item=item,
                                                                 species=species))
            entity = _mesh_entity(parent, _MESHES[cache_key], texture, f"held_{item}")
            entity.equipment_item = item
            result.append(entity)
    if armor_material is None and species == "piglin":
        armor_material = "golden"
    if armor_material and species != "zombified_piglin":
        material = "golden" if armor_material == "gold" else armor_material
        pieces = ("helmet", "chestplate")
        if material == "iron":
            pieces += ("leggings", "boots")
        for piece in pieces:
            layer = 2 if piece == "leggings" else 1
            path = ARMOR_LAYER_PATHS.get(f"{material}_layer_{layer}")
            texture = _texture(Path(path)) if path is not None else None
            if texture is None:
                continue
            cache_key = ("armor", species, piece)
            if cache_key not in _MESHES:
                _MESHES[cache_key] = _make_mesh(*armor_geometry(species, piece))
            entity = _mesh_entity(parent, _MESHES[cache_key], texture,
                                  f"worn_{material}_{piece}")
            entity.equipment_item = f"{material}_{piece}"
            result.append(entity)
    return result


def clear_mob_equipment(parent: Entity) -> None:
    for entity in getattr(parent, "mob_equipment", ()):
        if _alive(entity):
            entity.enabled = False
            destroy(entity)
    parent.mob_equipment = []


def sync_mob_equipment(parent: Entity, species: str, *, hunter: bool = False,
                       armor_material: str | None = None) -> list[Entity]:
    """Replace all previous equipment when a pooled mob changes species."""

    clear_mob_equipment(parent)
    equipment = create_mob_equipment(parent, species, hunter=hunter,
                                     armor_material=armor_material)
    parent.mob_equipment = equipment
    return equipment


def create_blaze_rod_projectile(parent: Entity | None = None) -> Entity:
    """An extruded ember wand with a flame effect."""

    from burning_visuals import MobBurningVisual

    kwargs = {"parent": parent} if parent is not None else {}
    root = Entity(name="burning_blaze_rod", model=None, collider=None,
                  enabled=False, **kwargs)
    path = Path(ITEM_TEXTURE_PATHS["blaze_rod"])
    texture = _texture(path)
    if texture is not None:
        key = ("blaze_projectile", str(path), path.stat().st_mtime_ns)
        if key not in _MESHES:
            _MESHES[key] = _make_mesh(*_sprite_geometry(path, item="blaze_rod"))
        rod = Entity(parent=root, name="blaze_rod", model=None,
                     shader=create_texture_cutout_shader(), texture=texture,
                     color=color.white, collider=None)
        rod.model = _MESHES[key].instanceTo(rod)
        rod.set_shader_input("mob_brightness", 1.0)
    else:
        rod = Entity(parent=root, name="blaze_rod", model="cube", collider=None,
                     scale=(0.1, 0.1, 0.65), color=color.rgba32(255, 203, 52, 255),
                     shader=create_texture_cutout_shader())
        rod.set_shader_input("mob_brightness", 1.0)
    fire = MobBurningVisual(root, height=0.6, width=0.38, enabled=True)
    fire.root.position = (0.0, -0.3, 0.0)
    # Ursina's default unlit shader requires GLSL 130/140, while the macOS
    # CocoaGL compatibility renderer exposes GLSL 120.  Use the same supported
    # cutout pipeline as the rod.  Each animation frame is its own complete
    # texture, so no atlas transform is needed for these crossed flame quads.
    flame_shader = create_texture_cutout_shader()
    for panel in fire.panels:
        panel.entity.shader = flame_shader
        panel.entity.set_shader_input("mob_brightness", 1.0)
        panel.entity.set_shader_input("atmosphere_light_color", (1.0, 1.0, 1.0, 1.0))
    root.fire_visual = fire
    return root


def update_blaze_rod_projectile(entity: Entity, dt: float) -> None:
    fire = getattr(entity, "fire_visual", None)
    if _alive(entity) and entity.enabled and fire is not None:
        fire.update(max(0.0, float(dt)))


create_blaze_rod_visual = create_blaze_rod_projectile


def create_wither_skull_projectile(parent: Entity | None = None) -> Entity:
    """Build the forked obsidian projectile used by the floating boss."""
    kwargs = {"parent": parent} if parent is not None else {}
    root = Entity(name="wither_skull_projectile", model=None, collider=None,
                  enabled=False, **kwargs)
    for position, size, tint in (
        ((0, 0, 0), (.29, .23, .39), (56, 49, 78)),
        ((-.11, .13, -.09), (.08, .14, .18), (111, 85, 142)),
        ((.11, .13, -.09), (.08, .14, .18), (111, 85, 142)),
        ((0, 0, .20), (.13, .08, .05), (147, 253, 229)),
    ):
        Entity(parent=root, model="cube", position=position, scale=size,
               color=color.rgba32(*tint, 255), collider=None)
    return root
