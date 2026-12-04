"""Shared-mesh voxel mobs with staggered AI and a tiny entity budget.

Each species owns one reusable Mesh.  Every active mob is a single Entity, so
adding many species does not reintroduce the per-limb/per-frame overhead of the
old prototype. Creature model sheets are shared with collision and equipment.
"""

from __future__ import annotations

import json
import heapq
import math
import random
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterable, Mapping

from ursina import Entity, Mesh, Texture, camera, color, time, destroy

import settings as game_settings
from block_types import (
    AIR,
    COBWEB,
    FIRE,
    LAVA,
    NETHER_PORTAL,
    RAIL,
    WATER,
    SPAWNER,
    get_block_type,
    is_occluding_block,
    is_solid_block,
)
from explosives import ExplosionDamageEvent, RadialDamageTarget
from mob_blueprints import (
    BLUEPRINT_BY_KEY,
    BLUEPRINTS,
    MobBlueprint,
)
from gear_meshes import make_arrow_mesh
from minecraft_mob_models import MODEL_KEYS, bake_mob_model
from render_shaders import (
    create_arrow_shader, create_mob_shader, create_vertex_color_shader,
    initialize_mob_shader_inputs,
)
from villager_reputation import VillagerReputationRecord
from villagers import (
    ConversationCoordinator,
    ConversationEvent,
    VillagerPresence,
    VillagerProfile,
    assign_villager_profile,
    profession_by_key,
)
from voxel_raycast import voxel_dda
from settings import (
    CHUNK_HEIGHT,
    CHUNK_SIZE_X,
    CHUNK_SIZE_Z,
    CREEPER_CANCEL_DISTANCE,
    CREEPER_EXPLOSION_RADIUS,
    CREEPER_FUSE_DISTANCE,
    CREEPER_FUSE_SECONDS,
    CREEPER_MAX_DAMAGE,
    MOB_AI_INTERVAL,
    MOB_BEHIND_SPAWN_CONE_DEGREES,
    MOB_BEHIND_SPAWN_MIN_DISTANCE,
    MOB_COUNT,
    MOB_HOSTILE_AGGRO_DISTANCE,
    MOB_HOSTILE_SPEED,
    MOB_MAX_DROP,
    MOB_MAX_SPAWN_DISTANCE,
    MOB_MAX_STEP,
    MOB_MIN_SPAWN_DISTANCE,
    MOB_PASSIVE_SPEED,
    MOB_REPOSITION_DISTANCE,
    MOB_SPAWNS_PER_FRAME,
    MOB_TURN_SPEED,
    MOB_WALK_BLEND_SPEED,
    PORTAL_COOLDOWN_SECONDS,
    SKELETON_ARROW_DAMAGE,
    SKELETON_ARROW_SPEED,
    SKELETON_SHOOT_MAX_DISTANCE,
    SKELETON_SHOOT_MIN_DISTANCE,
    SKELETON_SHOT_COOLDOWN,
    VILLAGER_COUNT,
    ZOMBIE_HIT_COOLDOWN,
    ZOMBIE_HIT_DAMAGE,
    ZOMBIE_HIT_DISTANCE,
    WORLD_SEED,
)

if TYPE_CHECKING:
    from piglin_barter import PiglinBarter
    from player_controller import VoxelPlayer
    from ui import GameUI
    from world import VoxelWorld

RGBA = tuple[float, float, float, float]
Vec3 = tuple[float, float, float]
MOB_SKIN_DIR = Path(__file__).resolve().parent / "assets" / "textures" / "mobs"
MOB_SKIN_MANIFEST = MOB_SKIN_DIR / "manifest.json"
WHITE: RGBA = (1.0, 1.0, 1.0, 1.0)
ARROW_TEXTURE_PATH = Path(
    getattr(
        game_settings,
        "PROJECTILE_ARROW_PATH",
        getattr(
            game_settings,
            "ARROW_TEXTURE_PATH",
            Path(__file__).resolve().parent
            / "assets" / "textures" / "projectiles" / "arrow.png",
        ),
    )
)

# A golem remembers its attacker for a limited time after each hit.
IRON_GOLEM_ANGER_MIN_SECONDS = 20.0
IRON_GOLEM_ANGER_MAX_SECONDS = 39.0
IRON_GOLEM_AGGRO_DISTANCE = 32.0
IRON_GOLEM_HIT_DISTANCE = 2.05
IRON_GOLEM_HIT_COOLDOWN = 1.0
IRON_GOLEM_ATTACK_TICKS = 10.0

# Endermen use the hostile spawn budget, but remain neutral until the player
# looks directly at their face or attacks them.  Keeping these values in the
# mob layer mirrors the existing golem/creeper constants without expanding the
# public settings contract.
ENDERMAN_ANGER_MIN_SECONDS = 20.0
ENDERMAN_ANGER_MAX_SECONDS = 39.0
ENDERMAN_STARE_SECONDS = 0.30
ENDERMAN_STARE_DISTANCE = 32.0
ENDERMAN_HIT_DISTANCE = 1.85
ENDERMAN_HIT_COOLDOWN = 1.0
ENDERMAN_HIT_DAMAGE = 7
ENDERMAN_TELEPORT_COOLDOWN = 0.75
ENDERMAN_TELEPORT_FAILURE_COOLDOWN = 0.20
ENDERMAN_TELEPORT_MIN_RADIUS = 4.0
ENDERMAN_TELEPORT_MAX_RADIUS = 16.0
ENDERMAN_TELEPORT_ATTEMPTS = 24
ENDERMAN_WATER_DAMAGE_INTERVAL = 0.50
ENDERMAN_WATER_DAMAGE = 1

SPIDER_HIT_DISTANCE = 1.5
SPIDER_HIT_COOLDOWN = 1.0
SPIDER_HIT_DAMAGE = 2
SPIDER_CLIMB_SPEED = 1.6
SPIDER_WIDTH = 1.4
SPIDER_HEIGHT = 0.9
SILVERFISH_HIT_DISTANCE = 0.85
SILVERFISH_HIT_COOLDOWN = 1.0
SILVERFISH_HIT_DAMAGE = 1
SILVERFISH_WIDTH = 0.4
SILVERFISH_HEIGHT = 0.3
WOLF_HIT_DISTANCE = 1.4
WOLF_HIT_COOLDOWN = 1.0
WOLF_HIT_DAMAGE = 4
MOB_COBWEB_MOVE_MULTIPLIER = 0.25
MOB_COBWEB_MAX_FALL_SPEED = 0.40
MOB_COBWEB_MAX_RISE_SPEED = 0.50

# Nether-native combat is intentionally kept in the shared mob manager: the
# same pool, damage adapter, audio hook and dimension parking rules therefore
# apply to these species instead of creating a second Nether-only simulation.
NEUTRAL_NETHER_MOB_KEYS = frozenset(("piglin", "zombified_piglin"))
# Neutral Piglins keep their existing hunting/retaliation rules.  The hostile
# blueprint flag includes the other monsters; these two never hunt villagers.
VILLAGER_HUNT_EXCLUDED_KEYS = frozenset(("enderman", "creeper", "shulker", "ender_dragon", "silverfish"))
NETHER_ANGER_MIN_SECONDS = 20.0
NETHER_ANGER_MAX_SECONDS = 39.0
NETHER_GROUP_ANGER_RADIUS = 16.0
NETHER_MELEE_RULES: dict[str, tuple[float, float, int, str]] = {
    # distance, cooldown, damage, damage-source label
    "piglin": (1.45, 1.05, 4, "Piglin strike"),
    "piglin_brute": (1.65, 1.0, 10, "Piglin Brute axe"),
    "wither_skeleton": (1.7, 1.0, 8, "Wither Skeleton sword"),
    "zombified_piglin": (1.45, 1.00, 5, "Zombified Piglin strike"),
    "hoglin": (1.85, 1.15, 6, "Hoglin charge"),
    "zoglin": (1.85, 1.05, 7, "Zoglin charge"),
    "magma_cube": (1.35, 1.10, 4, "Magma Cube leap"),
}
MOB_FIRE_IMMUNE_KEYS = frozenset(
    ("zombified_piglin", "magma_cube", "strider", "blaze", "wither_skeleton", "wither")
)
MAGMA_CUBE_HOP_SECONDS = 0.58
MAGMA_CUBE_HOP_MIN_COOLDOWN = 0.78
MAGMA_CUBE_HOP_MAX_COOLDOWN = 1.45
BLAZE_SHOOT_MIN_DISTANCE = 0.0
BLAZE_SHOOT_MAX_DISTANCE = 16.0
BLAZE_SHOT_COOLDOWN = 2.35
BLAZE_FIREBALL_SPEED = 7.2
BLAZE_FIREBALL_DAMAGE = 5
BLAZE_FIRE_SECONDS = 4.0
BLAZE_HOVER_HEIGHT = 0.42
BLAZE_HOVER_AMPLITUDE = 0.16
HOGLIN_CONVERSION_SECONDS = 15.0
PIGLIN_CONVERSION_SECONDS = 15.0

# Vanilla-style lightweight combat/spawn rules.  These remain local to the mob
# layer so older settings modules and portable builds keep working unchanged.
MOB_HURT_FLASH_SECONDS = 0.20
# A drop adapter is invoked at most once for a death.  Retrying an opaque
# callback is unsafe because it may have spawned some or all pickups before
# raising; a second call could duplicate loot.
MOB_DROP_MAX_ATTEMPTS = 1
MOB_SUN_DAMAGE_INTERVAL = 1.0
MOB_DAYLIGHT_BURN_BRIGHTNESS = 0.62
MOB_DAYLIGHT_FIRE_SECONDS = 2.0
MOB_LAVA_FIRE_SECONDS = 8.0
MOB_LAVA_DAMAGE_INTERVAL = 0.5
MOB_LAVA_DAMAGE = 4
MOB_EXPLOSION_IMPULSE_SECONDS = 0.12
MOB_EXPLOSION_IMPULSE_SUBSTEP = 0.20
# Gameplay invariants, not data-driven tuning: these species can still burn
# after touching lava or another future fire source, but direct daylight must
# never ignite them even if a blueprint is accidentally changed later.
MOB_DAYLIGHT_FIRE_IMMUNE_KEYS = frozenset(("creeper", "enderman", "spider"))
MOB_IDLE_SOUND_MIN_SECONDS = 5.0
MOB_IDLE_SOUND_MAX_SECONDS = 16.0
MOB_MIN_SPAWN_HORIZONTAL_SEPARATION = 1.85
MOB_MIN_SPAWN_VERTICAL_SEPARATION = 2.5
MOB_CAVE_BEHIND_CANDIDATE_COUNT = 32
MOB_CAVE_CANDIDATE_COUNT = 48
MOB_CAVE_SURFACE_MARGIN = 3
MOB_CAVE_SEARCH_OFFSETS: tuple[tuple[int, int], ...] = tuple(
    sorted(
        (
            (dx, dz)
            for dx in range(-3, 4)
            for dz in range(-3, 4)
        ),
        key=lambda offset: (
            offset[0] * offset[0] + offset[1] * offset[1],
            offset[0],
            offset[1],
        ),
    )
)
MOB_PORTAL_EXIT_MIN_DISTANCE = 0.75
MOB_PORTAL_EXIT_MAX_DISTANCE = 2.5


@dataclass(frozen=True, slots=True)
class MobHit:
    state: "MobState"
    distance: float
    projectile: object | None = None


@dataclass(frozen=True, slots=True)
class MobDropEvent:
    """One at-most-once request for the item layer to roll a species' loot."""

    species: str
    display_name: str
    position: Vec3
    dimension: str
    cause: str
    source: object | None = None
    size: int = 1
    carried_block: int = AIR
    equipment: tuple[str, ...] = ()


MobDropHandler = Callable[[MobDropEvent], object]


@dataclass(slots=True)
class MobState:
    entity: Entity
    blueprint: MobBlueprint
    rng: random.Random
    spawn_slot: int
    desired_yaw: float
    target_feet_y: float
    ai_remaining: float
    moving: bool = False
    walk_phase: float = 0.0
    walk_amount: float = 0.0
    health: int = 10
    home: tuple[float, float] | None = None
    action_cooldown: float = 0.0
    fuse_remaining: float = -1.0
    respawn_delay: float = 0.0
    age_ticks: float = 0.0
    anger_remaining: float = 0.0
    enderman_stare_elapsed: float = 0.0
    enderman_teleport_cooldown: float = 0.0
    enderman_water_damage_cooldown: float = 0.0
    enderman_carried_block: int = AIR
    enderman_block_cooldown: float = 10.0
    enderman_block_origin: tuple[str, int, int, int] | None = None
    enderman_block_visual: object | None = None
    piglin_barter: PiglinBarter | None = None
    hop_cooldown: float = 0.0
    hop_remaining: float = 0.0
    attack_ticks_remaining: float = 0.0
    hurt_flash_remaining: float = 0.0
    death_delay_remaining: float = 0.0
    death_started: bool = False
    drop_emitted: bool = False
    pending_drop: MobDropEvent | None = None
    drop_attempts: int = 0
    sun_damage_cooldown: float = 0.0
    burning_in_sun: bool = False
    burning: bool = False
    fire_remaining: float = 0.0
    lava_damage_cooldown: float = 0.0
    idle_sound_remaining: float = MOB_IDLE_SOUND_MIN_SECONDS
    villager_resident_index: int | None = None
    villager_data: VillagerProfile | None = None
    villager_reputation_id: str | None = None
    villager_identity_dimension: str | None = None
    spawned_in_cave: bool = False
    portal_contact_elapsed: float = 0.0
    portal_cooldown: float = 0.0
    pending_dimension: str | None = None
    resident_dimension: str = "overworld"
    native_dimension: str | None = None
    native_blueprint_key: str | None = None
    conversion_elapsed: float = 0.0
    preserve_on_respawn: bool = False
    stored_position: tuple[float, float, float] | None = None
    portal_exit_position: tuple[float, float, float] | None = None
    magma_size: int = 2
    generation: int = 0
    dynamic_spawn: bool = False
    combat_target: "MobState | None" = None
    combat_target_generation: int = -1
    equipment: list[Entity] | None = None
    villager_sleeping: bool = False
    villager_sleep_walking: bool = False
    villager_sleep_wake_position: tuple[float, float, float] | None = None
    shulker_open: float = 0.0
    shulker_anchor: tuple[float, float, float] | None = None
    wolf_angry_visual: bool = False
    silverfish_waypoint: Vec3 | None = None
    silverfish_goal: tuple[int, int, int] | None = None
    # The fleet owns attachment and save data; the actor keeps only its live
    # seat reference. These are fields because MobState deliberately uses slots.
    _boat_passenger_controller: object | None = None
    _boat_passenger_id: str | None = None

    @property
    def villager_profile(self) -> VillagerProfile | None:
        """Expose the manager-owned profile without creating a second identity.

        ``villager_data`` remains the single stored value.  The alias is the
        public state-level hook consumed by interaction/trading code, so its
        profession, conversations and trade ledger all address the same
        deterministic villager ID.
        """

        return self.villager_data

    @villager_profile.setter
    def villager_profile(self, profile: VillagerProfile | None) -> None:
        self.villager_data = profile


@dataclass(slots=True)
class ArrowState:
    entity: Entity
    velocity: tuple[float, float, float] = (0.0, 0.0, 0.0)
    lifetime: float = 0.0
    owner: MobState | None = None
    target: MobState | None = None
    target_generation: int = -1
    species: str = "skeleton"


@dataclass(slots=True)
class BlazeFireballState:
    entity: Entity
    velocity: tuple[float, float, float] = (0.0, 0.0, 0.0)
    lifetime: float = 0.0
    species: str = "blaze"
    rod_visual: Entity | None = None
    skull_visual: Entity | None = None
    owner: MobState | None = None
    target: MobState | None = None
    target_generation: int = -1


def _has_direct_sky(
    world: object,
    world_x: float,
    head_y: float,
    world_z: float,
) -> bool:
    """Return whether an occluding block shades a mob from the open sky."""

    voxel_x = math.floor(world_x)
    voxel_z = math.floor(world_z)
    first_y = max(0, math.floor(head_y) + 1)
    get_block = getattr(world, "get_block")
    for voxel_y in range(first_y, CHUNK_HEIGHT):
        if is_occluding_block(get_block(voxel_x, voxel_y, voxel_z)):
            return False
    return True


def _find_cave_feet_y(
    world: object,
    world_x: float,
    world_z: float,
    surface_feet_y: float,
    *,
    clearance: int = 2,
) -> float | None:
    """Find the highest roofed, dry walkable cave cell below the surface."""

    voxel_x = math.floor(world_x)
    voxel_z = math.floor(world_z)
    maximum_feet = math.floor(surface_feet_y) - MOB_CAVE_SURFACE_MARGIN
    generator = getattr(world, "generator", None)
    surface_height = getattr(generator, "surface_height", None)
    if callable(surface_height):
        # Tree leaves and village roofs can be the world's highest solid cell;
        # the terrain height keeps the shaded ground below them from being
        # misclassified as a cave.
        maximum_feet = min(
            maximum_feet,
            int(surface_height(voxel_x, voxel_z)) - 2,
        )
    maximum_feet = min(maximum_feet, CHUNK_HEIGHT - max(2, clearance) - 1)
    get_block = getattr(world, "get_block")
    for feet_y in range(maximum_feet, 1, -1):
        if not is_solid_block(get_block(voxel_x, feet_y - 1, voxel_z)):
            continue
        if any(
            get_block(voxel_x, feet_y + offset, voxel_z) != AIR
            for offset in range(clearance)
        ):
            continue
        if _has_direct_sky(
            world,
            world_x,
            feet_y + max(1.0, clearance - 0.1),
            world_z,
        ):
            continue
        return float(feet_y)
    return None


def _find_nearby_walkable_feet_y(
    world: object,
    world_x: float,
    world_z: float,
    reference_feet_y: float,
    *,
    clearance: int = 2,
) -> float | None:
    """Resolve a one-block step or two-block drop without jumping onto roofs."""

    voxel_x = math.floor(world_x)
    voxel_z = math.floor(world_z)
    base_y = round(reference_feet_y)
    get_block = getattr(world, "get_block")
    for delta in (1, 0, -1, -2):
        feet_y = base_y + delta
        if feet_y <= 0 or feet_y + clearance >= CHUNK_HEIGHT:
            continue
        if not is_solid_block(get_block(voxel_x, feet_y - 1, voxel_z)):
            continue
        if all(
            get_block(voxel_x, feet_y + offset, voxel_z)
            in (AIR, NETHER_PORTAL, RAIL, COBWEB)
            for offset in range(clearance)
        ):
            return float(feet_y)
    return None


def _find_lava_surface_feet_y(
    world: object,
    world_x: float,
    world_z: float,
    *,
    start_y: int = CHUNK_HEIGHT - 2,
    clearance: int = 2,
) -> float | None:
    """Find an exposed lava surface that can support a naturally spawned Strider.

    Ordinary surface queries deliberately ignore liquid and return the solid
    ocean floor.  A Strider instead treats the top lava voxel as support, while
    still requiring its complete body volume above the liquid to be clear.
    """

    voxel_x = math.floor(world_x)
    voxel_z = math.floor(world_z)
    get_block = getattr(world, "get_block")
    maximum = min(CHUNK_HEIGHT - max(2, clearance) - 1, int(start_y))
    for support_y in range(maximum, 0, -1):
        if get_block(voxel_x, support_y, voxel_z) != LAVA:
            continue
        feet_y = support_y + 1
        if all(
            get_block(voxel_x, feet_y + offset, voxel_z)
            in (AIR, NETHER_PORTAL, RAIL, COBWEB)
            for offset in range(clearance)
        ):
            return float(feet_y)
    return None


def _find_strider_walkable_feet_y(
    world: object,
    world_x: float,
    world_z: float,
    reference_feet_y: float,
    *,
    clearance: int = 2,
) -> float | None:
    """Resolve nearby lava support first, with solid ground as a portal fallback."""

    voxel_x = math.floor(world_x)
    voxel_z = math.floor(world_z)
    base_y = round(reference_feet_y)
    get_block = getattr(world, "get_block")
    for delta in (1, 0, -1, -2):
        feet_y = base_y + delta
        if feet_y <= 0 or feet_y + clearance >= CHUNK_HEIGHT:
            continue
        if get_block(voxel_x, feet_y - 1, voxel_z) != LAVA:
            continue
        if all(
            get_block(voxel_x, feet_y + offset, voxel_z)
            in (AIR, NETHER_PORTAL, RAIL, COBWEB)
            for offset in range(clearance)
        ):
            return float(feet_y)
    return _find_nearby_walkable_feet_y(
        world,
        world_x,
        world_z,
        reference_feet_y,
        clearance=clearance,
    )


def _structure_local_offset(
    plan: object,
    world_x: int,
    world_z: int,
) -> tuple[int, int]:
    """Invert a Nether structure plan's quarter-turn around its centre."""

    dx = int(world_x) - int(getattr(plan, "center_x"))
    dz = int(world_z) - int(getattr(plan, "center_z"))
    turn = int(getattr(plan, "yaw", 0)) & 3
    if turn == 1:
        return dz, -dx
    if turn == 2:
        return -dx, -dz
    if turn == 3:
        return -dz, dx
    return dx, dz


def _nether_structure_kind_at(
    generator: object,
    world_x: int,
    world_z: int,
) -> str | None:
    """Return the generated structure whose real horizontal footprint owns a cell.

    ``nearest_structure_center`` alone describes a circle, while the rendered
    fortress is a cross and the bastion is a rotated rectangle.  Matching the
    actual templates keeps structure-only mobs on structure blocks and includes
    the fortress's outer bridge cells.  The legacy centre query remains a
    compatibility fallback for lightweight world adapters used by integrations.
    """

    plans_in_bounds = getattr(generator, "structure_plans_in_bounds", None)
    if callable(plans_in_bounds):
        try:
            plans = plans_in_bounds(world_x, world_x, world_z, world_z)
        except (TypeError, ValueError):
            plans = ()
        matches: list[tuple[int, str]] = []
        for plan in plans or ():
            kind = str(getattr(plan, "kind", "")).strip().lower()
            if kind not in {"fortress", "bastion"}:
                continue
            local_x, local_z = _structure_local_offset(plan, world_x, world_z)
            if kind == "fortress":
                inside = (
                    abs(local_z) <= 3 and abs(local_x) <= 18
                ) or (
                    abs(local_x) <= 3 and abs(local_z) <= 14
                )
            else:
                inside = abs(local_x) <= 9 and abs(local_z) <= 8
            if inside:
                distance_sq = (
                    (int(getattr(plan, "center_x")) - world_x) ** 2
                    + (int(getattr(plan, "center_z")) - world_z) ** 2
                )
                matches.append((distance_sq, kind))
        if matches:
            return min(matches)[1]
        return None

    nearest_structure = getattr(generator, "nearest_structure_center", None)
    if callable(nearest_structure):
        try:
            structure = nearest_structure(world_x, world_z, max_distance=16)
        except TypeError:
            structure = nearest_structure(world_x, world_z, 16)
        if structure is not None:
            return str(structure[0]).strip().lower()
    return None


def _spawn_positions_overlap(
    first: tuple[float, float, float],
    second: tuple[float, float, float],
) -> bool:
    """Use a small 3-D exclusion cylinder to prevent stacked mob spawns."""

    dx = float(first[0]) - float(second[0])
    dy = abs(float(first[1]) - float(second[1]))
    dz = float(first[2]) - float(second[2])
    return (
        dy < MOB_MIN_SPAWN_VERTICAL_SEPARATION
        and dx * dx + dz * dz
        < MOB_MIN_SPAWN_HORIZONTAL_SEPARATION ** 2
    )


def _append_box(
    vertices: list[tuple[float, float, float]],
    triangles: list[int],
    colors: list[RGBA],
    uvs: list[tuple[float, float]],
    *,
    center: tuple[float, float, float],
    size: tuple[float, float, float],
    face_color: RGBA,
    face_uvs: list[tuple[float, float]],
) -> None:
    cx, cy, cz = center
    sx, sy, sz = (value * 0.5 for value in size)
    x0, x1 = cx - sx, cx + sx
    y0, y1 = cy - sy, cy + sy
    z0, z1 = cz - sz, cz + sz
    corners = (
        (x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
        (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1),
    )
    faces = (
        (0, 3, 2, 1),  # -Z
        (4, 5, 6, 7),  # +Z
        (0, 4, 7, 3),  # -X
        (1, 2, 6, 5),  # +X
        (0, 1, 5, 4),  # -Y
        (3, 7, 6, 2),  # +Y
    )
    if len(face_uvs) != 24:
        raise ValueError(f"A mob cuboid needs 24 UV coordinates, got {len(face_uvs)}")
    for face_index, face in enumerate(faces):
        start = len(vertices)
        vertices.extend(corners[index] for index in face)
        # Ursina/Panda use y-up-left.  This winding points the front faces out.
        triangles.extend((start, start + 2, start + 1, start, start + 3, start + 2))
        colors.extend((face_color,) * 4)
        offset = face_index * 4
        uvs.extend(face_uvs[offset:offset + 4])


def make_mob_mesh(blueprint: MobBlueprint, *, minecraft_skin: bool = True) -> Mesh:
    vertices: list[tuple[float, float, float]] = []
    triangles: list[int] = []
    colors: list[RGBA] = []
    uvs: list[tuple[float, float]] = []
    rendered_parts = 0
    bounds_min: Vec3 | None = None
    bounds_max: Vec3 | None = None

    if minecraft_skin:
        baked = bake_mob_model(blueprint.key)
        for cube in baked.cubes:
            animation_metadata = (*cube.animation_pivot, cube.animation_role)
            for face in cube.faces:
                start = len(vertices)
                vertices.extend(face.vertices)
                uvs.extend(face.uvs)
                colors.extend((animation_metadata,) * 4)
                # BakedFace keeps the conventional right-handed outward order
                # used by the portable OBJ export.  Panda renders this project
                # with its y-up-left coordinate system, so the runtime triangles
                # need the opposite winding to expose those same outer faces.
                triangles.extend(
                    (start, start + 2, start + 1, start, start + 3, start + 2)
                )
        rendered_parts = baked.cube_count
        bounds_min = baked.bounds_min
        bounds_max = baked.bounds_max
    else:
        # Portable/open-assets builds retain the original procedural geometry
        # and vertex colours.  Their generated white skins are sampled at one
        # stable texel so the shared textured shader can serve both modes.
        for part in blueprint.parts:
            _append_box(
                vertices,
                triangles,
                colors,
                uvs,
                center=part.center,
                size=part.size,
                face_color=part.color,
                face_uvs=[(0.5, 0.5)] * 24,
            )
            rendered_parts += 1
    mesh = Mesh(
        vertices=vertices,
        triangles=triangles,
        colors=colors,
        uvs=uvs,
        mode="triangle",
        static=True,
    )
    mesh.mob_part_count = rendered_parts
    mesh.mob_vertex_count = len(vertices)
    mesh.mob_uv_count = len(uvs)
    mesh.mob_bounds_min = bounds_min
    mesh.mob_bounds_max = bounds_max
    # Panda owns the generated buffers now; release large Python lists.
    mesh.vertices = []
    mesh.triangles = []
    mesh.colors = []
    mesh.uvs = []
    return mesh


def _load_skin_manifest() -> tuple[bool, dict[str, object]]:
    if not MOB_SKIN_MANIFEST.is_file():
        raise FileNotFoundError(
            f"Missing mob skin manifest: {MOB_SKIN_MANIFEST}. "
            "Generate the original creature atlases first."
        )
    manifest = json.loads(MOB_SKIN_MANIFEST.read_text(encoding="utf-8"))
    entries = manifest.get("mobs")
    if not isinstance(entries, dict) or set(entries) != MODEL_KEYS:
        raise RuntimeError("Mob skin manifest does not cover all runtime species")
    return manifest.get("render_mode") == "original-atlas", entries


def _blueprint_bounds(blueprint: MobBlueprint) -> tuple[float, float, float]:
    max_x = max(abs(part.center[0]) + part.size[0] * 0.5 for part in blueprint.parts)
    max_y = max(part.center[1] + part.size[1] * 0.5 for part in blueprint.parts)
    max_z = max(abs(part.center[2]) + part.size[2] * 0.5 for part in blueprint.parts)
    return max_x, max_y, max_z


def _ray_aabb_distance(
    origin: Vec3,
    direction: Vec3,
    bounds_min: Vec3,
    bounds_max: Vec3,
    max_distance: float,
) -> float | None:
    """Return the first ray distance through a local-space axis-aligned box."""

    near = 0.0
    far = float(max_distance)
    for coordinate, delta, lower, upper in zip(
        origin, direction, bounds_min, bounds_max
    ):
        if abs(delta) <= 1e-9:
            if coordinate < lower or coordinate > upper:
                return None
            continue
        first = (lower - coordinate) / delta
        second = (upper - coordinate) / delta
        if first > second:
            first, second = second, first
        near = max(near, first)
        far = min(far, second)
        if near > far:
            return None
    return near


class MobManager(Entity):
    _NETHER_NATURAL_KEYS = frozenset(
        (
            "skeleton",
            "enderman",
            "piglin",
            "zombified_piglin",
            "hoglin",
            "zoglin",
            "magma_cube",
            "strider",
            "blaze",
            "piglin_brute",
            "wither_skeleton",
        )
    )
    # The first nineteen records contain every established wild Overworld
    # species, one Enderman per dimension and every naturally spawning Nether
    # species. Zoglins are deliberately absent: a Hoglin turns into one after
    # spending fifteen seconds through a portal in the Overworld.
    _WILD_SLOT_CYCLE: tuple[tuple[str, str | None], ...] = (
        ("cow", None),
        ("pig", None),
        ("sheep", None),
        ("chicken", None),
        ("enderman", "overworld"),
        ("wolf", None),
        ("zombie", None),
        ("skeleton", None),
        ("creeper", None),
        ("enderman", "nether"),
        ("piglin", "nether"),
        ("zombified_piglin", "nether"),
        ("hoglin", "nether"),
        ("spider", "overworld"),
        ("magma_cube", "nether"),
        ("strider", "nether"),
        ("blaze", "nether"),
        ("piglin_brute", "nether"),
        ("wither_skeleton", "nether"),
        ("piglin", "nether"),
        ("pig", None),
        ("chicken", None),
        ("magma_cube", "nether"),
        ("wither_skeleton", "nether"),
    )

    def __init__(self, world: VoxelWorld, player: VoxelPlayer, ui: GameUI | None = None) -> None:
        super().__init__(name="mob_manager", model=None, collider=None)
        self.world = world
        self.player = player
        self.ui = ui
        self._drop_handler: MobDropHandler | None = None
        self._audio: object | None = None
        self._explosion_controller: object | None = None
        # Optional renderer-side flame overlay manager.  The shader tint below
        # remains the always-available fallback.
        self.burning_visuals: object | None = None
        self._villager_texture_cache: dict[str, Texture] = {}
        self._villager_profession_pins: dict[str, str] = {}
        self._unused_villager_ids: frozenset[str] = frozenset()
        self._villager_profession_updates: dict[str, str] = {}
        # Durable resident identities own their injuries and resentment. Pool
        # slots can visit another village without taking either state with them.
        self._villager_reputations: dict[str, VillagerReputationRecord] = {}
        self._conversation_coordinator = ConversationCoordinator(
            seed=WORLD_SEED,
            max_new_pairs=1,
        )
        self._conversation_events: list[ConversationEvent] = []
        # VoxelWorld owns the dimension switch and therefore gets one narrow
        # callback to queue every mob touching the same portal before streamed
        # chunks are replaced.  This removes the Entity update-order race where
        # the player could switch one frame before MobManager saw the contact.
        self.world.mob_manager = self
        minecraft_skin, skin_entries = _load_skin_manifest()
        self.minecraft_skin = minecraft_skin
        self.shader = create_mob_shader() if minecraft_skin else create_vertex_color_shader()
        self.meshes = {
            blueprint.key: make_mob_mesh(blueprint, minecraft_skin=minecraft_skin)
            for blueprint in BLUEPRINTS
        }
        self.textures: dict[str, Texture] = {}
        for blueprint in BLUEPRINTS:
            entry = skin_entries[blueprint.key]
            if not isinstance(entry, dict) or not isinstance(entry.get("file"), str):
                raise RuntimeError(f"Invalid mob skin manifest entry: {blueprint.key}")
            texture_path = MOB_SKIN_DIR / entry["file"]
            if not texture_path.is_file():
                raise FileNotFoundError(f"Missing mob skin: {texture_path}")
            self.textures[blueprint.key] = Texture(str(texture_path), filtering="nearest")
        angry_entry = skin_entries.get("wolf_angry", {})
        angry_path = MOB_SKIN_DIR / str(angry_entry.get("file", "wolf_angry.png"))
        if angry_path.is_file():
            self.textures["wolf_angry"] = Texture(str(angry_path), filtering="nearest")
        # ``Entity.bounds`` is a read-only Ursina property.  Keep the mob
        # blueprint lookup under a distinct name instead of shadowing it.
        self.blueprint_bounds = {
            blueprint.key: _blueprint_bounds(blueprint) for blueprint in BLUEPRINTS
        }
        self.mob_model_bounds: dict[str, tuple[Vec3, Vec3]] = {}
        if minecraft_skin:
            self.mob_model_bounds = {
                blueprint.key: (
                    bake_mob_model(blueprint.key).bounds_min,
                    bake_mob_model(blueprint.key).bounds_max,
                )
                for blueprint in BLUEPRINTS
            }
        self.mobs: list[MobState] = []
        self.world_brightness = 1.0
        # AtmosphereManager already feeds this value through
        # set_world_brightness.  An explicit state hook is also available for
        # integrations that track the sun angle directly.
        self._daylight_override: bool | None = None
        self._seen_dimension_revision = world.dimension_revision
        self.arrow_shader = create_arrow_shader()
        self.arrow_mesh = make_arrow_mesh()
        self.arrow_texture: Texture | None = None
        if ARROW_TEXTURE_PATH.is_file():
            self.arrow_texture = Texture(str(ARROW_TEXTURE_PATH), filtering="nearest")
        self.arrows: list[ArrowState] = []
        # ``GameUI.take_damage`` clears combat projectiles before beginning a
        # respawn.  A same-dimension respawn can resolve synchronously when its
        # chunks are already loaded, restoring ``movement_ready`` without
        # changing ``dimension_revision``.  This epoch still lets the active mob
        # update notice that its pre-death combat frame is stale and abort it.
        self._combat_epoch = 0
        for index in range(max(8, MOB_COUNT // 2)):
            arrow = Entity(
                name=f"skeleton_arrow_{index}", model=None, collider=None,
                shader=self.arrow_shader,
                color=color.white,
                enabled=False,
            )
            arrow.model = self.arrow_mesh.instanceTo(arrow)
            if self.arrow_texture is not None:
                arrow.texture = self.arrow_texture
            arrow.set_shader_input("mob_brightness", self.world_brightness)
            self.arrows.append(ArrowState(arrow))
        self._spawner_cooldowns: dict[tuple[str, tuple[int, int, int]], float] = {}
        self._spawner_scan_remaining = 0.0
        self.blaze_fireballs: list[BlazeFireballState] = []
        for index in range(max(6, MOB_COUNT // 3)):
            from mob_equipment import create_blaze_rod_projectile, create_wither_skull_projectile
            fireball = Entity(name=f"blaze_fireball_{index}", enabled=False)
            fireball.set_shader_input("mob_brightness", self.world_brightness)
            rod = create_blaze_rod_projectile(fireball)
            skull = create_wither_skull_projectile(fireball)
            self.blaze_fireballs.append(BlazeFireballState(fireball, rod_visual=rod, skull_visual=skull))
        self.explosion_flash = Entity(
            name="creeper_explosion_flash",
            model="sphere",
            collider=None,
            scale=0.1,
            color=color.rgba32(255, 190, 72, 0),
            enabled=False,
        )
        self._explosion_flash_remaining = 0.0

        village_cycle = ("villager", "cat", "villager", "iron_golem", "villager", "villager")
        slot_specs = [
            self._WILD_SLOT_CYCLE[index % len(self._WILD_SLOT_CYCLE)]
            for index in range(MOB_COUNT)
        ]
        # Raising the actual trader budget must only append actors: the
        # original mixed prefix fixes existing NPC slots, RNG and resident IDs.
        legacy_village_slots = min(
            VILLAGER_COUNT, 4 if game_settings.PROFILE == "rpi" else 8,
        )
        slot_specs.extend(
            (village_cycle[index % len(village_cycle)], None)
            for index in range(legacy_village_slots)
        )
        # Preserve the existing mixed NPC slots, including each resident's
        # RNG seed and ordinal. The village budget counts actual villagers;
        # cats and golems must not consume the promised profession slots.
        existing_villagers = sum(key == "villager" for key, _ in slot_specs)
        slot_specs.extend(
            ("villager", None)
            for _ in range(max(0, VILLAGER_COUNT - existing_villagers))
        )

        villager_resident_index = 0
        for index, (key, native_dimension) in enumerate(slot_specs):
            blueprint = BLUEPRINT_BY_KEY[key]
            stable_key_hash = sum((offset + 1) * ord(char) for offset, char in enumerate(key))
            rng = random.Random(WORLD_SEED ^ (index * 0x9E3779B1) ^ stable_key_hash)
            entity = Entity(
                name=f"mob_{key}_{index}",
                model=None,
                shader=self.shader,
                scale=1.0 if minecraft_skin else blueprint.scale,
                collider=None,
                enabled=False,
            )
            initialize_mob_shader_inputs(entity)
            # Ursina writes textures on the model node. Villagers need their
            # own nodes so one profession cannot overwrite every resident's
            # skin. copyTo preserves the shared Geom and vertex buffers.
            entity.model = (
                self.meshes[key].copyTo(entity) if key in ("villager", "wolf")
                else self.meshes[key].instanceTo(entity)
            )
            entity.texture = self.textures[key]
            entity.set_shader_input("mob_walk_phase", 0.0)
            entity.set_shader_input("mob_walk_amount", 0.0)
            entity.set_shader_input("mob_hurt", 0.0)
            entity.set_shader_input("mob_on_fire", 0.0)
            entity.set_shader_input("mob_carry_block", 0.0)
            if minecraft_skin:
                entity.set_shader_input("mob_age_ticks", 0.0)
                entity.set_shader_input("mob_attack_ticks", 0.0)
                entity.set_shader_input("mob_bow_pose", 0.0)
                entity.set_shader_input(
                    "mob_emissive_eyes",
                    2.0 if key == "spider" else 1.0 if key == "enderman" else 0.0,
                )
            else:
                entity.set_shader_input("mob_leg_swing", 0.12 if key == "chicken" else 0.18)
                entity.set_shader_input("mob_leg_cutoff", float(blueprint.leg_cutoff))
            entity.set_shader_input(
                "mob_brightness",
                max(1.0, self.world_brightness)
                if key == "blaze"
                else self.world_brightness,
            )
            local_resident_index = (
                villager_resident_index if key == "villager" else None
            )
            if key == "villager":
                villager_resident_index += 1
            state = MobState(
                entity=entity,
                blueprint=blueprint,
                rng=rng,
                spawn_slot=index,
                desired_yaw=rng.uniform(0.0, 360.0),
                target_feet_y=0.0,
                ai_remaining=(index / max(1, len(slot_specs))) * MOB_AI_INTERVAL,
                walk_phase=rng.uniform(0.0, math.tau),
                health=blueprint.max_health,
                idle_sound_remaining=rng.uniform(
                    MOB_IDLE_SOUND_MIN_SECONDS,
                    MOB_IDLE_SOUND_MAX_SECONDS,
                ),
                villager_resident_index=local_resident_index,
                resident_dimension=str(native_dimension or world.dimension),
                native_dimension=native_dimension,
                native_blueprint_key=key,
                magma_size=4 if key == "magma_cube" else 2,
            )
            self._sync_equipment(state)
            self._apply_magma_scale(state)
            self.mobs.append(state)

        from end_mob_combat import EndMobController
        from end_boss import EndBossController
        self.end_mobs = EndMobController(self)
        self.end_boss = EndBossController(self)

    @staticmethod
    def _piglin_is_hunter(state: MobState) -> bool:
        return state.blueprint.key == "piglin" and state.spawn_slot % 2 == 0

    def _sync_equipment(self, state: MobState) -> None:
        # The helper instances cached meshes and retains ownership of its roots.
        from mob_equipment import sync_mob_equipment
        state.equipment = sync_mob_equipment(
            state.entity, state.blueprint.key, hunter=self._piglin_is_hunter(state)
        )

    def _apply_magma_scale(self, state: MobState) -> None:
        if state.blueprint.key == "magma_cube":
            base = 1.0 if self.minecraft_skin else state.blueprint.scale
            state.entity.scale = base * state.magma_size / 2.0

    @staticmethod
    def _wake_villager(state: MobState) -> None:
        if state.blueprint.key == "villager":
            from villagers import wake_villager
            wake_villager(state)

    def _prepare_villager_sleep(self, dt: float) -> None:
        from villagers import update_villager_sleep
        update_villager_sleep(self, dt)

    def _step_villager_sleep(self, state: MobState, dt: float) -> bool:
        if state.blueprint.key != "villager":
            return False
        from villagers import step_villager_sleep
        return bool(step_villager_sleep(self, state, dt))

    def _target_is_live(self, target: MobState, generation: int) -> bool:
        return bool(
            target.generation == generation and target.entity.enabled
            and target.health > 0 and not target.death_started
            and target.pending_dimension is None
            and target.resident_dimension == str(self.world.dimension)
        )

    def _mob_has_clear_path_to_mob(self, state: MobState, target: MobState) -> bool:
        start = (float(state.entity.x), float(state.entity.y) + self._mob_collision_height(state) * 0.6, float(state.entity.z))
        end = (float(target.entity.x), float(target.entity.y) + self._mob_collision_height(target) * 0.6, float(target.entity.z))
        delta = tuple(end[i] - start[i] for i in range(3))
        distance = math.sqrt(sum(value * value for value in delta))
        if distance < 0.1:
            return True
        hit = voxel_dda(start, delta, distance, self.world.get_block, is_solid_block)
        return hit is None or hit.distance >= distance - 0.05

    @staticmethod
    def _golem_can_target(target: MobState) -> bool:
        return bool(
            target.blueprint.hostile
            and target.blueprint.key not in ("creeper", "zombified_piglin")
        )

    @staticmethod
    def _hunts_villagers(state: MobState) -> bool:
        return bool(state.blueprint.hostile
                    and state.blueprint.key not in VILLAGER_HUNT_EXCLUDED_KEYS
                    and state.blueprint.key not in NEUTRAL_NETHER_MOB_KEYS)

    @staticmethod
    def _villager_hunt_radius(state: MobState) -> float:
        return {"wither": 32.0, "blaze": BLAZE_SHOOT_MAX_DISTANCE,
                "skeleton": SKELETON_SHOOT_MAX_DISTANCE}.get(
                    state.blueprint.key, MOB_HOSTILE_AGGRO_DISTANCE)

    def _mob_target_allowed(self, state: MobState, target: MobState) -> bool:
        key = state.blueprint.key
        if key == "iron_golem":
            return state.anger_remaining <= 0.0 and self._golem_can_target(target)
        if key == "piglin":
            return (state.anger_remaining <= 0.0 and self._piglin_is_hunter(state)
                    and target.blueprint.key == "hoglin")
        if key == "hoglin" and target.blueprint.key == "piglin":
            return True  # Retain counterattacks against an existing hunter.
        return self._hunts_villagers(state) and target.blueprint.key == "villager"

    @staticmethod
    def _mob_melee_rule(state: MobState) -> tuple[float, float, int]:
        key = state.blueprint.key
        if key == "zombie":
            return ZOMBIE_HIT_DISTANCE, ZOMBIE_HIT_COOLDOWN, ZOMBIE_HIT_DAMAGE
        if key == "spider":
            return SPIDER_HIT_DISTANCE, SPIDER_HIT_COOLDOWN, SPIDER_HIT_DAMAGE
        if key == "magma_cube":
            return 0.75 + state.magma_size * 0.30, 1.10, state.magma_size + 2
        if key in NETHER_MELEE_RULES:
            return NETHER_MELEE_RULES[key][:3]
        return IRON_GOLEM_HIT_DISTANCE, IRON_GOLEM_HIT_COOLDOWN, 0

    def _select_mob_target(self, state: MobState) -> MobState | None:
        key = state.blueprint.key
        # Provoked golems and Piglins retain the explicit player retaliation.
        hunts_villagers = self._hunts_villagers(state)
        if (not hunts_villagers and key not in ("iron_golem", "piglin")
            or key in ("iron_golem", "piglin") and state.anger_remaining > 0.0):
            state.combat_target = None
            state.combat_target_generation = -1
            return None
        if key == "piglin" and not self._piglin_is_hunter(state):
            state.combat_target = None
            state.combat_target_generation = -1
            return None
        if key == "hoglin":
            target = state.combat_target
            if (target is not None and target.blueprint.key == "piglin"
                and self._target_is_live(target, state.combat_target_generation)):
                return target
        radius = (self._villager_hunt_radius(state) if hunts_villagers
                  else 24.0 if key == "iron_golem" else 18.0)
        # Villagers share detection with the player's existing combat goal.
        # Prefer the player on an exact tie and retain a villager on mob ties.
        player_distance_sq = math.inf
        if hunts_villagers:
            dx = float(self.player.x - state.entity.x)
            dz = float(self.player.z - state.entity.z)
            if (dx * dx + dz * dz <= radius * radius
                and abs(float(self.player.y - state.entity.y)) < 7.0
                and self._mob_has_clear_path_to_player(state)):
                player_distance_sq = dx * dx + dz * dz
        candidates = []
        for candidate in getattr(self, "mobs", ()):
            if candidate is state or not self._target_is_live(candidate, candidate.generation):
                continue
            if hunts_villagers:
                if candidate.blueprint.key != "villager":
                    continue
            elif key == "piglin":
                if candidate.blueprint.key != "hoglin":
                    continue
            elif not self._golem_can_target(candidate):
                continue
            dx = float(candidate.entity.x - state.entity.x)
            dz = float(candidate.entity.z - state.entity.z)
            distance_sq = dx * dx + dz * dz
            if (distance_sq <= radius * radius
                and distance_sq < player_distance_sq
                and abs(float(candidate.entity.y - state.entity.y)) < (7.0 if key in ("blaze", "wither") else 5.0)
                and self._mob_has_clear_path_to_mob(state, candidate)):
                candidates.append((distance_sq, candidate is not state.combat_target,
                                   candidate.spawn_slot, candidate))
        target = min(candidates, key=lambda record: record[:3])[3] if candidates else None
        state.combat_target = target
        state.combat_target_generation = target.generation if target is not None else -1
        return target

    def _try_mob_target_attack(self, state: MobState) -> bool:
        # A Piglin can convert between AI ticks.  A still-live cached Hoglin
        # target must not let its zombified form bypass target selection and
        # fall through to generic melee.  Player retaliation is handled later.
        if state.blueprint.key == "zombified_piglin":
            state.combat_target = None
            state.combat_target_generation = -1
            return False
        if state.blueprint.key in ("iron_golem", "piglin") and state.anger_remaining > 0.0:
            state.combat_target = None
            return False
        target = state.combat_target
        if (target is None
            or not self._target_is_live(target, state.combat_target_generation)
            or not self._mob_target_allowed(state, target)
            or (target.blueprint.key == "villager"
                and math.hypot(float(target.entity.x - state.entity.x),
                               float(target.entity.z - state.entity.z)) > self._villager_hunt_radius(state))):
            target = self._select_mob_target(state)
        if target is None:
            return False
        dx, dz = float(target.entity.x - state.entity.x), float(target.entity.z - state.entity.z)
        distance_sq = dx * dx + dz * dz
        if state.action_cooldown > 0.0 or not self._mob_has_clear_path_to_mob(state, target):
            return True
        key = state.blueprint.key
        if self._piglin_is_hunter(state) or key == "skeleton":
            radius = 16.0 if key == "piglin" else SKELETON_SHOOT_MAX_DISTANCE
            if distance_sq <= radius ** 2:
                state.action_cooldown = 2.0 if key == "piglin" else SKELETON_SHOT_COOLDOWN
                state.attack_ticks_remaining = 10.0
                self._shoot_arrow(state, target)
                if key == "piglin":
                    target.combat_target = state
                    target.combat_target_generation = state.generation
            return True
        if key in ("blaze", "wither"):
            radius = 32.0 if key == "wither" else BLAZE_SHOOT_MAX_DISTANCE
            if distance_sq <= radius ** 2 and self._shoot_blaze_fireball(state, target):
                state.action_cooldown = 1.35 if key == "wither" else BLAZE_SHOT_COOLDOWN
                state.attack_ticks_remaining = 10.0
            return True
        if target.blueprint.key == "villager":
            reach, cooldown, damage = self._mob_melee_rule(state)
        else:
            # Preserve the existing Golem defense and Hoglin counterattack.
            reach = IRON_GOLEM_HIT_DISTANCE if key == "iron_golem" else 1.9
            cooldown, damage = 1.0, 6
        target_yaw = math.degrees(math.atan2(dx, dz))
        yaw_error = (target_yaw - float(state.entity.rotation_y) + 180.0) % 360.0 - 180.0
        if (distance_sq > reach ** 2 or abs(yaw_error) > 75.0
            or (target.blueprint.key == "villager"
                and abs(float(target.entity.y - state.entity.y)) >= (2.2 if key in ("zombie", "spider") else 3.0))
            or key == "magma_cube" and state.hop_remaining <= 0.0):
            return True
        state.action_cooldown = cooldown
        state.attack_ticks_remaining = IRON_GOLEM_ATTACK_TICKS
        state.moving = False
        state.entity.set_shader_input("mob_attack_ticks", state.attack_ticks_remaining)
        self._play_mob_sound(state, "attack")
        if key == "iron_golem":
            damage = 8 + state.rng.randrange(15)
        self._damage_state(target, damage, cause="mob_attack", source=state)
        return True

    def _spawn_runtime_mob(
        self, species: str, position: Vec3, *, magma_size: int = 2,
        yaw: float | None = None, avoid_mobs: bool = False, seated: bool = False,
    ) -> MobState | None:
        """Spawn explicit descendants, spawner mobs and bosses in a bounded pool.

        These slots never enter natural respawning: a dead boss stays dead and
        a split descendant cannot later turn into an unrelated large cube.
        """
        blueprint = BLUEPRINT_BY_KEY.get(str(species))
        if blueprint is None:
            return None
        x, y, z = map(float, position)
        if not all(math.isfinite(value) for value in (x, y, z)) or not 0.0 <= y < CHUNK_HEIGHT - 1:
            return None
        readiness = getattr(self.world, "is_ready_for_player", None)
        if callable(readiness) and not readiness(x, z):
            return None
        pool = getattr(self, "mobs", [])
        free = next((state for state in pool if state.dynamic_spawn and not state.entity.enabled
                     and not state.preserve_on_respawn and state.pending_dimension is None
                     and not self._mob_is_boat_passenger(state)), None)
        if free is None and sum(state.dynamic_spawn for state in pool) >= 48:
            return None
        index = free.spawn_slot if free is not None else len(pool)
        # Validate without creating Panda nodes or changing a reusable state.
        probe = MobState(entity=type("SpawnProbe", (), {"rotation_y": 0.0})(), blueprint=blueprint,
                         rng=random.Random(WORLD_SEED ^ (index * 0x9E3779B1)), spawn_slot=index,
                         desired_yaw=0.0, target_feet_y=y, ai_remaining=0.0, magma_size=magma_size)
        if seated:
            # Restore the actual saved pose under a low roof. This marker is
            # confined to the probe: the returned actor gets its real boat
            # identity from BoatController immediately after allocation.
            from boat_passengers import SEATED_SPAWN_PREVIEW
            probe._boat_passenger_controller = SEATED_SPAWN_PREVIEW
        spawn_yaw = probe.rng.uniform(0.0, 360.0) if yaw is None else float(yaw)
        if not self._mob_position_clear(probe, (x, y, z), yaw=spawn_yaw):
            return None
        if avoid_mobs:
            half_x, half_z = self._mob_horizontal_half_extents(probe, yaw=spawn_yaw)
            height = self._mob_collision_height(probe)
            for other in pool:
                if not other.entity.enabled or other.health <= 0 or other.death_started:
                    continue
                if other.resident_dimension != str(self.world.dimension):
                    continue
                other_x, other_z = self._mob_horizontal_half_extents(other)
                if (abs(x - float(other.entity.x)) < half_x + other_x + 0.08
                    and abs(z - float(other.entity.z)) < half_z + other_z + 0.08
                    and y < float(other.entity.y) + self._mob_collision_height(other)
                    and y + height > float(other.entity.y)):
                    return None
            player_half = float(getattr(self.player, "width", 0.6)) * 0.5
            if (abs(x - float(self.player.x)) < half_x + player_half + 0.08
                and abs(z - float(self.player.z)) < half_z + player_half + 0.08
                and y < float(self.player.y) + float(getattr(self.player, "height", 1.8))
                and y + height > float(self.player.y)):
                return None
        if free is None:
            entity = Entity(name=f"mob_{species}_{index}", model=None, collider=None,
                            shader=getattr(self, "shader", None), enabled=False)
            initialize_mob_shader_inputs(entity)
            state = MobState(entity=entity, blueprint=blueprint, rng=probe.rng,
                             spawn_slot=index, desired_yaw=0.0, target_feet_y=y, ai_remaining=0.0,
                             dynamic_spawn=True)
            meshes = getattr(self, "meshes", {})
            if species in meshes:
                entity.model = (
                    meshes[species].copyTo(entity) if species in ("villager", "wolf")
                    else meshes[species].instanceTo(entity)
                )
                entity.texture = self.textures[species]
            self.mobs.append(state)
        else:
            state = free
            if state.blueprint.key != species:
                self._apply_species_visual(state, species)
        state.native_blueprint_key = str(species)
        state.native_dimension = str(self.world.dimension)
        state.resident_dimension = str(self.world.dimension)
        state.magma_size = max(1, int(magma_size))
        state.generation += 1
        state.combat_target = None
        state.health = state.magma_size ** 2 if species == "magma_cube" else blueprint.max_health
        state.entity.position = (x, y, z)
        state.entity.rotation = (0.0, spawn_yaw, 0.0)
        state.target_feet_y = y
        state.desired_yaw = float(state.entity.rotation_y)
        state.death_started = False
        state.death_delay_remaining = 0.0
        state.drop_emitted = False
        state.pending_drop = None
        state.drop_attempts = 0
        state.respawn_delay = 0.0
        state.action_cooldown = 0.8
        state.age_ticks = 0.0
        state.anger_remaining = 0.0
        state.shulker_open = 0.0
        state.shulker_anchor = None
        self._sync_wolf_anger_visual(state)
        state.ai_remaining = 0.0
        state.moving = False
        state.silverfish_waypoint = None
        state.silverfish_goal = None
        state.entity.scale = 1.0 if self.minecraft_skin else blueprint.scale
        self._apply_magma_scale(state)
        self._sync_equipment(state)
        self._set_hurt_visual(state, 0.0)
        self._set_burning_visual(state, False)
        for name in ("mob_walk_phase", "mob_walk_amount", "mob_age_ticks", "mob_attack_ticks", "mob_bow_pose", "mob_carry_block", "mob_shulker_open"):
            state.entity.set_shader_input(name, 0.0)
        state.entity.set_shader_input("mob_brightness", max(1.0, self.world_brightness) if species == "blaze" else self.world_brightness)
        state.entity.set_shader_input(
            "mob_emissive_eyes",
            2.0 if species == "spider" else 1.0 if species == "enderman" else 0.0,
        )
        if not self.minecraft_skin:
            state.entity.set_shader_input("mob_leg_swing", 0.18)
            state.entity.set_shader_input("mob_leg_cutoff", float(blueprint.leg_cutoff))
        state.entity.enabled = True
        self._update_mob_lighting(state)
        return state

    def _try_spawn_magma_child(self, request: dict) -> MobState | None:
        size = int(request["size"])
        x, y, z = request["position"]
        probe = MobState(entity=type("SplitProbe", (), {"rotation_y": 0.0})(),
                         blueprint=BLUEPRINT_BY_KEY["magma_cube"], rng=random.Random(0),
                         spawn_slot=-1, desired_yaw=0.0, target_feet_y=y,
                         ai_remaining=0.0, magma_size=size)
        half_x, half_z = self._mob_horizontal_half_extents(probe, yaw=0.0)
        direction = int(request["direction"])
        # Keep complete bodies apart, including the player who killed a cube.
        # Alternate rings find nearby free space when a wall blocks one side.
        for extra in (0.0, 1.0, 2.0):
            for dx, dz in ((direction * (half_x + 0.42 + extra), 0.0),
                           (0.0, direction * (half_z + 0.42 + extra)),
                           (direction * (half_x + 0.42 + extra), half_z + 0.42 + extra),
                           (direction * (half_x + 0.42 + extra), -half_z - 0.42 - extra)):
                spawned = self._spawn_runtime_mob(
                    "magma_cube", (x + dx, y, z + dz), magma_size=size,
                    yaw=0.0, avoid_mobs=True,
                )
                if spawned is not None:
                    return spawned
        return None

    def _split_magma_cube(self, state: MobState) -> None:
        if state.magma_size <= 1:
            return
        pending = getattr(self, "_pending_magma_splits", None)
        if pending is None:
            pending = self._pending_magma_splits = []
        for direction in (-1, 1):
            request = {
                "position": (float(state.entity.x), float(state.target_feet_y), float(state.entity.z)),
                "size": state.magma_size // 2,
                "direction": direction,
                "dimension": str(self.world.dimension),
            }
            if self._try_spawn_magma_child(request) is None:
                pending.append(request)

    def _process_magma_splits(self) -> None:
        # Pending descendants take priority over new spawner/natural mobs.
        # A crowded pool releases the dead parent after its brief death flash;
        # preserving these requests guarantees the complete 4 -> 2 -> 1 tree.
        pending = getattr(self, "_pending_magma_splits", [])
        attempted = 0
        remaining = []
        for request in pending:
            if request["dimension"] != str(self.world.dimension) or attempted >= 4:
                remaining.append(request)
                continue
            attempted += 1
            if self._try_spawn_magma_child(request) is None:
                remaining.append(request)
        self._pending_magma_splits = remaining

    def _has_pending_magma_splits(self) -> bool:
        return any(request["dimension"] == str(self.world.dimension)
                   for request in getattr(self, "_pending_magma_splits", ()))

    def spawn_wither(self, position: Iterable[float]) -> bool:
        """Summon one Wither after a validated soul-sand/skull ritual."""
        coords = tuple(float(value) for value in position)
        if len(coords) != 3:
            return False
        if sum(state.blueprint.key == "wither" and (state.entity.enabled or state.preserve_on_respawn)
               for state in getattr(self, "mobs", ())) >= 2:
            return False
        state = self._spawn_runtime_mob("wither", coords)
        if state is None:
            return False
        state.action_cooldown = 3.0
        self._play_mob_sound(state, "ambient")
        return True

    def _update_wither(self, state: MobState, dt: float) -> None:
        entity = state.entity
        target = self._select_mob_target(state)
        destination = target.entity if target is not None else self.player
        dx, dz = float(destination.x - entity.x), float(destination.z - entity.z)
        distance = math.hypot(dx, dz)
        state.desired_yaw = math.degrees(math.atan2(dx, dz)) % 360.0
        entity.rotation_y = state.desired_yaw
        desired_y = max(state.target_feet_y, float(destination.y) + 3.5)
        step_y = max(-1.5 * dt, min(1.5 * dt, desired_y - float(entity.y)))
        step = min(2.8 * dt, max(0.0, distance - 8.0))
        step_x, step_y, step_z = self._mob_cobweb_displacement(
            state, (dx / max(0.001, distance) * step, step_y,
                    dz / max(0.001, distance) * step), dt,
        )
        next_position = (float(entity.x) + step_x,
                         float(entity.y) + step_y,
                         float(entity.z) + step_z)
        if self._mob_position_clear(state, next_position):
            entity.position = next_position
        clear_path = (self._mob_has_clear_path_to_mob(state, target) if target is not None
                      else self._mob_has_clear_path_to_player(state))
        if state.action_cooldown <= 0.0 and distance < 32.0 and clear_path:
            self._shoot_blaze_fireball(state, target)
            state.action_cooldown = 1.35
        # Regeneration is tied to simulation time, not frame count.
        previous_tick = int((state.age_ticks - dt * 20.0) / 20.0)
        if int(state.age_ticks / 20.0) > previous_tick:
            state.health = min(state.blueprint.max_health, state.health + 1)

    def register_spawner(self, position: Iterable[int], species: str = "blaze") -> None:
        records = getattr(self, "_registered_spawners", None)
        if records is None:
            records = self._registered_spawners = {}
        coordinates = tuple(int(value) for value in position)
        if len(coordinates) == 3:
            records[(str(self.world.dimension), coordinates)] = str(species)

    def _update_spawner_visuals(self, records: list[dict], dt: float) -> None:
        visuals = getattr(self, "_spawner_visuals", None)
        if visuals is None:
            visuals = self._spawner_visuals = {}
        active = {tuple(record["position"]): str(record.get("mob_type", "blaze"))
                  for record in records}
        dimension = str(self.world.dimension)
        for key in tuple(visuals):
            if key[0] != dimension or key[1] not in active:
                destroy(visuals.pop(key))
        for position, species in active.items():
            key = (dimension, position)
            if key in visuals and getattr(visuals[key], "spawner_species", None) != species:
                destroy(visuals.pop(key))
            texture_path = getattr(game_settings, "ITEM_TEXTURE_PATHS", {}).get(f"{species}_spawn_egg")
            if texture_path is None or not Path(texture_path).is_file():
                continue
            if key not in visuals:
                root = Entity(name=f"spawner_{species}_egg", position=tuple(value + 0.5 for value in position), collider=None)
                root.spawner_species = species
                from render_shaders import create_texture_cutout_shader
                for yaw in (0.0, 90.0):
                    quad = Entity(parent=root, model="quad", texture=Texture(str(texture_path), filtering="nearest"),
                                  scale=0.48, rotation_y=yaw, double_sided=True,
                                  shader=create_texture_cutout_shader())
                    quad.set_shader_input("mob_brightness", 1.0)
                visuals[key] = root
            visuals[key].rotation_y += dt * 75.0

    def _update_spawners(self, dt: float) -> None:
        timers = getattr(self, "_spawner_cooldowns", None)
        if timers is None:
            timers = self._spawner_cooldowns = {}
        for key in tuple(timers):
            timers[key] = max(0.0, timers[key] - dt)
        # Bounded local structure metadata lookup never scans whole chunks.
        query = getattr(getattr(self.world, "generator", None), "structure_spawners_in_bounds", None)
        px, pz = int(self.player.x), int(self.player.z)
        self._spawner_scan_remaining = max(0.0, float(getattr(self, "_spawner_scan_remaining", 0.0)) - dt)
        cache_key = (str(self.world.dimension), px // 8, pz // 8)
        if self._spawner_scan_remaining <= 0.0 or getattr(self, "_spawner_cache_key", None) != cache_key:
            self._spawner_records = list(query(px - 32, px + 32, pz - 32, pz + 32)) if callable(query) else []
            self._spawner_cache_key = cache_key
            self._spawner_scan_remaining = 0.5
        records = list(getattr(self, "_spawner_records", ()))
        for (dimension, position), species in getattr(self, "_registered_spawners", {}).items():
            if dimension == str(self.world.dimension):
                records.append({"position": position, "mob_type": species, "seed": WORLD_SEED})
        valid = []
        seen = set()
        for record in records:
            position = tuple(record["position"])
            if position in seen:
                continue
            seen.add(position)
            x, y, z = position
            readiness = getattr(self.world, "is_ready_for_player", None)
            if callable(readiness) and not readiness(x, z):
                continue
            if self.world.get_block(x, y, z) != SPAWNER:
                continue
            valid.append(record)
            key = (str(self.world.dimension), position)
            if sum((float(position[i]) + 0.5 - float((self.player.x, self.player.y, self.player.z)[i])) ** 2 for i in range(3)) > 16.0 ** 2:
                continue
            if self._spawner_has_torch(position):
                continue
            if timers.get(key, 0.0) > 0.0 or self._has_pending_magma_splits():
                continue
            species = str(record.get("mob_type", "blaze"))
            nearby = 0
            for state in self.mobs:
                if (state.blueprint.key != species or state.health <= 0 or state.death_started
                    or state.resident_dimension != str(self.world.dimension)):
                    continue
                if self._target_is_live(state, state.generation):
                    resident_position = (float(state.entity.x), float(state.entity.y), float(state.entity.z))
                elif state.preserve_on_respawn and state.stored_position is not None:
                    resident_position = state.stored_position
                else:
                    continue
                if ((resident_position[0] - x) ** 2 + (resident_position[2] - z) ** 2 <= 12.0 ** 2
                    and abs(resident_position[1] - y) < 8.0):
                    nearby += 1
            if nearby >= 4:
                timers[key] = 3.0
                continue
            rng = random.Random(int(record.get("seed", WORLD_SEED)) ^ len(self.mobs) ^ int(getattr(self, "_spawner_spawn_count", 0)))
            spawned = 0
            for _ in range(8):
                sx, sz = x + rng.uniform(-3.5, 3.5), z + rng.uniform(-3.5, 3.5)
                if math.hypot(sx - float(self.player.x), sz - float(self.player.z)) < 1.5:
                    continue
                sy = _find_nearby_walkable_feet_y(self.world, sx, sz, float(y),
                                                 clearance=1 if species == "silverfish" else 2)
                if sy is None:
                    continue
                if self._spawn_runtime_mob(species, (sx, sy, sz)) is not None:
                    spawned += 1
                    if spawned >= min(2, 4 - nearby):
                        break
            self._spawner_spawn_count = int(getattr(self, "_spawner_spawn_count", 0)) + spawned
            timers[key] = rng.uniform(10.0, 20.0) if spawned else 2.0
        self._update_spawner_visuals(valid, dt)

    def _spawner_has_torch(self, position: tuple[int, int, int]) -> bool:
        """A placed torch touching any spawner face suppresses new spawns.

        Inspect only six neighboring cells. Wall-torch orientation does not
        change its light, and the spawner remains visible while suppressed.
        """
        x, y, z = position
        return any(
            get_block_type(self.world.get_block(x + dx, y + dy, z + dz)).shape
            in ("torch", "wall_torch")
            for dx, dy, dz in ((1, 0, 0), (-1, 0, 0), (0, 1, 0),
                              (0, -1, 0), (0, 0, 1), (0, 0, -1))
        )

    def set_drop_handler(self, handler: MobDropHandler | None) -> None:
        """Attach the item-layer callback used for eligible mob deaths."""

        if handler is not None and not callable(handler):
            raise TypeError("Mob drop handler must be callable or None")
        self._drop_handler = handler

    def set_piglin_barter_handler(self, handler: Callable | None) -> None:
        """Attach the item-layer payout adapter: (stack, position, dimension)."""
        if handler is not None and not callable(handler):
            raise TypeError("Piglin barter handler must be callable or None")
        self._piglin_barter_handler = handler

    @staticmethod
    def _piglin_is_bartering(state: MobState) -> bool:
        return bool(state.blueprint.key == "piglin" and state.piglin_barter is not None
                    and state.piglin_barter.active)

    def start_piglin_barter(self, state: MobState, inventory: object, slot: int) -> bool:
        """Accept one selected ingot from a nearby, living, unprovoked Piglin."""
        from piglin_barter import PiglinBarter
        if (not self._target_is_live(state, state.generation)
            or not callable(getattr(self, "_piglin_barter_handler", None))
            or sum((float(getattr(state.entity, axis)) - float(getattr(self.player, axis))) ** 2
                   for axis in ("x", "y", "z")) > 5.0 ** 2
            or not self._mob_has_clear_path_to_player(state)):
            return False
        if state.piglin_barter is None:
            state.piglin_barter = PiglinBarter()
        if not state.piglin_barter.start(
            inventory, slot, species=state.blueprint.key,
            hostile=state.anger_remaining > 0.0, alive=True,
            dimension=str(self.world.dimension), rng=state.rng,
        ):
            return False
        self._forget_mob_target(state)
        state.moving = False
        state.ai_remaining = 0.0
        state.attack_ticks_remaining = 0.0
        return True

    @staticmethod
    def _cancel_piglin_barter(state: MobState) -> None:
        if state.piglin_barter is not None:
            state.piglin_barter.cancel()

    def _emit_piglin_barter_reward(self, state: MobState, stack: object, dimension: str) -> None:
        handler = getattr(self, "_piglin_barter_handler", None)
        if callable(handler):
            # The transaction commits before an adapter runs: a callback that
            # creates a pickup then raises cannot cause duplicated rewards.
            try:
                handler(stack, (float(state.entity.x), float(state.entity.y) + 0.7,
                                float(state.entity.z)), dimension)
            except Exception:
                pass

    def _update_piglin_barter(self, state: MobState, dt: float) -> None:
        barter = state.piglin_barter
        if barter is None or not barter.active:
            return
        dimension = barter.dimension
        reward = barter.tick(dt, species=state.blueprint.key,
                             alive=state.health > 0 and not state.death_started,
                             hostile=state.anger_remaining > 0.0,
                             dimension=str(self.world.dimension))
        if reward is not None:
            self._emit_piglin_barter_reward(state, reward, dimension)

    def _refund_despawned_piglin_barter(self, state: MobState) -> None:
        if not self._piglin_is_bartering(state):
            return
        from loot import ItemStack
        dimension = state.piglin_barter.dimension
        state.piglin_barter.cancel()
        self._emit_piglin_barter_reward(state, ItemStack("gold_ingot", 1), dimension)

    def settle_piglin_barters(self) -> tuple:
        """Return each already accepted reward once for shutdown inventory saving."""
        rewards = []
        for state in getattr(self, "mobs", ()):
            barter = state.piglin_barter
            if barter is not None and barter.active:
                if barter.reward is not None:
                    rewards.append(barter.reward)
                barter.cancel()
        return tuple(rewards)

    def _enderman_block_controller(self):
        controller = getattr(self, "_enderman_blocks", None)
        if controller is None:
            from enderman_blocks import EndermanBlockController
            controller = self._enderman_blocks = EndermanBlockController(
                self.world, occupied=self._block_overlaps_actor,
            )
        return controller

    def _block_overlaps_actor(self, position: tuple[int, int, int]) -> bool:
        """Protect all live mob bodies and the player from carried-block placement."""
        x, y, z = position
        def overlaps(cx: float, cy: float, cz: float, half_x: float, half_z: float, height: float) -> bool:
            return (cx - half_x < x + 1 and cx + half_x > x
                    and cz - half_z < z + 1 and cz + half_z > z
                    and cy < y + 1 and cy + height > y)
        player = self.player
        half = float(getattr(player, "width", 0.6)) * 0.5
        if overlaps(float(player.x), float(player.y), float(player.z), half, half,
                    float(getattr(player, "height", 1.8))):
            return True
        for state in getattr(self, "mobs", ()):
            if not self._target_is_live(state, state.generation):
                continue
            half_x, half_z = self._mob_horizontal_half_extents(state)
            if overlaps(float(state.entity.x), float(state.entity.y), float(state.entity.z),
                        half_x, half_z, self._mob_collision_height(state)):
                return True
        return False

    def set_audio(self, audio: object | None) -> None:
        """Attach a ``GameAudio``-compatible object after construction."""

        if audio is not None and not callable(getattr(audio, "play_effect", None)):
            raise TypeError("Mob audio must expose play_effect()")
        self._audio = audio

    def set_explosion_controller(self, controller: object | None) -> None:
        """Attach the shared TNT/explosion controller without owning it."""

        if controller is not None and not callable(getattr(controller, "explode", None)):
            raise TypeError("Explosion controller must expose explode()")
        self._explosion_controller = controller

    def set_burning_visuals(self, visuals: object | None) -> None:
        """Attach an optional flame-overlay hook.

        Hooks may be callable or expose ``set_mob_burning(state, active)`` or
        ``set_burning(state, active)``.  The built-in shader fire input remains
        active even when no overlay is installed.
        """

        callback = None
        if visuals is not None:
            callback = getattr(visuals, "set_mob_burning", None)
            if not callable(callback):
                callback = getattr(visuals, "set_burning", None)
            if not callable(callback) and not callable(visuals):
                raise TypeError("Burning visuals must expose a compatible callback")
        self.burning_visuals = visuals

    def clear_projectiles(self) -> None:
        """Discard combat projectiles when death or dimension streaming resets play."""

        self._combat_epoch = int(getattr(self, "_combat_epoch", 0)) + 1
        for name in ("end_mobs", "end_boss"):
            controller = getattr(self, name, None)
            if controller is not None:
                controller.clear_projectiles()
        for arrow in getattr(self, "arrows", ()):
            arrow.entity.enabled = False
            arrow.lifetime = 0.0
            arrow.owner = None
            arrow.target = None
            arrow.target_generation = -1
        for fireball in getattr(self, "blaze_fireballs", ()):
            fireball.entity.enabled = False
            fireball.lifetime = 0.0
            fireball.owner = None
            fireball.target = None
            fireball.target_generation = -1

    def _play_effect(self, key: str, position: Vec3) -> bool:
        """Play at the supplied live world position for distance attenuation."""

        audio = getattr(self, "_audio", None)
        try:
            play_effect = getattr(audio, "play_effect", None)
            if not callable(play_effect):
                return False
            return bool(play_effect(str(key), position=position))
        except Exception:
            # Audio is optional feedback.  A missing/broken backend must not
            # interrupt damage, death, drops, or any other gameplay path.
            return False

    def _play_mob_sound(self, state: MobState, event: str) -> bool:
        return self._play_effect(
            f"{state.blueprint.key}.{event}",
            (
                float(state.entity.x),
                float(state.entity.y) + state.blueprint.eye_height * 0.55,
                float(state.entity.z),
            ),
        )

    def _update_idle_sound(self, state: MobState, dt: float) -> None:
        state.idle_sound_remaining -= max(0.0, float(dt))
        if state.idle_sound_remaining > 0.0:
            return
        self._play_mob_sound(state, "ambient")
        state.idle_sound_remaining = state.rng.uniform(
            MOB_IDLE_SOUND_MIN_SECONDS,
            MOB_IDLE_SOUND_MAX_SECONDS,
        )

    def _apply_species_visual(self, state: MobState, species: str) -> None:
        """Swap one pooled entity to another already-baked species model."""

        state.silverfish_waypoint = None
        state.silverfish_goal = None
        if species != state.blueprint.key:
            self._cancel_piglin_barter(state)
            if state.enderman_carried_block != AIR:
                self._enderman_block_controller().clear(state, restore=True)
        blueprint = BLUEPRINT_BY_KEY[str(species)]
        state.blueprint = blueprint
        state.entity.name = f"mob_{blueprint.key}_{state.spawn_slot}"
        state.entity.model = (
            self.meshes[blueprint.key].copyTo(state.entity)
            if blueprint.key in ("villager", "wolf")
            else self.meshes[blueprint.key].instanceTo(state.entity)
        )
        state.entity.texture = self.textures[blueprint.key]
        state.entity.set_shader_input("mob_carry_block", float(state.enderman_carried_block != AIR))
        state.entity.scale = 1.0 if self.minecraft_skin else blueprint.scale
        self._sync_equipment(state)
        self._apply_magma_scale(state)
        state.entity.set_shader_input(
            "mob_emissive_eyes",
            2.0 if blueprint.key == "spider" else 1.0 if blueprint.key == "enderman" else 0.0,
        )
        state.entity.set_shader_input(
            "mob_brightness",
            max(1.0, self.world_brightness)
            if blueprint.key == "blaze"
            else self.world_brightness,
        )
        self._update_mob_lighting(state)

    def _update_hoglin_conversion(self, state: MobState, dt: float) -> None:
        """Convert portal-travelled Hoglins and Piglins outside the Nether."""

        conversion = {
            "hoglin": ("zoglin", HOGLIN_CONVERSION_SECONDS),
            "piglin": ("zombified_piglin", PIGLIN_CONVERSION_SECONDS),
        }.get(state.blueprint.key)
        if conversion is None:
            return
        if str(self.world.dimension) == "nether":
            state.conversion_elapsed = 0.0
            return
        state.conversion_elapsed += max(0.0, float(dt))
        target_species, threshold = conversion
        if state.conversion_elapsed < threshold:
            return
        current_health = max(1, int(state.health))
        self._apply_species_visual(state, target_species)
        state.health = min(state.blueprint.max_health, current_health)
        state.conversion_elapsed = 0.0
        state.anger_remaining = 0.0
        state.action_cooldown = 0.0
        if target_species == "zombified_piglin":
            state.combat_target = None
            state.combat_target_generation = -1
            state.moving = False
            state.attack_ticks_remaining = 0.0
            state.ai_remaining = 0.0
        self._play_mob_sound(state, "ambient")

    def _restore_native_species(self, state: MobState) -> None:
        native_key = state.native_blueprint_key
        if native_key and native_key != state.blueprint.key:
            self._apply_species_visual(state, native_key)
        state.conversion_elapsed = 0.0

    def _restore_native_spawn_identity(self, state: MobState) -> None:
        """Return a recycled fixed-dimension pool slot to its source realm."""

        state.silverfish_waypoint = None
        state.silverfish_goal = None
        self._refund_despawned_piglin_barter(state)
        if state.enderman_carried_block != AIR:
            self._enderman_block_controller().clear(state, restore=True)
        self._restore_native_species(state)
        if state.native_dimension is not None:
            state.resident_dimension = str(state.native_dimension)
        state.pending_dimension = None

    def _update_burning_visuals(self, dt: float) -> None:
        visuals = getattr(self, "burning_visuals", None)
        updater = getattr(visuals, "update", None)
        if callable(updater):
            updater(max(0.0, float(dt)))


    def set_world_brightness(self, value: float) -> None:
        self.world_brightness = max(0.22, min(1.18, float(value)))
        for state in self.mobs:
            state.entity.set_shader_input(
                "mob_brightness",
                max(1.0, self.world_brightness)
                if state.blueprint.key == "blaze"
                else self.world_brightness,
            )
        for arrow in self.arrows:
            arrow.entity.set_shader_input("mob_brightness", self.world_brightness)
        for fireball in getattr(self, "blaze_fireballs", ()):
            fireball.entity.set_shader_input("mob_brightness", self.world_brightness)

    def _mob_light_sample_position(self, state: MobState) -> Vec3:
        """Choose lights around the visual body, including a lying villager.

        Snapshot selection uses the mesh centre transformed through the actual
        scene graph. The shader still evaluates light distance per fragment,
        after limb animation, so large mobs and their equipment shade smoothly.
        """

        bounds = self._mob_visual_bounds(state)
        if self.minecraft_skin and bounds is not None:
            minimum, maximum = bounds
            centre = tuple((float(low) + float(high)) * 0.5
                           for low, high in zip(minimum, maximum))
        else:
            bounds = getattr(self, "blueprint_bounds", {}).get(state.blueprint.key)
            if bounds is None:
                bounds = _blueprint_bounds(state.blueprint)
            centre = (0.0, float(bounds[1]) * 0.5, 0.0)
        transform = getattr(state.entity, "get_net_transform", None)
        if callable(transform):
            world_point = transform().get_mat().xform_point(centre)
            return tuple(float(value) for value in world_point)
        # Minimal non-rendering integrations need no Panda scene graph.
        scale = getattr(state.entity, "scale", 1.0)
        if isinstance(scale, (int, float)):
            scale = (scale, scale, scale)
        return tuple(float(value) + centre[index] * float(scale[index])
                     for index, value in enumerate(state.entity.position))

    def _update_entity_block_lighting(self, entity: Entity, position: Vec3) -> None:
        """Bind nearby cached emitters; unchanged snapshots need no GPU writes."""

        query = getattr(self.world, "block_light_snapshot_at", None)
        if not callable(query):
            return
        snapshot = query(position)
        signature = (getattr(self.world, "dimension_revision", None), snapshot)
        if getattr(entity, "_mob_block_light_signature", None) == signature:
            return
        entity.set_shader_input(
            "mob_light_origin",
            (float(snapshot.chunk_x * CHUNK_SIZE_X), 0.0,
             float(snapshot.chunk_z * CHUNK_SIZE_Z)),
        )
        for name, value in snapshot.shader_uniforms().items():
            entity.set_shader_input(name, value)
        entity._mob_block_light_signature = signature

    def _update_mob_lighting(self, state: MobState) -> None:
        """Keep a mob and its inherited equipment under the local world light."""

        if callable(getattr(self.world, "block_light_snapshot_at", None)):
            self._update_entity_block_lighting(
                state.entity, self._mob_light_sample_position(state)
            )

    def _update_actor_lighting(self) -> None:
        # This pass runs after gameplay so sleeping/attacking/death branches
        # and newly spawned or teleported mobs cannot skip their light update.
        for state in self.mobs:
            if state.entity.enabled:
                self._update_mob_lighting(state)
        for arrow in self.arrows:
            if arrow.entity.enabled:
                self._update_entity_block_lighting(
                    arrow.entity, tuple(float(value) for value in arrow.entity.position)
                )
        for fireball in getattr(self, "blaze_fireballs", ()):
            if fireball.entity.enabled:
                self._update_entity_block_lighting(
                    fireball.entity, tuple(float(value) for value in fireball.entity.position)
                )

    def set_daylight_state(self, active: bool | None) -> None:
        """Optionally accept an exact day/night signal from the atmosphere."""

        self._daylight_override = None if active is None else bool(active)

    @property
    def daylight_active(self) -> bool:
        if self.world.dimension != "overworld":
            return False
        if self._daylight_override is not None:
            return self._daylight_override
        return self.world_brightness >= MOB_DAYLIGHT_BURN_BRIGHTNESS

    @property
    def active_count(self) -> int:
        return sum(1 for state in self.mobs if state.entity.enabled)

    @property
    def species_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for state in self.mobs:
            if state.entity.enabled:
                counts[state.blueprint.display_name] = counts.get(state.blueprint.display_name, 0) + 1
        return counts

    def _villager_ordinal(self, state: MobState) -> int | None:
        if state.blueprint.key != "villager":
            return None
        if state.villager_resident_index is not None:
            return max(0, int(state.villager_resident_index))
        ordinal = 0
        for candidate in self.mobs:
            if candidate.blueprint.key != "villager":
                continue
            if candidate is state:
                state.villager_resident_index = ordinal
                return ordinal
            ordinal += 1
        return None

    def set_villager_trade_state(self, saved_state: Mapping[str, object] | None) -> None:
        """Pin saved vendor jobs before the first runtime population update.

        IDs and completed trades stay unchanged when jobs are added. Only
        duplicate jobs with no completed trades may take a different profession.
        """

        records = {} if saved_state is None else saved_state.get("trades", {})
        if not isinstance(records, Mapping):
            raise ValueError("Saved villager trades must be a mapping")
        pinned: dict[str, str] = {}
        unused: set[str] = set()
        for identifier, record in records.items():
            if not isinstance(identifier, str) or not isinstance(record, Mapping):
                raise ValueError("Saved villager trade records are invalid")
            profession = profession_by_key(str(record.get("profession", "")))
            pinned[identifier] = profession.key
            uses = record.get("uses", {})
            if isinstance(uses, Mapping) and not any(int(value) > 0 for value in uses.values()):
                unused.add(identifier)
        reputation_data = {} if saved_state is None else saved_state.get("reputation", {})
        if not isinstance(reputation_data, Mapping):
            raise ValueError("Saved villager reputation must be a mapping")
        reputations: dict[str, VillagerReputationRecord] = {}
        for identifier, record in reputation_data.items():
            if not isinstance(identifier, str) or not identifier or len(identifier) > 128:
                raise ValueError("Saved villager reputation IDs are invalid")
            reputations[identifier] = VillagerReputationRecord.from_snapshot(record)
        self._villager_reputations = reputations
        self._villager_profession_pins = pinned
        self._unused_villager_ids = frozenset(unused)
        self._villager_profession_updates = {}
        # The normal startup binds before any villagers spawn. Reload adapters
        # may bind later; reassign their cached profiles from the same ID pins.
        for state in self.mobs:
            if state.blueprint.key == "villager" and state.home is not None:
                state.villager_data = None
                state.villager_reputation_id = None
        for state in self.mobs:
            if state.blueprint.key == "villager" and state.home is not None:
                self.villager_profile(state)

    def villager_trade_profession_updates(self) -> dict[str, str]:
        """Return empty-ledger job migrations for the existing save owner."""

        return dict(getattr(self, "_villager_profession_updates", {}))

    def villager_reputation_snapshot(self) -> dict[str, dict[str, object]]:
        """Snapshot all known residents, including those outside loaded chunks."""

        return {
            identifier: record.snapshot()
            for identifier, record in getattr(self, "_villager_reputations", {}).items()
            if not record.is_restored
        }

    def villager_price_level(self, profile_or_villager_id: VillagerProfile | str) -> int:
        """Return the current personal trade penalty for a durable vendor ID."""

        identifier = getattr(profile_or_villager_id, "villager_id", profile_or_villager_id)
        record = getattr(self, "_villager_reputations", {}).get(identifier)
        return 0 if record is None else int(record.grudge)

    def _bind_villager_reputation(self, state: MobState, profile: VillagerProfile) -> None:
        previous = state.villager_reputation_id
        if previous == profile.villager_id:
            return
        state.villager_reputation_id = profile.villager_id
        record = getattr(self, "_villager_reputations", {}).get(profile.villager_id)
        # Loading a trade ledger must never revive an actor in its death flash.
        if state.death_started or state.health <= 0:
            if record is not None:
                record.health = 0.0
            return
        if record is not None and record.health > 0:
            state.health = min(state.blueprint.max_health, record.health)
        elif previous is not None:
            state.health = state.blueprint.max_health

    def _record_villager_damage(
        self, state: MobState, *, player_caused: bool,
    ) -> None:
        identifier = state.villager_reputation_id
        if state.blueprint.key != "villager" or identifier is None:
            return
        records = getattr(self, "_villager_reputations", None)
        if records is None:
            records = {}
            self._villager_reputations = records
        record = records.get(identifier)
        if record is None:
            record = VillagerReputationRecord(max_health=state.blueprint.max_health)
            records[identifier] = record
        record.hurt(max(0, state.health), state.blueprint.max_health, player_caused=player_caused)

    def _update_villager_reputations(self, dt: float) -> None:
        records = getattr(self, "_villager_reputations", {})
        for record in records.values():
            record.advance(dt)
        bound_residents: set[str] = set()
        for state in self.mobs:
            if state.blueprint.key != "villager" or state.home is None:
                continue
            if state.villager_reputation_id is not None:
                bound_residents.add(state.villager_reputation_id)
            if state.health <= 0 or state.death_started:
                continue
            record = records.get(state.villager_reputation_id)
            if record is not None and record.health > 0:
                state.health = min(state.blueprint.max_health, record.health)
        for identifier in tuple(records):
            record = records[identifier]
            retired = (record.health <= 0 and record.grudge == 0
                       and identifier not in bound_residents)
            if record.is_restored or retired:
                del records[identifier]

    def _apply_villager_texture(
        self,
        state: MobState,
        profile: VillagerProfile,
    ) -> None:
        configured = getattr(
            game_settings,
            "VILLAGER_PROFESSION_TEXTURE_PATHS",
            {},
        )
        if not isinstance(configured, dict):
            return
        path = configured.get(profile.profession.texture_key)
        try:
            texture_path = Path(path)
        except (TypeError, ValueError):
            return
        if not texture_path.is_file():
            return
        cache = getattr(self, "_villager_texture_cache", None)
        if cache is None:
            cache = {}
            self._villager_texture_cache = cache
        texture = cache.get(profile.profession.texture_key)
        if texture is None:
            texture = Texture(str(texture_path), filtering="nearest")
            cache[profile.profession.texture_key] = texture
        state.entity.texture = texture

    def villager_profile(self, state: MobState) -> VillagerProfile | None:
        """Return (and lazily create) one stable runtime villager profile."""

        if state.blueprint.key != "villager" or state.home is None:
            return None
        ordinal = self._villager_ordinal(state)
        if ordinal is None:
            return None
        home = (round(float(state.home[0])), round(float(state.home[1])))
        dimension = str(state.resident_dimension or self.world.dimension)
        profile = state.villager_data
        if (state.villager_identity_dimension is None
            or profile is not None and (
                profile.village_home != home or profile.resident_index != ordinal
            )):
            state.villager_identity_dimension = dimension
        if (
            profile is None
            or profile.dimension != dimension
            or profile.village_home != home
            or profile.resident_index != ordinal
        ):
            profile = assign_villager_profile(
                WORLD_SEED,
                state.villager_identity_dimension,
                home,
                ordinal,
                known_professions=getattr(self, "_villager_profession_pins", None),
                unused_villager_ids=getattr(self, "_unused_villager_ids", ()),
            )
            # Portal travel changes where a resident can talk and trade, but
            # does not turn them into a new vendor with a clean reputation.
            if profile.dimension != dimension:
                profile = replace(profile, dimension=dimension)
            state.villager_data = profile
            if (
                profile.villager_id in getattr(self, "_unused_villager_ids", ())
                and self._villager_profession_pins.get(profile.villager_id) != profile.profession.key
            ):
                self._villager_profession_updates[profile.villager_id] = profile.profession.key
        self._apply_villager_texture(state, profile)
        self._bind_villager_reputation(state, profile)
        return profile

    @property
    def conversation_events(self) -> tuple[ConversationEvent, ...]:
        """Recent deterministic nearby-villager events for UI integrations."""

        return tuple(getattr(self, "_conversation_events", ()))

    def drain_conversation_events(self) -> tuple[ConversationEvent, ...]:
        events = self.conversation_events
        self._conversation_events = []
        return events

    def _villager_is_trading(self, state: MobState) -> bool:
        """Pause only the living resident addressed by the open trade panel."""

        ui = getattr(self, "ui", None)
        if state.blueprint.key != "villager" or not getattr(ui, "trade_open", False):
            return False
        profile = state.villager_data
        selected = getattr(ui, "_trade_profile", None)
        return bool(
            state.blueprint.key == "villager"
            and state.entity.enabled
            and state.health > 0
            and not state.death_started
            and state.pending_dimension is None
            and state.resident_dimension == self.world.dimension
            and profile is not None
            and profile.villager_id == getattr(selected, "villager_id", None)
        )

    def _update_villager_conversations(self, dt: float) -> None:
        coordinator = getattr(self, "_conversation_coordinator", None)
        if coordinator is None:
            coordinator = ConversationCoordinator(seed=WORLD_SEED, max_new_pairs=1)
            self._conversation_coordinator = coordinator
        profiles_by_id: dict[str, tuple[MobState, VillagerProfile]] = {}
        participants: list[VillagerPresence] = []
        for state in self.mobs:
            if state.blueprint.key != "villager":
                continue
            profile = self.villager_profile(state)
            if profile is None:
                continue
            profiles_by_id[profile.villager_id] = (state, profile)
            participants.append(
                VillagerPresence(
                    profile.villager_id,
                    profile.profession.key,
                    profile.dimension,
                    profile.village_home,
                    (
                        float(state.entity.x),
                        float(state.entity.y),
                        float(state.entity.z),
                    ),
                    available=bool(
                        state.entity.enabled
                        and state.health > 0
                        and not state.death_started
                        and not state.villager_sleeping
                        and not state.villager_sleep_walking
                        and not self._villager_is_trading(state)
                        and state.pending_dimension is None
                        and state.resident_dimension == self.world.dimension
                    ),
                )
            )
        events = coordinator.update(participants, max(0.0, float(dt)))
        if not events:
            return
        event_log = getattr(self, "_conversation_events", None)
        if event_log is None:
            event_log = []
            self._conversation_events = event_log
        event_log.extend(events)
        if len(event_log) > 64:
            del event_log[:-64]
        for event in events:
            if not event.text or event.speaker_id is None:
                continue
            speaker_record = profiles_by_id.get(event.speaker_id)
            if speaker_record is None:
                continue
            speaker, profile = speaker_record
            presenter = getattr(self.ui, "show_status", None)
            if callable(presenter) and not getattr(self.ui, "trade_open", False):
                presenter(
                    f"{profile.profession.display_name}: {event.text}",
                    max(0.1, float(event.display_seconds)),
                )
            self._play_mob_sound(speaker, "ambient")

    def _natural_slot_can_migrate_here(self, state: MobState) -> bool:
        """Allow clean hostile pool slots to seed the active dimension.

        Live parked residents and explicit portal travellers never migrate.
        Dimension-bound Enderman slots keep one natural population available
        in each realm; unbound hostile slots retain their historical reuse.
        """

        if (
            state.pending_dimension is not None
            or state.preserve_on_respawn
            or state.stored_position is not None
            or not state.blueprint.hostile
        ):
            return False
        if state.native_dimension is not None:
            return self.world.dimension == state.native_dimension
        if self.world.dimension == "nether":
            return state.blueprint.key in self._NETHER_NATURAL_KEYS
        return self.world.dimension == "overworld"

    def _nether_spawn_habitat_accepts(
        self,
        species: str,
        world_x: float,
        world_z: float,
    ) -> bool:
        """Apply explicit habitat limits before structure and biome tables."""

        key = str(species)
        if key == "strider":
            # Its actual lava support is checked separately; Striders can occur
            # on a lava ocean in every Nether biome.
            return True
        generator = getattr(self.world, "generator", None)
        x, z = math.floor(world_x), math.floor(world_z)
        biome_name_at = getattr(generator, "biome_name_at", None)
        biome = None
        if key == "magma_cube":
            # Natural cubes belong exclusively to Basalt Deltas, including
            # fortress footprints. Missing biome data cannot establish habitat.
            if not callable(biome_name_at):
                return False
            biome = str(biome_name_at(x, z))
            if biome != "Basalt Deltas":
                return False
        structure_kind = _nether_structure_kind_at(generator, x, z)
        if structure_kind == "fortress":
            return key in {
                "blaze", "zombified_piglin", "magma_cube", "skeleton", "wither_skeleton"
            }
        if structure_kind == "bastion":
            return key in {"piglin", "zombified_piglin", "hoglin", "piglin_brute"}

        if not callable(biome_name_at):
            return key in self._NETHER_NATURAL_KEYS and key not in {"zoglin", "piglin_brute", "wither_skeleton"}
        if biome is None:
            biome = str(biome_name_at(x, z))
        permitted: dict[str, frozenset[str]] = {
            "Nether Wastes": frozenset(
                ("zombified_piglin", "piglin", "enderman")
            ),
            "Basalt Deltas": frozenset(("magma_cube",)),
            "Crimson Forest": frozenset(
                ("hoglin", "piglin", "zombified_piglin")
            ),
            "Warped Forest": frozenset(("enderman",)),
            "Soul Sand Valley": frozenset(("skeleton", "enderman")),
        }
        return key in permitted.get(biome, frozenset())

    def _player_wears_gold_armor(self) -> bool:
        """Return whether any equipped piece pacifies an unprovoked Piglin."""

        inventory = getattr(getattr(self, "ui", None), "_inventory_model", None)
        snapshot = getattr(inventory, "equipment_snapshot", None)
        if not callable(snapshot):
            return False
        try:
            equipped = snapshot().values()
        except Exception:
            return False
        for stack in equipped:
            if stack is None:
                continue
            item = getattr(stack, "item", None)
            if item is None and isinstance(stack, dict):
                item = stack.get("item")
            if str(item or "").startswith("golden_"):
                return True
        return False

    def _mob_is_aggressive(self, state: MobState) -> bool:
        key = state.blueprint.key
        if key in ("enderman", "iron_golem", "zombified_piglin", "wolf"):
            return state.anger_remaining > 0.0
        if key == "piglin":
            if self._piglin_is_bartering(state) and state.anger_remaining <= 0.0:
                return False
            return state.anger_remaining > 0.0 or not self._player_wears_gold_armor()
        if key == "strider":
            return False
        return bool(state.blueprint.hostile)

    def _provoke_neutral_nether_group(self, state: MobState) -> None:
        """Share player provocation with nearby Piglins of the same kind."""

        dimension = str(self.world.dimension)
        if (
            state.blueprint.key not in NEUTRAL_NETHER_MOB_KEYS
            or not state.entity.enabled
            or state.pending_dimension is not None
            or state.resident_dimension != dimension
        ):
            return
        radius_sq = NETHER_GROUP_ANGER_RADIUS * NETHER_GROUP_ANGER_RADIUS
        candidates = list(getattr(self, "mobs", ()))
        if all(candidate is not state for candidate in candidates):
            candidates.append(state)
        for candidate in candidates:
            if (
                candidate.blueprint.key != state.blueprint.key
                or not candidate.entity.enabled
                or candidate.health <= 0
                or candidate.death_started
                or candidate.pending_dimension is not None
                or candidate.resident_dimension != dimension
            ):
                continue
            dx = float(candidate.entity.x - state.entity.x)
            dy = float(candidate.entity.y - state.entity.y)
            dz = float(candidate.entity.z - state.entity.z)
            if dx * dx + dy * dy + dz * dz > radius_sq:
                continue
            candidate.anger_remaining = max(
                candidate.anger_remaining,
                candidate.rng.uniform(
                    NETHER_ANGER_MIN_SECONDS, NETHER_ANGER_MAX_SECONDS
                ),
            )
            self._cancel_piglin_barter(candidate)
            dx_player = float(self.player.x - candidate.entity.x)
            dz_player = float(self.player.z - candidate.entity.z)
            candidate.desired_yaw = math.degrees(
                math.atan2(dx_player, dz_player)
            ) % 360.0
            candidate.combat_target = None
            candidate.combat_target_generation = -1
            candidate.ai_remaining = 0.0
            candidate.moving = True
            candidate.action_cooldown = min(candidate.action_cooldown, 0.15)

    def _try_nether_melee(
        self,
        state: MobState,
        distance_sq: float | None = None,
    ) -> bool:
        rule = NETHER_MELEE_RULES.get(state.blueprint.key)
        if rule is None or not self._mob_is_aggressive(state):
            return False
        distance, cooldown, damage, source = rule
        if state.blueprint.key == "magma_cube":
            distance = 0.75 + state.magma_size * 0.30
            damage = state.magma_size + 2
        if distance_sq is None:
            dx = float(state.entity.x - self.player.x)
            dz = float(state.entity.z - self.player.z)
            distance_sq = dx * dx + dz * dz
        if (
            state.action_cooldown > 0.0
            or float(distance_sq) > distance * distance
            or abs(float(state.entity.y - self.player.y)) >= 3.0
            or not self._mob_faces_player(state)
            or not self._mob_has_clear_path_to_player(state)
            or (
                state.blueprint.key == "magma_cube"
                and state.hop_remaining <= 0.0
            )
        ):
            return False
        state.action_cooldown = cooldown
        state.attack_ticks_remaining = 10.0
        state.moving = False
        self._play_mob_sound(state, "attack")
        if self.minecraft_skin:
            state.entity.set_shader_input("mob_attack_ticks", 10.0)
        if state.blueprint.key in ("hoglin", "zoglin"):
            self.player.vertical_velocity = max(
                float(getattr(self.player, "vertical_velocity", 0.0)), 4.5
            )
            self.player.grounded = False
        if self.ui is not None:
            self.ui.take_damage(damage, source=source)
        return True

    def _mob_is_boat_passenger(self, state: MobState) -> bool:
        controller = getattr(state, "_boat_passenger_controller", None)
        query = getattr(controller, "mob_is_passenger", None)
        return bool(callable(query) and query(state))

    def _capture_boat_contact(self, state: MobState | None = None) -> bool:
        controller = getattr(self.player, "_boat_controller", None)
        capture = getattr(controller, "capture_nearby_mobs", None)
        if callable(capture):
            if state is None:
                capture()
            else:
                capture(candidate=state)
        return state is not None and self._mob_is_boat_passenger(state)

    def _set_boat_passenger_pose(self, state: MobState, seated: bool) -> None:
        from mob_seat_pose import seat_lower
        native = bool(getattr(self, "minecraft_skin", False))
        state.entity.set_shader_input("mob_seated", 1.0 if seated and native else 0.0)
        state.entity.set_shader_input("mob_seat_lower", seat_lower(state.blueprint.key)
                                      if seated and native else 0.0)
        block_visual = getattr(state, "enderman_block_visual", None)
        if state.blueprint.key == "enderman" and block_visual is not None:
            block_visual.position = ((0., .22, 1.55) if seated and native
                                     else (0., 1., .82))

    def _mob_visual_bounds(self, state: MobState) -> tuple[Vec3, Vec3] | None:
        if not bool(getattr(self, "minecraft_skin", False)):
            return None
        if self._mob_is_boat_passenger(state):
            from mob_seat_pose import seated_model_bounds
            return seated_model_bounds(state.blueprint.key,
                                       carrying_block=state.enderman_carried_block != AIR)
        return getattr(self, "mob_model_bounds", {}).get(state.blueprint.key)

    def _release_boat_passenger(self, state: MobState) -> None:
        controller = getattr(state, "_boat_passenger_controller", None)
        release = getattr(controller, "release_mob", None)
        if callable(release):
            release(state)
        self._set_boat_passenger_pose(state, False)
        state._boat_passenger_controller = None
        state._boat_passenger_id = None

    def _step_boat_passenger(self, state: MobState, dt: float) -> bool:
        """Keep a passenger in its seat while ordinary hurt/death clocks run.

        A parked dimension also reserves its existing pool slot. Living seated
        actors cannot navigate, teleport, attack, or enter a portal, but water,
        fire and sunlight still use their normal damage and loot paths.
        """
        controller = getattr(state, "_boat_passenger_controller", None)
        sync = getattr(controller, "sync_mob_passenger", None)
        if not callable(sync) or not sync(state):
            return False
        if not state.entity.enabled:
            return True
        self._update_hurt_visual(state, dt)
        if self._update_pending_death(state, dt):
            return True
        if self._update_enderman_water(state, dt):
            return True
        if self._update_sunlight_burning(state, dt):
            return True
        self._update_piglin_barter(state, dt)
        if state.death_started or state.health <= 0 or not state.entity.enabled:
            return True
        self._update_idle_sound(state, dt)
        state.age_ticks += dt * 20.0
        state.anger_remaining = max(0.0, state.anger_remaining - dt)
        state.moving = False
        state.walk_amount = 0.0
        state.hop_remaining = 0.0
        state.fuse_remaining = -1.0
        state.attack_ticks_remaining = 0.0
        state.portal_contact_elapsed = 0.0
        state.entity.rotation_x = 0.0
        state.entity.rotation_z += (0.0 - float(state.entity.rotation_z)) * min(1.0, dt * 11.0)
        state.entity.set_shader_input("mob_walk_phase", float(state.walk_phase))
        state.entity.set_shader_input("mob_walk_amount", 0.0)
        if self.minecraft_skin:
            state.entity.set_shader_input("mob_age_ticks", float(state.age_ticks))
            state.entity.set_shader_input("mob_attack_ticks", 0.0)
            state.entity.set_shader_input("mob_bow_pose", 0.0)
        if state.blueprint.key == "wolf":
            self._sync_wolf_anger_visual(state)
        return True

    def update(self) -> None:
        dt = max(0.0, min(float(time.dt), 0.10))
        if dt <= 0.0:
            return

        # Resident recovery uses game time once per frame, even while their
        # dimension is parked or the player waits for streamed terrain.
        self._update_villager_reputations(dt)
        enderman_blocks = getattr(self, "_enderman_blocks", None)
        if enderman_blocks is not None:
            enderman_blocks.update_pending_returns()

        if self._seen_dimension_revision != self.world.dimension_revision:
            self._seen_dimension_revision = self.world.dimension_revision
            for state in self.mobs:
                state.silverfish_waypoint = None
                state.silverfish_goal = None
                arriving_through_portal = (
                    state.pending_dimension == self.world.dimension
                )
                resident_here = state.resident_dimension == self.world.dimension
                if state.death_started:
                    # A corpse in its short hurt/death flash is not a living
                    # resident to park.  Finalise it before changing dimension
                    # so returning cannot revive it at one health or discard a
                    # queued drop.
                    if state.pending_drop is not None:
                        self._try_emit_pending_drop(state)
                    self._kill_mob(state, state.rng.uniform(2.0, 4.5))
                    continue
                if state.entity.enabled:
                    self._wake_villager(state)
                    state.stored_position = (
                        float(state.entity.x),
                        float(state.entity.y),
                        float(state.entity.z),
                    )
                    state.preserve_on_respawn = True
                state.entity.enabled = False
                state.burning_in_sun = False
                state.portal_contact_elapsed = 0.0
                if arriving_through_portal:
                    state.portal_cooldown = PORTAL_COOLDOWN_SECONDS
                    state.respawn_delay = 0.0
                elif resident_here and state.preserve_on_respawn:
                    # Only a mob that was genuinely alive when its dimension
                    # was parked gets reactivated.  Dead, despawned and never-
                    # used pool slots retain their normal respawn lifecycle.
                    state.respawn_delay = 0.0
                self._set_hurt_visual(state, 0.0)
                self._set_burning_visual(state, False)
                if self.minecraft_skin:
                    state.entity.set_shader_input("mob_age_ticks", 0.0)
                    state.entity.set_shader_input("mob_attack_ticks", 0.0)
                    state.entity.set_shader_input("mob_bow_pose", 0.0)
            self.clear_projectiles()
            self._update_spawner_visuals([], 0.0)
            self.explosion_flash.enabled = False
            self._explosion_flash_remaining = 0.0

        self._update_explosion_flash(dt)
        self._update_burning_visuals(dt)
        if self.world.dimension != "end":
            for name in ("end_mobs", "end_boss"):
                controller = getattr(self, name, None)
                if controller is not None:
                    controller.update(dt)
        if not self.player.movement_ready:
            return

        self._process_magma_splits()
        self._update_spawners(dt)
        self._prepare_villager_sleep(dt)
        self._capture_boat_contact()
        active_revision = self.world.dimension_revision
        active_combat_epoch = int(getattr(self, "_combat_epoch", 0))
        if self.world.dimension == "end":
            for name in ("end_mobs", "end_boss"):
                controller = getattr(self, name, None)
                if controller is not None:
                    controller.update(dt)
                if (not self.player.movement_ready
                    or self.world.dimension_revision != active_revision
                    or int(getattr(self, "_combat_epoch", 0)) != active_combat_epoch):
                    self.clear_projectiles()
                    return
        self._update_arrows(dt)
        if (
            not self.player.movement_ready
            or self.world.dimension_revision != active_revision
            or int(getattr(self, "_combat_epoch", 0)) != active_combat_epoch
        ):
            self.clear_projectiles()
            return
        self._update_blaze_fireballs(dt)
        if (
            not self.player.movement_ready
            or self.world.dimension_revision != active_revision
            or int(getattr(self, "_combat_epoch", 0)) != active_combat_epoch
        ):
            self.clear_projectiles()
            return
        spawn_budget = MOB_SPAWNS_PER_FRAME
        for state in tuple(self.mobs):
            if (
                not self.player.movement_ready
                or self.world.dimension_revision != active_revision
                or int(getattr(self, "_combat_epoch", 0)) != active_combat_epoch
            ):
                self.clear_projectiles()
                return
            state.action_cooldown = max(0.0, state.action_cooldown - dt)
            state.hop_cooldown = max(0.0, state.hop_cooldown - dt)
            state.hop_remaining = max(0.0, state.hop_remaining - dt)
            state.portal_cooldown = max(0.0, state.portal_cooldown - dt)
            state.enderman_teleport_cooldown = max(
                0.0,
                state.enderman_teleport_cooldown - dt,
            )
            if self._step_boat_passenger(state, dt):
                continue
            if not state.entity.enabled:
                if state.dynamic_spawn and not state.preserve_on_respawn and state.pending_dimension is None:
                    continue
                if (state.dynamic_spawn and state.blueprint.key in ("wither", "shulker")
                    and state.stored_position is not None
                    and math.hypot(state.stored_position[0] - float(self.player.x), state.stored_position[2] - float(self.player.z)) > MOB_REPOSITION_DISTANCE):
                    continue
                if (
                    state.pending_dimension is not None
                    and state.pending_dimension != self.world.dimension
                ) or (
                    state.pending_dimension is None
                    and state.resident_dimension != self.world.dimension
                    and not self._natural_slot_can_migrate_here(state)
                ):
                    continue
                if state.respawn_delay > 0.0:
                    state.respawn_delay = max(0.0, state.respawn_delay - dt)
                    continue
                if spawn_budget <= 0:
                    continue
                spawn_budget -= 1
                self._respawn(state)
                continue

            entity = state.entity
            self._update_hurt_visual(state, dt)
            if self._update_pending_death(state, dt):
                continue
            if self._update_enderman_water(state, dt):
                continue
            if self._update_sunlight_burning(state, dt):
                continue
            if self._update_portal_contact(state, dt):
                continue
            self._update_hoglin_conversion(state, dt)
            barter_generation = state.generation
            self._update_piglin_barter(state, dt)
            if (not self.player.movement_ready
                or self.world.dimension_revision != active_revision
                or int(getattr(self, "_combat_epoch", 0)) != active_combat_epoch):
                self.clear_projectiles()
                return
            if (state.generation != barter_generation or not state.entity.enabled
                or state.health <= 0 or state.death_started):
                continue
            if state.blueprint.key == "enderman":
                self._enderman_block_controller().update(state, dt)
            self._update_idle_sound(state, dt)
            state.age_ticks += dt * 20.0
            was_angry = state.anger_remaining > 0.0
            state.anger_remaining = max(0.0, state.anger_remaining - dt)
            if state.blueprint.key == "enderman" and state.anger_remaining <= 0.0:
                self._update_enderman_gaze(state, dt)
            state.attack_ticks_remaining = max(
                0.0, state.attack_ticks_remaining - dt * 20.0
            )
            if (
                was_angry
                and state.anger_remaining <= 0.0
                and state.blueprint.key
                in ("iron_golem", "enderman", "piglin", "zombified_piglin", "wolf")
            ):
                state.moving = False
                state.attack_ticks_remaining = 0.0
                state.enderman_stare_elapsed = 0.0
            if state.blueprint.key == "wolf":
                self._sync_wolf_anger_visual(state)
            if self.minecraft_skin:
                entity.set_shader_input("mob_age_ticks", float(state.age_ticks))
                entity.set_shader_input(
                    "mob_attack_ticks", float(state.attack_ticks_remaining)
                )

            dx = float(entity.x - self.player.x)
            dz = float(entity.z - self.player.z)
            distance_sq = dx * dx + dz * dz
            if self.minecraft_skin:
                bow_pose = (
                    (state.blueprint.key == "skeleton" or self._piglin_is_hunter(state))
                    and SKELETON_SHOOT_MIN_DISTANCE ** 2
                    <= distance_sq
                    <= SKELETON_SHOOT_MAX_DISTANCE ** 2
                    and abs(float(entity.y - self.player.y)) < 5.0
                )
                if ((self._piglin_is_hunter(state) or state.blueprint.key == "skeleton")
                    and state.combat_target is not None):
                    bow_pose = True
                entity.set_shader_input("mob_bow_pose", 1.0 if bow_pose else 0.0)
            if distance_sq > MOB_REPOSITION_DISTANCE * MOB_REPOSITION_DISTANCE:
                if state.dynamic_spawn and state.blueprint.key in ("wither", "shulker"):
                    state.stored_position = (float(entity.x), float(entity.y), float(entity.z))
                    state.preserve_on_respawn = True
                    entity.enabled = False
                    continue
                entity.enabled = False
                self._restore_native_spawn_identity(state)
                state.stored_position = None
                state.portal_exit_position = None
                state.fuse_remaining = -1.0
                state.anger_remaining = 0.0
                state.enderman_stare_elapsed = 0.0
                state.enderman_teleport_cooldown = 0.0
                state.enderman_water_damage_cooldown = 0.0
                state.attack_ticks_remaining = 0.0
                state.portal_contact_elapsed = 0.0
                state.spawned_in_cave = False
                state.preserve_on_respawn = False
                state.burning_in_sun = False
                state.fire_remaining = 0.0
                state.sun_damage_cooldown = 0.0
                state.lava_damage_cooldown = 0.0
                self._set_burning_visual(state, False)
                self._set_hurt_visual(state, 0.0)
                state.respawn_delay = state.rng.uniform(0.15, 0.8)
                continue

            trading = self._villager_is_trading(state) or self._piglin_is_bartering(state)
            if trading:
                self._wake_villager(state)
            elif self._step_villager_sleep(state, dt):
                continue
            if state.blueprint.key == "wither":
                self._update_wither(state, dt)
                continue
            if state.blueprint.key == "shulker":
                controller = getattr(self, "end_mobs", None)
                if controller is not None:
                    controller.update_shulker(state, dt)
                continue

            if state.blueprint.key == "creeper" and self._update_creeper_fuse(state, dt, distance_sq):
                continue

            if trading:
                # Keep the normal vertical settling, hurt/death, hazards and
                # portal lifecycle. Only this vendor's navigation yields to
                # the customer; ordinary AI resumes as soon as trading ends.
                state.moving = False
                state.desired_yaw = math.degrees(math.atan2(-dx, -dz)) % 360.0
                state.ai_remaining = 0.0
                # Navigation probes the next column ahead. Once horizontal
                # movement stops, settle onto support in the current column.
                feet_y = _find_nearby_walkable_feet_y(
                    self.world,
                    float(entity.x),
                    float(entity.z),
                    float(entity.y),
                    clearance=self._mob_required_clearance(state),
                )
                if feet_y is not None:
                    state.target_feet_y = feet_y
            else:
                state.ai_remaining -= dt
                if state.ai_remaining <= 0.0:
                    state.ai_remaining += MOB_AI_INTERVAL
                    self._tick_ai(state, sample_gaze=False)

            yaw_error = ((state.desired_yaw - float(entity.rotation_y) + 180.0) % 360.0) - 180.0
            max_turn = MOB_TURN_SPEED * dt
            proposed_yaw = float(entity.rotation_y) + max(
                -max_turn, min(max_turn, yaw_error)
            )
            if state.blueprint.key in ("enderman", "magma_cube", "spider", "wolf"):
                turn_position = (
                    float(entity.x),
                    max(float(entity.y), float(state.target_feet_y)),
                    float(entity.z),
                )
                if (
                    self._mob_position_clear(
                        state, turn_position, yaw=proposed_yaw
                    )
                    and (state.blueprint.key != "enderman" or self._mob_position_avoids_enderman_hazards(
                        state, turn_position, yaw=proposed_yaw
                    ))
                ):
                    entity.rotation_y = proposed_yaw
            else:
                entity.rotation_y = proposed_yaw

            target_walk_amount = 0.0
            if state.moving and abs(yaw_error) < (20.0 if state.blueprint.key == "silverfish" else 65.0):
                yaw_radians = math.radians(float(entity.rotation_y))
                aggressive = self._mob_is_aggressive(state)
                speed = (
                    max(MOB_HOSTILE_SPEED, state.blueprint.speed)
                    if aggressive or state.combat_target is not None
                    else max(MOB_PASSIVE_SPEED, state.blueprint.speed)
                )
                if state.blueprint.key == "magma_cube":
                    speed *= 0.65 + state.magma_size * 0.17
                step = speed * dt
                if state.blueprint.key == "silverfish" and state.silverfish_waypoint is not None:
                    step = min(step, math.hypot(
                        state.silverfish_waypoint[0] - float(entity.x),
                        state.silverfish_waypoint[2] - float(entity.z),
                    ))
                step_x = math.sin(yaw_radians) * step
                step_z = math.cos(yaw_radians) * step
                step_x, _, step_z = self._mob_cobweb_displacement(
                    state, (step_x, 0.0, step_z), dt,
                )
                travelled = math.hypot(step_x, step_z)
                speed = travelled / max(dt, 1.0e-9)
                if state.blueprint.key == "silverfish":
                    # Step onto a neighbouring block before crossing its edge.
                    # Checking at the future height then moving at the old
                    # height would lodge the short body inside portal steps.
                    start_position = tuple(map(float, entity.position))
                    for axis, delta in ((0, step_x), (2, step_z)):
                        candidate = list(map(float, entity.position))
                        candidate[axis] += delta
                        if not self._mob_position_clear(state, tuple(candidate)):
                            rise = float(state.target_feet_y) - float(entity.y)
                            raised = (candidate[0], float(state.target_feet_y), candidate[2])
                            current_raised = (float(entity.x), raised[1], float(entity.z))
                            if not (0.0 < rise <= MOB_MAX_STEP + 1.0e-5
                                    and self._silverfish_transition_clear(state, tuple(entity.position), current_raised)
                                    and self._mob_position_clear(state, raised)):
                                continue
                            candidate[1] = raised[1]
                        entity.position = tuple(candidate)
                    travelled = math.hypot(float(entity.x) - start_position[0],
                                           float(entity.z) - start_position[2])
                    if travelled <= 1.0e-9:
                        state.moving = False
                        state.silverfish_waypoint = None
                elif state.blueprint.key in ("enderman", "magma_cube", "spider", "wolf"):
                    # The look-ahead query in ``_tick_ai`` resolves the next
                    # walkable floor, but a single center voxel cannot protect
                    # the Enderman's tall, rotation-dependent model from a
                    # side wall or narrow doorway.  Test each horizontal axis
                    # independently so it can slide along a wall without ever
                    # committing an intersecting position.
                    start_x = float(entity.x)
                    start_z = float(entity.z)
                    collision_y = (
                        float(entity.y) if state.blueprint.key == "spider"
                        else max(float(entity.y), float(state.target_feet_y))
                    )
                    next_x = start_x
                    next_z = start_z
                    if abs(step_x) > 1.0e-9:
                        candidate_x = (start_x + step_x, collision_y, start_z)
                        if (
                            self._mob_position_clear(state, candidate_x)
                            and (state.blueprint.key != "enderman" or self._mob_position_avoids_enderman_hazards(
                                state, candidate_x
                            ))
                        ):
                            next_x += step_x
                    if abs(step_z) > 1.0e-9:
                        candidate_z = (next_x, collision_y, start_z + step_z)
                        if (
                            self._mob_position_clear(state, candidate_z)
                            and (state.blueprint.key != "enderman" or self._mob_position_avoids_enderman_hazards(
                                state, candidate_z
                            ))
                        ):
                            next_z += step_z
                    entity.x = next_x
                    entity.z = next_z
                    travelled = math.hypot(next_x - start_x, next_z - start_z)
                    if travelled <= 1.0e-9:
                        climbed = self._try_spider_climb(state, dt)
                        state.moving = climbed
                        if state.blueprint.key == "enderman" and state.anger_remaining > 0.0:
                            self._try_enderman_teleport(state)
                        if climbed:
                            travelled = SPIDER_CLIMB_SPEED * dt
                else:
                    entity.x += step_x
                    entity.z += step_z
                # Step phase follows distance, so feet slow down with the mob.
                state.walk_phase = (
                    state.walk_phase + travelled * 4.0
                ) % 1048576.0
                if travelled > 1.0e-9:
                    target_walk_amount = min(1.0, speed / 5.0)
            blend = min(1.0, dt * MOB_WALK_BLEND_SPEED)
            state.walk_amount += (target_walk_amount - state.walk_amount) * blend
            entity.set_shader_input("mob_walk_phase", float(state.walk_phase))
            entity.set_shader_input("mob_walk_amount", float(state.walk_amount))
            before_settling_y = float(entity.y)
            proposed_y = float(entity.y) + (
                state.target_feet_y - float(entity.y)
            ) * min(1.0, dt * 9.0)
            if state.blueprint.key in ("spider", "silverfish"):
                # Side-wall climbing and descending must never move the wide
                # body through a ceiling, floor or the edge of a step.
                if self._mob_position_clear(
                    state, (float(entity.x), proposed_y, float(entity.z))
                ):
                    entity.y = proposed_y
            else:
                entity.y = proposed_y
            if state.blueprint.key == "magma_cube" and state.hop_remaining > 0.0:
                hop_progress = 1.0 - state.hop_remaining / MAGMA_CUBE_HOP_SECONDS
                hop_y = state.target_feet_y + math.sin(
                    max(0.0, min(1.0, hop_progress)) * math.pi
                ) * (0.25 + state.magma_size * 0.13)
                if self._mob_position_clear(state, (float(entity.x), hop_y, float(entity.z))):
                    entity.y = hop_y
                else:
                    entity.y = state.target_feet_y
            elif state.blueprint.key == "blaze":
                entity.y = (
                    state.target_feet_y
                    + BLAZE_HOVER_HEIGHT
                    + math.sin(state.age_ticks * 0.075) * BLAZE_HOVER_AMPLITUDE
                )
            # Hopping and hovering have their own target-height branches;
            # constrain their final travel too, without slowing AI/fire clocks.
            desired_y = float(entity.y)
            entity.y = before_settling_y
            _, slowed_y, _ = self._mob_cobweb_displacement(
                state, (0.0, desired_y - before_settling_y, 0.0), dt,
            )
            entity.y = before_settling_y + slowed_y
            entity.rotation_x += (0.0 - float(entity.rotation_x)) * min(1.0, dt * 12.0)
            entity.rotation_z += (0.0 - float(entity.rotation_z)) * min(1.0, dt * 11.0)

            # Contact formed during this walk must seat the mob before its
            # same-frame melee can hit the player in the front seat.
            if self._capture_boat_contact(state):
                state.attack_ticks_remaining = 0.0
                state.fuse_remaining = -1.0
                continue
            if self._try_mob_target_attack(state):
                continue
            if state.blueprint.key == "piglin" and self._piglin_is_hunter(state):
                if (self._mob_is_aggressive(state) and state.action_cooldown <= 0.0
                    and 3.0 ** 2 <= distance_sq <= 16.0 ** 2
                    and self._mob_has_clear_path_to_player(state)):
                    self._shoot_arrow(state)
                    state.action_cooldown = 2.0
                elif distance_sq < 3.0 ** 2:
                    self._try_nether_melee(state, distance_sq)
            elif state.blueprint.key == "zombie":
                if (
                    state.action_cooldown <= 0.0
                    and distance_sq <= ZOMBIE_HIT_DISTANCE * ZOMBIE_HIT_DISTANCE
                    and abs(float(entity.y - self.player.y)) < 2.2
                ):
                    state.action_cooldown = ZOMBIE_HIT_COOLDOWN
                    entity.rotation_x = -12.0
                    self._play_mob_sound(state, "attack")
                    if self.ui is not None:
                        self.ui.take_damage(ZOMBIE_HIT_DAMAGE, source="Zombie strike")
            elif state.blueprint.key == "enderman":
                self._try_enderman_melee(state, distance_sq)
            elif state.blueprint.key == "spider":
                self._try_spider_melee(state, distance_sq)
            elif state.blueprint.key == "silverfish":
                self._try_silverfish_melee(state, distance_sq)
            elif state.blueprint.key == "wolf":
                self._try_wolf_melee(state, distance_sq)
            elif state.blueprint.key == "skeleton":
                if (
                    state.action_cooldown <= 0.0
                    and SKELETON_SHOOT_MIN_DISTANCE ** 2 <= distance_sq <= SKELETON_SHOOT_MAX_DISTANCE ** 2
                    and abs(float(entity.y - self.player.y)) < 5.0
                ):
                    state.action_cooldown = SKELETON_SHOT_COOLDOWN
                    self._shoot_arrow(state)
            elif state.blueprint.key == "blaze":
                if (
                    state.action_cooldown <= 0.0
                    and BLAZE_SHOOT_MIN_DISTANCE ** 2
                    <= distance_sq
                    <= BLAZE_SHOOT_MAX_DISTANCE ** 2
                    and abs(float(entity.y - self.player.y)) < 7.0
                    and self._mob_has_clear_path_to_player(state)
                ):
                    state.action_cooldown = BLAZE_SHOT_COOLDOWN
                    self._shoot_blaze_fireball(state)
            elif state.blueprint.key in NETHER_MELEE_RULES:
                self._try_nether_melee(state, distance_sq)
            elif state.blueprint.key == "iron_golem":
                if (
                    state.anger_remaining > 0.0
                    and state.action_cooldown <= 0.0
                    and distance_sq <= IRON_GOLEM_HIT_DISTANCE ** 2
                    and abs(float(entity.y - self.player.y)) < 3.0
                    and self._golem_faces_player(state)
                    and self._mob_has_clear_path_to_player(state)
                ):
                    state.action_cooldown = IRON_GOLEM_HIT_COOLDOWN
                    state.attack_ticks_remaining = IRON_GOLEM_ATTACK_TICKS
                    state.moving = False
                    self._play_mob_sound(state, "attack")
                    if self.minecraft_skin:
                        entity.set_shader_input(
                            "mob_attack_ticks", IRON_GOLEM_ATTACK_TICKS
                        )
                    # Apply the launch before damage.  GameUI's
                    # death/respawn path deliberately clears vertical speed,
                    # so a lethal hit cannot launch the respawned player.
                    self.player.vertical_velocity = max(
                        float(self.player.vertical_velocity), 8.0
                    )
                    self.player.grounded = False
                    if self.ui is not None:
                        damage = 8 + state.rng.randrange(15)
                        self.ui.take_damage(damage, source="Iron Golem strike")

        if (
            self.player.movement_ready
            and self.world.dimension_revision == active_revision
            and int(getattr(self, "_combat_epoch", 0)) == active_combat_epoch
        ):
            self._update_villager_conversations(dt)
            self._update_actor_lighting()

    def _sync_wolf_anger_visual(self, state: MobState) -> None:
        if state.blueprint.key != "wolf":
            state.wolf_angry_visual = False
            return
        angry = state.anger_remaining > 0.0
        texture = getattr(self, "textures", {}).get("wolf_angry" if angry else "wolf")
        if texture is not None:
            state.entity.texture = texture
        state.wolf_angry_visual = angry

    def _try_wolf_melee(self, state: MobState, distance_sq: float | None = None) -> bool:
        if state.blueprint.key != "wolf" or state.anger_remaining <= 0.0:
            return False
        if distance_sq is None:
            distance_sq = ((float(state.entity.x) - float(self.player.x)) ** 2
                           + (float(state.entity.z) - float(self.player.z)) ** 2)
        if (state.action_cooldown > 0.0 or distance_sq > WOLF_HIT_DISTANCE ** 2
            or abs(float(state.entity.y) - float(self.player.y)) >= 1.4
            or not self._mob_faces_player(state)
            or not self._mob_has_clear_path_to_player(state)):
            return False
        state.action_cooldown = WOLF_HIT_COOLDOWN
        state.attack_ticks_remaining = 8.0
        state.entity.rotation_x = -10.0
        self._play_mob_sound(state, "attack")
        if self.ui is not None:
            self.ui.take_damage(WOLF_HIT_DAMAGE, source="Wolf bite")
        return True

    def _mob_faces_player(self, state: MobState) -> bool:
        dx = float(self.player.x - state.entity.x)
        dz = float(self.player.z - state.entity.z)
        if dx * dx + dz * dz <= 1e-9:
            return True
        target_yaw = math.degrees(math.atan2(dx, dz)) % 360.0
        yaw_error = (
            (target_yaw - float(state.entity.rotation_y) + 180.0) % 360.0
        ) - 180.0
        return abs(yaw_error) <= 75.0

    def _golem_faces_player(self, state: MobState) -> bool:
        """Compatibility wrapper retained for the focused golem tests."""

        return self._mob_faces_player(state)

    def _try_spider_melee(
        self, state: MobState, distance_sq: float | None = None,
    ) -> bool:
        """Deliver one short-range bite through the shared combat path."""

        if state.blueprint.key != "spider" or not self._mob_is_aggressive(state):
            return False
        if distance_sq is None:
            dx = float(state.entity.x - self.player.x)
            dz = float(state.entity.z - self.player.z)
            distance_sq = dx * dx + dz * dz
        if (
            state.action_cooldown > 0.0
            or float(distance_sq) > SPIDER_HIT_DISTANCE ** 2
            or abs(float(state.entity.y - self.player.y)) >= 1.5
            or not self._mob_faces_player(state)
            or not self._mob_has_clear_path_to_player(state)
        ):
            return False
        state.action_cooldown = SPIDER_HIT_COOLDOWN
        state.attack_ticks_remaining = 8.0
        state.entity.rotation_x = -8.0
        self._play_mob_sound(state, "attack")
        if self.minecraft_skin:
            state.entity.set_shader_input("mob_attack_ticks", 8.0)
        if self.ui is not None:
            self.ui.take_damage(SPIDER_HIT_DAMAGE, source="Spider bite")
        return True

    def _try_silverfish_melee(
        self, state: MobState, distance_sq: float | None = None,
    ) -> bool:
        """A grounded short-range bite, blocked by solid walls and cooldown."""
        if state.blueprint.key != "silverfish":
            return False
        if distance_sq is None:
            distance_sq = ((float(state.entity.x) - float(self.player.x)) ** 2
                           + (float(state.entity.z) - float(self.player.z)) ** 2)
        if (state.action_cooldown > 0.0 or distance_sq > SILVERFISH_HIT_DISTANCE ** 2
            or float(state.entity.y) + SILVERFISH_HEIGHT <= float(self.player.y)
            or float(state.entity.y) >= float(self.player.y) + float(getattr(self.player, "height", 1.8))
            or not self._mob_faces_player(state)
            or not self._mob_has_clear_path_to_player(state)):
            return False
        state.action_cooldown = SILVERFISH_HIT_COOLDOWN
        state.attack_ticks_remaining = 6.0
        state.moving = False
        if self.ui is not None:
            self.ui.take_damage(SILVERFISH_HIT_DAMAGE, source="Silverfish bite")
        return True

    def _spider_wall_ahead(self, state: MobState, distance: float = 0.12) -> bool:
        if state.blueprint.key != "spider":
            return False
        yaw = math.radians(float(state.desired_yaw))
        position = (
            float(state.entity.x) + math.sin(yaw) * distance,
            float(state.entity.y),
            float(state.entity.z) + math.cos(yaw) * distance,
        )
        return not self._mob_position_clear(state, position)

    def _try_spider_climb(self, state: MobState, dt: float) -> bool:
        """Climb only a touched wall, checking the complete swept body."""

        elapsed = max(0.0, min(0.1, float(dt)))
        if (
            state.blueprint.key != "spider"
            or not state.moving
            or elapsed <= 0.0
            or not self._spider_wall_ahead(state)
        ):
            return False
        next_y = float(state.entity.y) + SPIDER_CLIMB_SPEED * elapsed
        position = (float(state.entity.x), next_y, float(state.entity.z))
        # A climb advances at most .16 blocks, less than the spider's body
        # height, so consecutive AABBs cover its entire upward sweep.
        if not self._mob_position_clear(state, position):
            return False
        state.entity.y = next_y
        state.target_feet_y = next_y
        return True

    def _try_enderman_melee(
        self,
        state: MobState,
        distance_sq: float | None = None,
    ) -> bool:
        """Apply one angry Enderman strike through the shared player UI path."""

        if state.blueprint.key != "enderman" or state.anger_remaining <= 0.0:
            return False
        if distance_sq is None:
            dx = float(state.entity.x - self.player.x)
            dz = float(state.entity.z - self.player.z)
            distance_sq = dx * dx + dz * dz
        if (
            state.action_cooldown > 0.0
            or float(distance_sq) > ENDERMAN_HIT_DISTANCE ** 2
            or abs(float(state.entity.y - self.player.y)) >= 3.2
            or not self._mob_faces_player(state)
            or not self._mob_has_clear_path_to_player(state)
        ):
            return False

        state.action_cooldown = ENDERMAN_HIT_COOLDOWN
        state.attack_ticks_remaining = 10.0
        state.moving = False
        self._play_mob_sound(state, "attack")
        if self.minecraft_skin:
            state.entity.set_shader_input("mob_attack_ticks", 10.0)
        if self.ui is not None:
            self.ui.take_damage(ENDERMAN_HIT_DAMAGE, source="Enderman strike")
        return True

    def _mob_has_clear_path_to_player(self, state: MobState) -> bool:
        start = (
            float(state.entity.x),
            float(state.entity.y) + float(state.blueprint.eye_height),
            float(state.entity.z),
        )
        target = (
            float(self.player.x),
            float(self.player.y) + float(getattr(self.player, "height", 1.8)) * 0.55,
            float(self.player.z),
        )
        direction = tuple(target[index] - start[index] for index in range(3))
        distance = math.sqrt(sum(component * component for component in direction))
        if distance <= 1e-6:
            return True
        hit = voxel_dda(
            start,
            direction,
            distance,
            self.world.get_block,
            is_solid_block,
        )
        return hit is None or hit.distance >= distance - 0.05

    def _player_is_staring_at_enderman(self, state: MobState) -> bool:
        """Use a distance-scaled gaze cone plus voxel line of sight."""

        if state.blueprint.key != "enderman":
            return False
        player_height = max(0.1, float(getattr(self.player, "height", 1.8)))
        camera_parented_to_player = getattr(camera, "parent", None) is self.player
        camera_origin = getattr(camera, "world_position", None)
        camera_forward = getattr(camera, "world_forward", None)
        if camera_forward is None:
            camera_forward = getattr(camera, "forward", None)
        if (
            camera_parented_to_player
            and camera_origin is not None
            and camera_forward is not None
            and all(hasattr(camera_origin, axis) for axis in ("x", "y", "z"))
            and all(hasattr(camera_forward, axis) for axis in ("x", "y", "z"))
        ):
            player_eye = (
                float(camera_origin.x),
                float(camera_origin.y),
                float(camera_origin.z),
            )
            look = (
                float(camera_forward.x),
                float(camera_forward.y),
                float(camera_forward.z),
            )
            look_length = math.sqrt(sum(component * component for component in look))
            if look_length <= 1.0e-9:
                return False
            look = tuple(component / look_length for component in look)
        else:
            player_eye = (
                float(self.player.x),
                float(self.player.y)
                + float(getattr(self.player, "eye_height", player_height * 0.90)),
                float(self.player.z),
            )
            yaw = math.radians(float(getattr(self.player, "rotation_y", 0.0)))
            pitch = math.radians(float(getattr(self.player, "pitch", 0.0)))
            horizontal = math.cos(pitch)
            look = (
                math.sin(yaw) * horizontal,
                -math.sin(pitch),
                math.cos(yaw) * horizontal,
            )
        enderman_eye = (
            float(state.entity.x),
            float(state.entity.y) + float(state.blueprint.eye_height),
            float(state.entity.z),
        )
        toward = tuple(enderman_eye[index] - player_eye[index] for index in range(3))
        distance = math.sqrt(sum(component * component for component in toward))
        if distance <= 1.0e-6 or distance > ENDERMAN_STARE_DISTANCE:
            return False
        dot = sum(
            look[index] * toward[index] / distance
            for index in range(3)
        )
        if dot <= 1.0 - 0.025 / distance:
            return False

        hit = voxel_dda(
            player_eye,
            toward,
            distance,
            self.world.get_block,
            is_solid_block,
        )
        return hit is None or hit.distance >= distance - 0.05

    def _update_enderman_gaze(self, state: MobState, dt: float) -> bool:
        """Accumulate real frame time so a 0.30 s stare is phase-independent."""

        if (
            state.blueprint.key != "enderman"
            or state.health <= 0
            or state.death_started
            or state.anger_remaining > 0.0
        ):
            return False
        if not self._player_is_staring_at_enderman(state):
            state.enderman_stare_elapsed = 0.0
            return False
        state.enderman_stare_elapsed += max(0.0, float(dt))
        state.desired_yaw = math.degrees(
            math.atan2(
                float(self.player.x - state.entity.x),
                float(self.player.z - state.entity.z),
            )
        ) % 360.0
        state.moving = False
        if state.enderman_stare_elapsed + 1.0e-9 < ENDERMAN_STARE_SECONDS:
            return False
        self._provoke_enderman(state, stared=True)
        return True

    def _provoke_enderman(self, state: MobState, *, stared: bool = False) -> None:
        """Enter the shared persistent-anger state without duplicating combat."""

        if state.blueprint.key != "enderman" or state.health <= 0:
            return
        newly_angry = state.anger_remaining <= 0.0
        state.anger_remaining = max(
            state.anger_remaining,
            state.rng.uniform(
                ENDERMAN_ANGER_MIN_SECONDS,
                ENDERMAN_ANGER_MAX_SECONDS,
            ),
        )
        state.enderman_stare_elapsed = 0.0
        dx_player = float(self.player.x - state.entity.x)
        dz_player = float(self.player.z - state.entity.z)
        state.desired_yaw = math.degrees(math.atan2(dx_player, dz_player)) % 360.0
        state.moving = True
        state.action_cooldown = min(state.action_cooldown, 0.15)
        if stared and newly_angry:
            self._play_mob_sound(state, "stare")

    def _set_hurt_visual(self, state: MobState, amount: float) -> None:
        amount = max(0.0, min(1.0, float(amount)))
        state.entity.set_shader_input("mob_hurt", amount)
        # ``mob_hurt`` is the authoritative custom-shader input.  ColorScale is
        # a useful fixed-pipeline fallback for portable/open-assets renderers.
        green_blue = round(255.0 - 155.0 * amount)
        state.entity.color = color.rgba32(255, green_blue, green_blue, 255)

    def _start_hurt_flash(self, state: MobState) -> None:
        state.hurt_flash_remaining = MOB_HURT_FLASH_SECONDS
        self._set_hurt_visual(state, 1.0)

    def _update_hurt_visual(self, state: MobState, dt: float) -> None:
        if state.hurt_flash_remaining <= 0.0:
            return
        state.hurt_flash_remaining = max(0.0, state.hurt_flash_remaining - dt)
        self._set_hurt_visual(
            state,
            state.hurt_flash_remaining / MOB_HURT_FLASH_SECONDS,
        )

    def _set_burning_visual(self, state: MobState, active: bool) -> None:
        """Keep the shader and optional flame-overlay adapter in sync."""

        enabled = bool(active)
        changed = state.burning != enabled
        state.burning = enabled
        state.entity.set_shader_input("mob_on_fire", 1.0 if enabled else 0.0)
        if not changed:
            return
        visuals = getattr(self, "burning_visuals", None)
        if visuals is None:
            return
        callback = getattr(visuals, "set_mob_burning", None)
        if not callable(callback):
            callback = getattr(visuals, "set_burning", None)
        if callable(callback):
            callback(state, enabled)
        elif callable(visuals):
            visuals(state, enabled)

    def _try_emit_pending_drop(self, state: MobState) -> bool:
        """Invoke one queued drop at most once without breaking combat."""

        if state.drop_emitted:
            state.pending_drop = None
            return True
        event = state.pending_drop
        if event is None or state.drop_attempts >= MOB_DROP_MAX_ATTEMPTS:
            return False
        handler = getattr(self, "_drop_handler", None)
        if not callable(handler):
            # Preserve the previous no-handler semantics: there is no item
            # layer to notify, so this death's drop request is complete.
            state.drop_emitted = True
            state.pending_drop = None
            return True
        # Commit delivery before crossing the adapter boundary.  A callback can
        # create pickups and then raise, so retrying it would make duplicated
        # loot possible.  The built-in item layer is responsible for its own
        # all-or-nothing handling; MobManager guarantees that combat continues.
        state.drop_attempts += 1
        state.drop_emitted = True
        state.pending_drop = None
        try:
            handler(event)
        except Exception:
            return False
        return True

    def _emit_mob_drop(
        self,
        state: MobState,
        *,
        cause: str,
        source: object | None,
    ) -> bool:
        if state.drop_emitted or state.drop_attempts >= MOB_DROP_MAX_ATTEMPTS:
            return state.drop_emitted
        if state.pending_drop is None:
            from piglin_barter import worn_piglin_gold_items
            state.pending_drop = MobDropEvent(
                species=state.blueprint.key,
                display_name=state.blueprint.display_name,
                position=(
                    float(state.entity.x),
                    float(state.entity.y) + 0.35,
                    float(state.entity.z),
                ),
                dimension=str(self.world.dimension),
                cause=str(cause),
                source=source,
                size=state.magma_size if state.blueprint.key == "magma_cube" else 1,
                carried_block=(self._enderman_block_controller().take_for_drop(state)
                               if state.enderman_carried_block != AIR else AIR),
                equipment=(worn_piglin_gold_items(state.equipment or ())
                           if state.blueprint.key == "piglin" else ()),
            )
        return self._try_emit_pending_drop(state)

    def _close_villager_trade(self, state: MobState) -> None:
        if self._villager_is_trading(state):
            close = getattr(self.ui, "hide_villager_trade", None)
            if callable(close):
                close()

    def _forget_mob_target(self, state: MobState) -> None:
        """Detach a dead/recycled actor before its pool slot can be reused."""
        state.combat_target = None
        state.combat_target_generation = -1
        for attacker in getattr(self, "mobs", ()):
            if attacker.combat_target is state:
                attacker.combat_target = None
                attacker.combat_target_generation = -1
                attacker.ai_remaining = 0.0
        for projectile in (*getattr(self, "arrows", ()),
                           *getattr(self, "blaze_fireballs", ())):
            if projectile.target is state:
                projectile.entity.enabled = False
                projectile.lifetime = 0.0
                projectile.target = None
                projectile.target_generation = -1

    def _begin_death(
        self,
        state: MobState,
        *,
        cause: str = "environment",
        source: object | None = None,
        drops: bool = True,
    ) -> None:
        """Keep the lethal hurt tint visible before recycling the pool slot."""

        if state.death_started:
            return
        self._cancel_piglin_barter(state)
        self._close_villager_trade(state)
        self._wake_villager(state)
        self._forget_mob_target(state)
        state.death_started = True
        # Detach before the external loot callback can save or re-enter combat.
        # A dead passenger must never remain in the fleet's durable snapshot.
        self._release_boat_passenger(state)
        end_mobs = getattr(self, "end_mobs", None)
        if end_mobs is not None:
            end_mobs.on_death(state)
        state.drop_emitted = False
        state.pending_drop = None
        state.drop_attempts = 0
        state.health = 0
        if state.blueprint.key == "villager":
            record = getattr(self, "_villager_reputations", {}).get(state.villager_reputation_id)
            if record is not None:
                record.health = 0.0
        state.death_delay_remaining = MOB_HURT_FLASH_SECONDS
        state.moving = False
        state.action_cooldown = max(state.action_cooldown, MOB_HURT_FLASH_SECONDS)
        state.fuse_remaining = -1.0
        state.attack_ticks_remaining = 0.0
        self._play_mob_sound(state, "death")
        if drops:
            self._emit_mob_drop(state, cause=cause, source=source)
        if state.blueprint.key == "magma_cube":
            self._split_magma_cube(state)

    def _damage_state(
        self,
        state: MobState,
        amount: int,
        *,
        cause: str,
        source: object | None = None,
        drops: bool = True,
    ) -> bool:
        """Apply all mob damage through one hurt/death/audio/drop path."""

        if not state.entity.enabled or state.health <= 0 or state.death_started:
            return False
        if cause == "player" or source is self.player:
            self._cancel_piglin_barter(state)
        if state.blueprint.key == "villager":
            self.villager_profile(state)
        self._close_villager_trade(state)
        self._wake_villager(state)
        incoming = max(1, int(amount))
        if state.blueprint.key == "shulker" and state.shulker_open < .15:
            incoming = max(1, math.ceil(incoming * .25))
        state.health -= incoming
        self._record_villager_damage(
            state,
            player_caused=cause == "player" or source is self.player,
        )
        self._start_hurt_flash(state)
        if state.health <= 0:
            self._begin_death(
                state,
                cause=cause,
                source=source,
                drops=drops,
            )
        else:
            self._play_mob_sound(state, "hurt")
            end_mobs = getattr(self, "end_mobs", None)
            if (state.blueprint.key == "shulker" and state.health < 15
                and state.rng.random() < .25 and end_mobs is not None):
                end_mobs.teleport(state)
        return True

    def _update_pending_death(self, state: MobState, dt: float) -> bool:
        if state.death_delay_remaining <= 0.0:
            return False
        if state.pending_drop is not None:
            self._try_emit_pending_drop(state)
        state.death_delay_remaining = max(
            0.0,
            state.death_delay_remaining - max(0.0, float(dt)),
        )
        if state.death_delay_remaining <= 0.0:
            self._kill_mob(state, state.rng.uniform(2.0, 4.5))
        return True

    def _mob_touches_liquid(self, state: MobState, block_id: int) -> bool:
        overlap_fraction = getattr(self.world, "fluid_overlap_fraction", None)
        if callable(overlap_fraction):
            # Query the world's stepped liquid volume when available.  This
            # prevents a one-level stream from affecting a mob whose feet are
            # physically above its lowered surface while retaining support for
            # older worlds through the cell-sampling fallback below.
            half_x, half_z = self._mob_horizontal_half_extents(state)
            feet = float(state.entity.y) + 0.02
            head = max(feet + 0.10, float(state.entity.y) + state.blueprint.eye_height)
            fraction = overlap_fraction(
                (
                    float(state.entity.x) - half_x,
                    feet,
                    float(state.entity.z) - half_z,
                ),
                (
                    float(state.entity.x) + half_x,
                    head,
                    float(state.entity.z) + half_z,
                ),
                int(block_id),
            )
            return float(fraction) > 0.0
        x = math.floor(float(state.entity.x))
        z = math.floor(float(state.entity.z))
        feet_y = math.floor(float(state.entity.y) + 0.05)
        eye_y = math.floor(float(state.entity.y) + state.blueprint.eye_height)
        return any(
            self.world.get_block(x, y, z) == int(block_id)
            for y in {feet_y, eye_y}
        )

    def _mob_is_in_water(self, state: MobState) -> bool:
        return self._mob_touches_liquid(state, WATER)

    def _mob_is_in_lava(self, state: MobState) -> bool:
        return self._mob_touches_liquid(state, LAVA)

    def _mob_is_in_cobweb(self, state: MobState, position: Vec3 | None = None) -> bool:
        """Use collision body bounds, including torso and rotated wide models."""

        center_x, feet_y, center_z = map(
            float, state.entity.position if position is None else position
        )
        half_x, half_z = self._mob_horizontal_half_extents(state)
        height = self._mob_collision_height(state)
        epsilon = 1.0e-5
        return any(
            self.world.get_block(x, y, z) == COBWEB
            for x in range(math.floor(center_x - half_x + epsilon),
                           math.floor(center_x + half_x - epsilon) + 1)
            for y in range(math.floor(feet_y + epsilon),
                           math.floor(feet_y + height - epsilon) + 1)
            for z in range(math.floor(center_z - half_z + epsilon),
                           math.floor(center_z + half_z - epsilon) + 1)
        )

    def _mob_cobweb_displacement(
        self, state: MobState, displacement: Vec3, seconds: float,
    ) -> Vec3:
        """Entangle actual travel, while spiders move freely through their webs."""

        if state.blueprint.key.rsplit(":", 1)[-1] == "spider":
            return displacement
        candidate = tuple(float(state.entity.position[axis]) + displacement[axis]
                          for axis in range(3))
        if not (self._mob_is_in_cobweb(state)
                or self._mob_is_in_cobweb(state, candidate)):
            return displacement
        elapsed = max(0.0, float(seconds))
        return (
            displacement[0] * MOB_COBWEB_MOVE_MULTIPLIER,
            max(-MOB_COBWEB_MAX_FALL_SPEED * elapsed,
                min(MOB_COBWEB_MAX_RISE_SPEED * elapsed, displacement[1])),
            displacement[2] * MOB_COBWEB_MOVE_MULTIPLIER,
        )

    def _mob_is_in_fire(self, state: MobState) -> bool:
        """Detect fire throughout the same complete AABB used for collision.

        Fire is a non-solid block, so neither the solid-block query nor the
        world's fluid-overlap query can detect it. Wide bodies, rotated models,
        and flames touching only a mob's torso must still ignite the mob.
        """

        center_x, feet_y, center_z = map(float, state.entity.position)
        half_x, half_z = self._mob_horizontal_half_extents(state)
        height = self._mob_collision_height(state)
        epsilon = 1.0e-5
        for x in range(
            math.floor(center_x - half_x + epsilon),
            math.floor(center_x + half_x - epsilon) + 1,
        ):
            for y in range(
                math.floor(feet_y + epsilon),
                math.floor(feet_y + height - epsilon) + 1,
            ):
                for z in range(
                    math.floor(center_z - half_z + epsilon),
                    math.floor(center_z + half_z - epsilon) + 1,
                ):
                    if self.world.get_block(x, y, z) == FIRE:
                        return True
        return False

    def _update_enderman_water(self, state: MobState, dt: float) -> bool:
        """Damage a wet Enderman and give it an urgent dry teleport attempt."""

        if state.blueprint.key != "enderman":
            return False
        if not self._mob_is_in_water(state):
            state.enderman_water_damage_cooldown = 0.0
            return False

        water_context = (
            str(self.world.dimension),
            getattr(self.world, "dimension_revision", 0),
            int(getattr(self, "_combat_epoch", 0)),
            state.generation,
        )
        # Water must extinguish before the escape moves the mob onto dry land;
        # the following environmental-fire update can no longer see that dip.
        if self._update_sunlight_burning(state, 0.0):
            return True
        elapsed = max(0.0, float(dt))
        state.enderman_water_damage_cooldown -= elapsed
        if state.enderman_water_damage_cooldown <= 0.0:
            state.enderman_water_damage_cooldown = ENDERMAN_WATER_DAMAGE_INTERVAL
            damaged = self._damage_state(
                state,
                ENDERMAN_WATER_DAMAGE,
                cause="water",
                source=WATER,
            )
            if damaged and state.death_started:
                return True
        if water_context != (
            str(self.world.dimension),
            getattr(self.world, "dimension_revision", 0),
            int(getattr(self, "_combat_epoch", 0)),
            state.generation,
        ):
            return True
        self._try_enderman_teleport(state, urgent=True)
        return water_context != (
            str(self.world.dimension),
            getattr(self.world, "dimension_revision", 0),
            int(getattr(self, "_combat_epoch", 0)),
            state.generation,
        )

    def _mob_horizontal_half_extents(
        self,
        state: MobState,
        *,
        yaw: float | None = None,
    ) -> tuple[float, float]:
        """Return the gameplay body bounds, with model bounds as the fallback."""

        if state.blueprint.key == "shulker":
            # The shell occupies its attachment cell even while the visual
            # lid rotates. Expanding physics with its decorative corners would
            # wedge wall-mounted city Shulkers before their firing pose opens.
            return 0.5, 0.5
        if state.blueprint.key == "silverfish":
            return SILVERFISH_WIDTH * 0.5, SILVERFISH_WIDTH * 0.5
        if state.blueprint.key == "spider":
            # Spider legs animate outside their fixed square body.
            # Letting those decorative bounds define collision would prevent
            # spiders from entering broad, low cave passages or even turning.
            return SPIDER_WIDTH * 0.5, SPIDER_WIDTH * 0.5

        local_half_x: float
        local_half_z: float
        model_bounds = self._mob_visual_bounds(state)
        if bool(getattr(self, "minecraft_skin", False)) and model_bounds is not None:
            bounds_min, bounds_max = model_bounds
            local_half_x = max(abs(float(bounds_min[0])), abs(float(bounds_max[0])))
            local_half_z = max(abs(float(bounds_min[2])), abs(float(bounds_max[2])))
        else:
            blueprint_bounds = getattr(self, "blueprint_bounds", {}).get(
                state.blueprint.key
            )
            if blueprint_bounds is None:
                blueprint_bounds = _blueprint_bounds(state.blueprint)
            scale = float(state.blueprint.scale)
            local_half_x = float(blueprint_bounds[0]) * scale
            local_half_z = float(blueprint_bounds[2]) * scale

        # A mob can turn between liquid updates.  Rotate its local horizontal
        # bounds into a conservative world-aligned box so an edge-touch by a
        # cow or iron golem cannot be missed.
        yaw_degrees = (
            float(getattr(state.entity, "rotation_y", 0.0))
            if yaw is None
            else float(yaw)
        )
        yaw_radians = math.radians(yaw_degrees)
        cosine = abs(math.cos(yaw_radians))
        sine = abs(math.sin(yaw_radians))
        half_x = cosine * local_half_x + sine * local_half_z
        half_z = sine * local_half_x + cosine * local_half_z
        factor = state.magma_size / 2.0 if state.blueprint.key == "magma_cube" else 1.0
        return max(0.05, half_x * factor), max(0.05, half_z * factor)

    def _mob_collision_height(self, state: MobState) -> float:
        if state.blueprint.key == "silverfish":
            return SILVERFISH_HEIGHT
        if state.blueprint.key == "shulker":
            from end_mob_combat import shulker_bounds
            return shulker_bounds(state)[1][1]
        if state.blueprint.key == "spider":
            return SPIDER_HEIGHT
        model_bounds = self._mob_visual_bounds(state)
        if bool(getattr(self, "minecraft_skin", False)) and model_bounds is not None:
            bounds_min, bounds_max = model_bounds
            factor = state.magma_size / 2.0 if state.blueprint.key == "magma_cube" else 1.0
            if self._mob_is_boat_passenger(state):
                return factor * max(0.20, float(bounds_max[1]) - min(0.0, float(bounds_min[1])))
            return factor * max(
                0.20,
                float(state.blueprint.eye_height),
                float(bounds_max[1]) - min(0.0, float(bounds_min[1])),
            )
        blueprint_bounds = getattr(self, "blueprint_bounds", {}).get(
            state.blueprint.key
        )
        if blueprint_bounds is None:
            blueprint_bounds = _blueprint_bounds(state.blueprint)
        factor = state.magma_size / 2.0 if state.blueprint.key == "magma_cube" else 1.0
        return factor * max(
            0.20,
            float(state.blueprint.eye_height),
            float(blueprint_bounds[1]) * float(state.blueprint.scale),
        )

    def _mob_required_clearance(self, state: MobState) -> int:
        """Return whole air cells needed by this mob's complete body."""

        minimum = 1 if state.blueprint.key in ("magma_cube", "spider", "silverfish") else 2
        return max(minimum, int(math.ceil(self._mob_collision_height(state) - 1.0e-5)))

    def _mob_position_clear(
        self,
        state: MobState,
        position: tuple[float, float, float],
        *,
        yaw: float | None = None,
    ) -> bool:
        """Check a complete mob AABB against the world's solid-block rules."""

        center_x, feet_y, center_z = map(float, position)
        half_x, half_z = self._mob_horizontal_half_extents(state, yaw=yaw)
        height = self._mob_collision_height(state)
        epsilon = 1.0e-5
        ranges = (
            range(
                math.floor(center_x - half_x + epsilon),
                math.floor(center_x + half_x - epsilon) + 1,
            ),
            range(
                math.floor(feet_y + epsilon),
                math.floor(feet_y + height - epsilon) + 1,
            ),
            range(
                math.floor(center_z - half_z + epsilon),
                math.floor(center_z + half_z - epsilon) + 1,
            ),
        )
        checker = getattr(self.world, "is_solid", None)
        for x in ranges[0]:
            for y in ranges[1]:
                for z in ranges[2]:
                    blocked = (
                        bool(checker(x, y, z))
                        if callable(checker)
                        else is_solid_block(self.world.get_block(x, y, z))
                    )
                    if blocked:
                        return False
        return True

    def _mob_position_avoids_enderman_hazards(
        self,
        state: MobState,
        position: tuple[float, float, float],
        *,
        yaw: float | None = None,
    ) -> bool:
        """Reject liquid, fire and portal cells throughout an Enderman AABB."""

        center_x, feet_y, center_z = map(float, position)
        half_x, half_z = self._mob_horizontal_half_extents(state, yaw=yaw)
        height = self._mob_collision_height(state)
        epsilon = 1.0e-5
        for x in range(
            math.floor(center_x - half_x + epsilon),
            math.floor(center_x + half_x - epsilon) + 1,
        ):
            for y in range(
                math.floor(feet_y + epsilon),
                math.floor(feet_y + height - epsilon) + 1,
            ):
                for z in range(
                    math.floor(center_z - half_z + epsilon),
                    math.floor(center_z + half_z - epsilon) + 1,
                ):
                    if self.world.get_block(x, y, z) in (
                        WATER,
                        LAVA,
                        FIRE,
                        NETHER_PORTAL,
                    ):
                        return False
        return True

    def _try_enderman_teleport(
        self,
        state: MobState,
        *,
        urgent: bool = False,
    ) -> bool:
        """Move an Enderman to a deterministic dry, supported nearby cell."""

        if (
            state.blueprint.key != "enderman"
            or not state.entity.enabled
            or state.health <= 0
            or state.death_started
            or self._mob_is_boat_passenger(state)
            or state.enderman_teleport_cooldown > 0.0
        ):
            return False

        origin_x = float(state.entity.x)
        origin_y = float(state.entity.y)
        origin_z = float(state.entity.z)
        clearance = self._mob_required_clearance(state)
        attempts = ENDERMAN_TELEPORT_ATTEMPTS + (8 if urgent else 0)
        surface_query = getattr(self.world, "find_surface_feet_y", None)
        for attempt in range(attempts):
            # Angry Endermen alternate between broad escape attempts and cells
            # near the player. Wet or burning Endermen prioritise escaping
            # their current hazard instead of teleporting toward the player.
            near_player = bool(
                not urgent
                and state.anger_remaining > 0.0
                and attempt % 2 == 0
            )
            anchor_x = float(self.player.x) if near_player else origin_x
            anchor_z = float(self.player.z) if near_player else origin_z
            minimum_radius = 2.5 if near_player else ENDERMAN_TELEPORT_MIN_RADIUS
            maximum_radius = 7.0 if near_player else ENDERMAN_TELEPORT_MAX_RADIUS
            angle = state.rng.uniform(0.0, math.tau)
            radius = state.rng.uniform(minimum_radius, maximum_radius)
            candidate_x = math.floor(anchor_x + math.sin(angle) * radius) + 0.5
            candidate_z = math.floor(anchor_z + math.cos(angle) * radius) + 0.5
            readiness = getattr(self.world, "is_ready_for_player", None)
            if callable(readiness) and not readiness(candidate_x, candidate_z):
                continue
            reference_y = origin_y + state.rng.uniform(-4.0, 4.0)
            candidate_y = _find_nearby_walkable_feet_y(
                self.world,
                candidate_x,
                candidate_z,
                reference_y,
                clearance=clearance,
            )
            if candidate_y is None and callable(surface_query):
                start_y = max(2, min(CHUNK_HEIGHT - 2, round(origin_y) + 8))
                candidate_y = surface_query(candidate_x, candidate_z, start_y)
            if candidate_y is None:
                continue
            destination = (candidate_x, float(candidate_y), candidate_z)
            floor_y = math.floor(float(candidate_y) - 1.0e-4)
            if not is_solid_block(
                self.world.get_block(
                    math.floor(candidate_x),
                    floor_y,
                    math.floor(candidate_z),
                )
            ):
                continue
            if not self._mob_position_clear(state, destination):
                continue
            if not self._mob_position_avoids_enderman_hazards(state, destination):
                continue
            if _spawn_positions_overlap(
                destination,
                (float(self.player.x), float(self.player.y), float(self.player.z)),
            ):
                continue
            if any(
                other is not state
                and other.entity.enabled
                and _spawn_positions_overlap(
                    destination,
                    (
                        float(other.entity.x),
                        float(other.entity.y),
                        float(other.entity.z),
                    ),
                )
                for other in getattr(self, "mobs", ())
            ):
                continue

            state.entity.position = destination
            state.target_feet_y = float(candidate_y)
            state.stored_position = destination
            state.desired_yaw = state.rng.uniform(0.0, 360.0)
            state.moving = False
            state.enderman_teleport_cooldown = ENDERMAN_TELEPORT_COOLDOWN
            self._play_mob_sound(state, "teleport")
            return True

        state.enderman_teleport_cooldown = ENDERMAN_TELEPORT_FAILURE_COOLDOWN
        return False

    def apply_impulse(
        self,
        state: MobState,
        impulse: Iterable[float],
        *,
        displacement_seconds: float = MOB_EXPLOSION_IMPULSE_SECONDS,
    ) -> bool:
        """Move a mob by a short collision-safe impulse displacement."""

        if (not isinstance(state, MobState) or not state.entity.enabled
                or self._mob_is_boat_passenger(state)):
            return False
        try:
            vector = tuple(float(component) for component in impulse)
            duration = float(displacement_seconds)
        except (TypeError, ValueError):
            return False
        if (
            len(vector) != 3
            or not all(math.isfinite(component) for component in vector)
            or not math.isfinite(duration)
        ):
            return False
        duration = max(0.0, min(0.25, duration))
        displacement = tuple(component * duration for component in vector)
        largest = max(abs(component) for component in displacement)
        if largest <= 1.0e-12:
            return False
        substeps = max(1, math.ceil(largest / MOB_EXPLOSION_IMPULSE_SUBSTEP))
        step = tuple(component / substeps for component in displacement)
        moved = False
        for _ in range(substeps):
            for axis in (0, 2, 1):
                current = [
                    float(state.entity.x),
                    float(state.entity.y),
                    float(state.entity.z),
                ]
                axis_step = tuple(step[index] if index == axis else 0.0 for index in range(3))
                slowed_step = self._mob_cobweb_displacement(
                    state, axis_step, duration / substeps,
                )
                current[axis] += slowed_step[axis]
                candidate = (current[0], current[1], current[2])
                if not self._mob_position_clear(state, candidate):
                    continue
                state.entity.position = candidate
                moved = True
        if moved:
            state.moving = False
        return moved

    def _mob_has_direct_sunlight(self, state: MobState) -> bool:
        species_key = str(state.blueprint.key).strip().lower().rsplit(":", 1)[-1]
        if (
            species_key in MOB_DAYLIGHT_FIRE_IMMUNE_KEYS
            or not state.blueprint.burns_in_daylight
            or not self.daylight_active
        ):
            return False
        if self._mob_is_in_water(state):
            return False
        return _has_direct_sky(
            self.world,
            float(state.entity.x),
            float(state.entity.y) + state.blueprint.eye_height,
            float(state.entity.z),
        )

    def _update_sunlight_burning(self, state: MobState, dt: float) -> bool:
        """Update sunlight ignition, world-fire/lava contact and persistent fire.

        The historical name remains for tests and integrations, but this is now
        the single environmental-fire path.  Water wins over every ignition
        source and extinguishes immediately.
        """

        fire_context = (
            str(self.world.dimension),
            getattr(self.world, "dimension_revision", 0),
            int(getattr(self, "_combat_epoch", 0)),
            state.generation,
        )

        def context_changed() -> bool:
            return fire_context != (
                str(self.world.dimension),
                getattr(self.world, "dimension_revision", 0),
                int(getattr(self, "_combat_epoch", 0)),
                state.generation,
            )

        elapsed = max(0.0, float(dt))
        species_key = str(state.blueprint.key).strip().lower().rsplit(":", 1)[-1]
        if species_key in MOB_FIRE_IMMUNE_KEYS:
            state.burning_in_sun = False
            state.fire_remaining = 0.0
            state.sun_damage_cooldown = 0.0
            state.lava_damage_cooldown = 0.0
            self._set_burning_visual(state, False)
            return context_changed()
        if self._mob_is_in_water(state):
            state.burning_in_sun = False
            state.fire_remaining = 0.0
            state.sun_damage_cooldown = 0.0
            state.lava_damage_cooldown = 0.0
            self._set_burning_visual(state, False)
            return context_changed()

        exposed = self._mob_has_direct_sunlight(state)
        in_lava = self._mob_is_in_lava(state)
        in_fire = self._mob_is_in_fire(state)
        state.burning_in_sun = exposed
        if exposed:
            state.fire_remaining = max(
                state.fire_remaining,
                MOB_DAYLIGHT_FIRE_SECONDS,
            )
        if in_lava or in_fire:
            state.fire_remaining = max(state.fire_remaining, MOB_LAVA_FIRE_SECONDS)
        state.fire_remaining = max(0.0, state.fire_remaining - elapsed)
        burning = exposed or in_lava or in_fire or state.fire_remaining > 0.0
        self._set_burning_visual(state, burning)
        # Optional visual, sound and drop adapters can synchronously reload a
        # dimension or recycle this pool slot. The caller must then skip the
        # old mob frame, even if the replacement is already alive again.
        if context_changed():
            return True

        damaged = False
        if in_lava:
            state.lava_damage_cooldown -= elapsed
            if state.lava_damage_cooldown <= 0.0:
                state.lava_damage_cooldown = MOB_LAVA_DAMAGE_INTERVAL
                damaged = self._damage_state(
                    state,
                    MOB_LAVA_DAMAGE,
                    cause="lava",
                    source=LAVA,
                )
        else:
            state.lava_damage_cooldown = 0.0
            if burning:
                state.sun_damage_cooldown -= elapsed
                if state.sun_damage_cooldown <= 0.0:
                    state.sun_damage_cooldown = MOB_SUN_DAMAGE_INTERVAL
                    damaged = self._damage_state(
                        state,
                        1,
                        cause="sunlight" if exposed and not in_fire else "fire",
                        source=FIRE if in_fire else "daylight" if exposed else "persistent_fire",
                    )
            else:
                state.sun_damage_cooldown = 0.0
        if context_changed() or (damaged and state.death_started):
            return True
        if burning and species_key == "enderman":
            # Panic lasts for the entire burn, including after the first escape
            # from a flame or lava. The shared cooldown bounds both successful
            # teleports and failed searches; damage keeps its own cadence.
            self._try_enderman_teleport(state, urgent=True)
        return context_changed()

    def _mob_is_in_portal(self, state: MobState) -> bool:
        x = math.floor(float(state.entity.x))
        z = math.floor(float(state.entity.z))
        feet_y = math.floor(float(state.entity.y))
        top_y = math.floor(
            float(state.entity.y) + max(1.0, state.blueprint.eye_height)
        )
        return any(
            self.world.get_block(x, y, z) == NETHER_PORTAL
            for y in range(feet_y, top_y + 1)
        )

    def queue_portal_transfer(
        self,
        state: MobState,
        target_dimension: str | None = None,
    ) -> bool:
        """Queue one live mob for arrival when its destination is active.

        The world only streams one dimension at a time, so a traveller is kept
        in its existing pool slot (including health and golem anger) while the
        destination is inactive.  This public hook also lets a future world
        portal callback transfer a mob without duplicating this state logic.
        """

        if (
            not state.entity.enabled
            or state.health <= 0
            or state.death_started
            or state.pending_dimension is not None
            or self._mob_is_boat_passenger(state)
        ):
            return False
        target = (
            str(target_dimension).strip().lower()
            if target_dimension is not None
            else ("nether" if self.world.dimension == "overworld" else "overworld")
        )
        if target not in {"overworld", "nether"} or target == self.world.dimension:
            return False
        state.pending_dimension = target
        state.silverfish_waypoint = None
        state.silverfish_goal = None
        state.preserve_on_respawn = True
        state.stored_position = (
            float(state.entity.x),
            float(state.entity.y),
            float(state.entity.z),
        )
        destination = getattr(self.world, "portal_destination_position", None)
        state.portal_exit_position = (
            tuple(map(float, destination(target)))
            if callable(destination)
            else (
                float(self.player.x),
                float(self.player.y),
                float(self.player.z),
            )
        )
        state.entity.enabled = False
        state.moving = False
        state.fuse_remaining = -1.0
        state.attack_ticks_remaining = 0.0
        state.portal_contact_elapsed = 0.0
        state.portal_cooldown = PORTAL_COOLDOWN_SECONDS
        state.respawn_delay = 0.0
        state.burning_in_sun = False
        self._set_burning_visual(state, False)
        self._set_hurt_visual(state, 0.0)
        return True

    def queue_current_portal_contacts(
        self,
        target_dimension: str | None = None,
    ) -> int:
        """Atomically queue every live mob currently intersecting a portal."""

        queued = 0
        for state in self.mobs:
            if (
                state.entity.enabled
                and state.portal_cooldown <= 0.0
                and self._mob_is_in_portal(state)
                and self.queue_portal_transfer(state, target_dimension)
            ):
                queued += 1
        return queued

    def _update_portal_contact(self, state: MobState, dt: float) -> bool:
        if state.portal_cooldown > 0.0 or not self._mob_is_in_portal(state):
            state.portal_contact_elapsed = 0.0
            return False
        state.portal_contact_elapsed += dt
        # Ordinary mobs enter immediately; the sustained contact
        # timer applies to the player.  It also means a mob is safely dormant
        # before the player's later world switch even without the atomic hook.
        return self.queue_portal_transfer(state)

    def _silverfish_transition_clear(self, state: MobState, start: Vec3, end: Vec3) -> bool:
        """Check the short body's rise, horizontal crossing and descent."""
        # A local waypoint never spans more than one neighbouring floor cell.
        # Reject a stale route after external repositioning before sampling it.
        if (math.hypot(end[0] - start[0], end[2] - start[2]) > 2.0
                or abs(end[1] - start[1]) > MOB_MAX_DROP + 1.0e-5):
            return False
        height = max(float(start[1]), float(end[1]))
        points = (tuple(start), (start[0], height, start[2]),
                  (end[0], height, end[2]), tuple(end))
        for first, last in zip(points, points[1:]):
            steps = max(1, math.ceil(math.dist(first, last) / 0.18))
            for index in range(1, steps + 1):
                position = tuple(first[axis] + (last[axis] - first[axis]) * index / steps
                                 for axis in range(3))
                if not self._mob_position_clear(state, position):
                    return False
        return True

    def _silverfish_route_waypoint(self, state: MobState) -> Vec3 | None:
        """Find a bounded local route around the cage and portal-room steps.

        Four-neighbour floor cells avoid cutting solid corners. Only this
        spawner mob uses the search; at most 96 nearby nodes are expanded.
        """
        sx, sy, sz = map(float, state.entity.position)
        floor_y = _find_nearby_walkable_feet_y(self.world, sx, sz, sy, clearance=1)
        if floor_y is None:
            return None
        start = (math.floor(sx), int(floor_y), math.floor(sz))
        goal = (math.floor(self.player.x), math.floor(self.player.y), math.floor(self.player.z))

        def heuristic(node):
            return abs(node[0] - goal[0]) + abs(node[2] - goal[2]) + abs(node[1] - goal[1])

        frontier = [(heuristic(start), 0.0, start)]
        costs = {start: 0.0}
        previous = {}
        best = start
        expanded = 0
        while frontier and expanded < 96:
            _, cost, node = heapq.heappop(frontier)
            if cost != costs[node]:
                continue
            expanded += 1
            if heuristic(node) < heuristic(best):
                best = node
            if node == goal:
                best = node
                break
            origin = (sx, sy, sz) if node == start else (node[0] + .5, float(node[1]), node[2] + .5)
            for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                x, z = node[0] + dx, node[2] + dz
                if abs(x - start[0]) > 8 or abs(z - start[2]) > 8:
                    continue
                y = _find_nearby_walkable_feet_y(self.world, x + .5, z + .5, node[1], clearance=1)
                if y is None or y - node[1] > MOB_MAX_STEP or node[1] - y > MOB_MAX_DROP:
                    continue
                neighbour = (x, int(y), z)
                next_cost = cost + 1.0 + abs(y - node[1]) * .5
                if next_cost >= costs.get(neighbour, math.inf):
                    continue
                if not self._silverfish_transition_clear(state, origin, (x + .5, y, z + .5)):
                    continue
                costs[neighbour] = next_cost
                previous[neighbour] = node
                heapq.heappush(frontier, (next_cost + heuristic(neighbour), next_cost, neighbour))
        if best == start:
            if start != goal:
                return None
            destination = (float(self.player.x), floor_y, float(self.player.z))
            return destination if self._silverfish_transition_clear(state, (sx, sy, sz), destination) else None
        while previous[best] != start:
            best = previous[best]
        return (best[0] + .5, float(best[1]), best[2] + .5)

    def _tick_silverfish_ai(self, state: MobState, distance_sq: float) -> None:
        entity = state.entity
        dx, dz = float(self.player.x - entity.x), float(self.player.z - entity.z)
        state.desired_yaw = math.degrees(math.atan2(dx, dz)) % 360.0
        reachable = (float(entity.y) + SILVERFISH_HEIGHT > float(self.player.y)
                     and float(entity.y) < float(self.player.y) + float(getattr(self.player, "height", 1.8)))
        if (distance_sq <= (SILVERFISH_HIT_DISTANCE * .8) ** 2 and reachable
                and self._mob_has_clear_path_to_player(state)):
            state.moving = False
            state.silverfish_waypoint = None
            state.silverfish_goal = None
            return
        goal = (math.floor(self.player.x), math.floor(self.player.y), math.floor(self.player.z))
        waypoint = state.silverfish_waypoint
        if (waypoint is None or state.silverfish_goal != goal
                or math.hypot(waypoint[0] - float(entity.x), waypoint[2] - float(entity.z)) < .15
                or not self._silverfish_transition_clear(state, tuple(entity.position), waypoint)):
            waypoint = state.silverfish_waypoint = self._silverfish_route_waypoint(state)
            state.silverfish_goal = goal
        state.moving = waypoint is not None
        if waypoint is not None:
            state.target_feet_y = waypoint[1]
            state.desired_yaw = math.degrees(math.atan2(waypoint[0] - float(entity.x),
                                                      waypoint[2] - float(entity.z))) % 360.0

    def _tick_ai(self, state: MobState, *, sample_gaze: bool = True) -> None:
        entity = state.entity
        dx_player = float(self.player.x - entity.x)
        dz_player = float(self.player.z - entity.z)
        distance_sq = dx_player * dx_player + dz_player * dz_player

        if state.blueprint.key == "silverfish" and distance_sq <= MOB_HOSTILE_AGGRO_DISTANCE ** 2:
            self._tick_silverfish_ai(state, distance_sq)
            return
        if state.blueprint.key == "silverfish":
            state.silverfish_waypoint = None
            state.silverfish_goal = None

        target = self._select_mob_target(state)
        if target is not None:
            dx = float(target.entity.x - entity.x)
            dz = float(target.entity.z - entity.z)
            state.desired_yaw = math.degrees(math.atan2(dx, dz)) % 360.0
            stop_distance = (8.0 if self._piglin_is_hunter(state)
                             or state.blueprint.key in ("skeleton", "blaze")
                             else self._mob_melee_rule(state)[0] * 0.8
                             if target.blueprint.key == "villager" else 1.8)
            state.moving = dx * dx + dz * dz > stop_distance ** 2
            if state.blueprint.key == "magma_cube":
                if state.hop_cooldown <= 0.0:
                    state.hop_remaining = MAGMA_CUBE_HOP_SECONDS
                    state.hop_cooldown = state.rng.uniform(
                        MAGMA_CUBE_HOP_MIN_COOLDOWN, MAGMA_CUBE_HOP_MAX_COOLDOWN)
                    self._play_mob_sound(state, "attack")
                state.moving = state.moving and state.hop_remaining > 0.0
        elif state.blueprint.key == "enderman":
            if state.anger_remaining > 0.0:
                state.enderman_stare_elapsed = 0.0
                state.desired_yaw = math.degrees(
                    math.atan2(dx_player, dz_player)
                ) % 360.0
                state.moving = (
                    ENDERMAN_HIT_DISTANCE ** 2 < distance_sq
                    <= ENDERMAN_STARE_DISTANCE ** 2
                )
                if (
                    distance_sq > MOB_HOSTILE_AGGRO_DISTANCE ** 2
                    and state.enderman_teleport_cooldown <= 0.0
                ):
                    self._try_enderman_teleport(state)
            else:
                staring = self._player_is_staring_at_enderman(state)
                if sample_gaze:
                    self._update_enderman_gaze(state, MOB_AI_INTERVAL)
                if state.anger_remaining > 0.0:
                    state.desired_yaw = math.degrees(
                        math.atan2(dx_player, dz_player)
                    ) % 360.0
                    state.moving = distance_sq > ENDERMAN_HIT_DISTANCE ** 2
                elif staring:
                    state.moving = False
                    state.desired_yaw = math.degrees(
                        math.atan2(dx_player, dz_player)
                    ) % 360.0
                else:
                    # Neutral Endermen use the ordinary passive wandering cadence.
                    if state.rng.random() < 0.18:
                        state.moving = False
                        state.desired_yaw = (
                            state.desired_yaw + state.rng.uniform(-120.0, 120.0)
                        ) % 360.0
                    else:
                        if state.rng.random() < 0.28:
                            state.desired_yaw = (
                                state.desired_yaw + state.rng.uniform(-80.0, 80.0)
                            ) % 360.0
                        state.moving = True
        elif state.blueprint.key == "zombified_piglin" and state.anger_remaining > 0.0:
            # Group members can be farther from the player than the ordinary
            # hostile detection radius. Keep their explicit retaliation goal
            # throughout the anger timer instead of returning to wandering.
            state.desired_yaw = math.degrees(math.atan2(dx_player, dz_player)) % 360.0
            reach = NETHER_MELEE_RULES["zombified_piglin"][0]
            state.moving = distance_sq > reach * reach
        elif state.blueprint.key == "wolf" and state.anger_remaining > 0.0:
            state.desired_yaw = math.degrees(math.atan2(dx_player, dz_player)) % 360.0
            state.moving = WOLF_HIT_DISTANCE ** 2 < distance_sq <= 32.0 ** 2
        elif state.blueprint.key == "iron_golem" and state.anger_remaining > 0.0:
            state.desired_yaw = math.degrees(math.atan2(dx_player, dz_player)) % 360.0
            state.moving = (
                IRON_GOLEM_HIT_DISTANCE ** 2 < distance_sq
                <= IRON_GOLEM_AGGRO_DISTANCE ** 2
            )
        elif (self._piglin_is_hunter(state) and self._mob_is_aggressive(state)
              and 3.0 ** 2 <= distance_sq <= 16.0 ** 2):
            state.desired_yaw = math.degrees(math.atan2(dx_player, dz_player)) % 360.0
            state.moving = False
        elif (
            state.blueprint.key == "skeleton"
            and SKELETON_SHOOT_MIN_DISTANCE ** 2 <= distance_sq <= SKELETON_SHOOT_MAX_DISTANCE ** 2
            and abs(float(self.player.y - entity.y)) < 5.0
        ):
            state.desired_yaw = math.degrees(math.atan2(dx_player, dz_player)) % 360.0
            state.moving = False
        elif (
            state.blueprint.key == "blaze"
            and BLAZE_SHOOT_MIN_DISTANCE ** 2
            <= distance_sq
            <= BLAZE_SHOOT_MAX_DISTANCE ** 2
            and abs(float(self.player.y - entity.y)) < 7.0
        ):
            state.desired_yaw = math.degrees(math.atan2(dx_player, dz_player)) % 360.0
            state.moving = False
        elif state.blueprint.key == "magma_cube":
            if distance_sq <= MOB_HOSTILE_AGGRO_DISTANCE ** 2:
                state.desired_yaw = math.degrees(
                    math.atan2(dx_player, dz_player)
                ) % 360.0
            elif state.rng.random() < 0.24:
                state.desired_yaw = (
                    state.desired_yaw + state.rng.uniform(-100.0, 100.0)
                ) % 360.0
            if state.hop_cooldown <= 0.0:
                state.hop_remaining = MAGMA_CUBE_HOP_SECONDS
                state.hop_cooldown = state.rng.uniform(
                    MAGMA_CUBE_HOP_MIN_COOLDOWN,
                    MAGMA_CUBE_HOP_MAX_COOLDOWN,
                )
                self._play_mob_sound(state, "attack")
            state.moving = state.hop_remaining > 0.0
        elif (
            state.blueprint.key in NEUTRAL_NETHER_MOB_KEYS
            and self._mob_is_aggressive(state)
            and distance_sq <= MOB_HOSTILE_AGGRO_DISTANCE ** 2
        ):
            state.desired_yaw = math.degrees(math.atan2(dx_player, dz_player)) % 360.0
            state.moving = True
        elif self._mob_is_aggressive(state) and distance_sq <= MOB_HOSTILE_AGGRO_DISTANCE * MOB_HOSTILE_AGGRO_DISTANCE:
            state.desired_yaw = math.degrees(math.atan2(dx_player, dz_player)) % 360.0
            state.moving = state.fuse_remaining < 0.0
        elif state.home is not None:
            home_x, home_z = state.home
            dx_home = home_x - float(entity.x)
            dz_home = home_z - float(entity.z)
            if dx_home * dx_home + dz_home * dz_home > 17.0 * 17.0:
                state.desired_yaw = math.degrees(math.atan2(dx_home, dz_home)) % 360.0
                state.moving = True
            elif state.rng.random() < 0.20:
                state.moving = False
                state.desired_yaw = (state.desired_yaw + state.rng.uniform(-130.0, 130.0)) % 360.0
            elif state.rng.random() < 0.35:
                state.desired_yaw = (state.desired_yaw + state.rng.uniform(-80.0, 80.0)) % 360.0
                state.moving = True
        else:
            if state.rng.random() < 0.18:
                state.moving = False
                state.desired_yaw = (state.desired_yaw + state.rng.uniform(-120.0, 120.0)) % 360.0
            else:
                if state.rng.random() < 0.28:
                    state.desired_yaw = (state.desired_yaw + state.rng.uniform(-80.0, 80.0)) % 360.0
                state.moving = True

        if not state.moving:
            return
        yaw_radians = math.radians(state.desired_yaw)
        look_x = float(entity.x) + math.sin(yaw_radians) * 0.90
        look_z = float(entity.z) + math.cos(yaw_radians) * 0.90
        needed_clearance = self._mob_required_clearance(state)
        surface_resolver = (
            _find_strider_walkable_feet_y
            if state.blueprint.key == "strider"
            else _find_nearby_walkable_feet_y
        )
        feet_y = surface_resolver(
            self.world,
            look_x,
            look_z,
            state.target_feet_y,
            clearance=needed_clearance,
        )
        if feet_y is None:
            # Compatibility fallback for world adapters that provide a
            # specialised walkable-surface query but not raw solid blocks.
            # Limiting the scan to one block above the current feet still
            # prevents a cave mob from selecting the top of its ceiling.
            feet_y = self.world.find_surface_feet_y(
                look_x,
                look_z,
                round(state.target_feet_y) + MOB_MAX_STEP,
            )
        if feet_y is None:
            if state.blueprint.key == "spider" and self._spider_wall_ahead(state, 0.90):
                # Keep approaching an obstructing wall so the frame movement
                # can climb it. An empty gap still stops ordinary wandering.
                return
            if (
                state.blueprint.key == "enderman"
                and state.anger_remaining > 0.0
                and self._try_enderman_teleport(state)
            ):
                return
            state.moving = False
            state.desired_yaw = state.rng.uniform(0.0, 360.0)
            return
        height_delta = feet_y - float(entity.y)
        voxel_x = math.floor(look_x)
        voxel_z = math.floor(look_z)
        feet_voxel = math.floor(feet_y + 1e-6)
        clear = all(
            self.world.get_block(voxel_x, feet_voxel + offset, voxel_z)
            in (AIR, NETHER_PORTAL, RAIL, COBWEB)
            for offset in range(needed_clearance)
        )
        enderman_aabb_clear = True
        if state.blueprint.key in ("enderman", "magma_cube", "spider", "wolf", "silverfish"):
            probe_position = (
                look_x,
                max(float(entity.y), float(feet_y)),
                look_z,
            )
            enderman_aabb_clear = (
                self._mob_position_clear(
                    state,
                    probe_position,
                    yaw=state.desired_yaw,
                )
                and (state.blueprint.key != "enderman" or self._mob_position_avoids_enderman_hazards(
                    state,
                    probe_position,
                    yaw=state.desired_yaw,
                ))
            )
        if (
            not clear
            or not enderman_aabb_clear
            or height_delta > MOB_MAX_STEP
            or height_delta < -MOB_MAX_DROP
        ):
            if state.blueprint.key == "spider" and self._spider_wall_ahead(state, 0.90):
                return
            if (
                state.blueprint.key == "enderman"
                and state.anger_remaining > 0.0
                and self._try_enderman_teleport(state)
            ):
                return
            state.moving = False
            state.desired_yaw = (state.desired_yaw + state.rng.choice((-120.0, -75.0, 75.0, 120.0, 180.0))) % 360.0
            return
        state.target_feet_y = feet_y

    def _respawn(self, state: MobState) -> None:
        self._wake_villager(state)
        blueprint = state.blueprint
        if (blueprint.key == "magma_cube" and not state.preserve_on_respawn
            and state.pending_dimension is None and self._has_pending_magma_splits()):
            state.respawn_delay = 0.5
            return
        if (state.dynamic_spawn and blueprint.key in ("wither", "shulker") and state.preserve_on_respawn
            and state.resident_dimension == str(self.world.dimension) and state.stored_position is not None):
            position = state.stored_position
            readiness = getattr(self.world, "is_ready_for_player", None)
            if ((not callable(readiness) or readiness(position[0], position[2]))
                and self._mob_position_clear(state, position)):
                state.generation += 1
                state.entity.position = position
                state.entity.enabled = True
                state.preserve_on_respawn = False
                self._update_mob_lighting(state)
            return
        # x, z, village home, request cave floor, portal arrival, parked feet y
        candidates: list[
            tuple[
                float,
                float,
                tuple[float, float] | None,
                bool,
                bool,
                float | None,
            ]
        ] = []
        portal_arrival = state.pending_dimension == self.world.dimension
        resident_reactivation = bool(
            state.pending_dimension is None
            and state.preserve_on_respawn
            and state.resident_dimension == self.world.dimension
        )

        if state.pending_dimension is not None and not portal_arrival:
            # Keep the traveller dormant until its destination is streamed.
            state.respawn_delay = 0.5
            return
        if (
            not portal_arrival
            and state.resident_dimension != self.world.dimension
            and not self._natural_slot_can_migrate_here(state)
        ):
            state.respawn_delay = 0.5
            return

        if portal_arrival:
            anchor = state.portal_exit_position or (
                float(self.player.x),
                float(self.player.y),
                float(self.player.z),
            )
            for _attempt in range(40):
                angle = state.rng.uniform(0.0, math.tau)
                radius = state.rng.uniform(
                    MOB_PORTAL_EXIT_MIN_DISTANCE,
                    MOB_PORTAL_EXIT_MAX_DISTANCE,
                )
                candidates.append(
                    (
                        float(anchor[0]) + math.sin(angle) * radius,
                        float(anchor[2]) + math.cos(angle) * radius,
                        state.home,
                        False,
                        True,
                        None,
                    )
                )
        elif resident_reactivation:
            parked = state.stored_position or (
                float(state.entity.x),
                float(state.entity.y),
                float(state.entity.z),
            )
            # Exact position first, then a very small local fallback if a
            # player edit made that voxel unsafe while this dimension slept.
            candidates.append(
                (
                    parked[0],
                    parked[2],
                    state.home,
                    state.spawned_in_cave,
                    False,
                    parked[1],
                )
            )
            for _attempt in range(20):
                angle = state.rng.uniform(0.0, math.tau)
                radius = state.rng.uniform(0.75, 2.5)
                candidates.append(
                    (
                        parked[0] + math.sin(angle) * radius,
                        parked[2] + math.cos(angle) * radius,
                        state.home,
                        state.spawned_in_cave,
                        False,
                        parked[1],
                    )
                )

        elif self.world.dimension == "nether" and (
            blueprint.key not in self._NETHER_NATURAL_KEYS
        ):
            state.respawn_delay = state.rng.uniform(1.0, 2.5)
            return

        elif blueprint.village_bound:
            village = self.world.generator.nearest_village_center(
                int(self.player.x), int(self.player.z),
                max_distance=max(64, int(MOB_REPOSITION_DISTANCE * 2.0)),
            )
            if village is None:
                state.respawn_delay = state.rng.uniform(1.0, 2.5)
                return
            home = (float(village[0]), float(village[1]))
            for _attempt in range(48):
                angle = state.rng.uniform(0.0, math.tau)
                radius = state.rng.uniform(4.0, 22.0 if blueprint.key != "iron_golem" else 12.0)
                candidates.append(
                    (
                        home[0] + math.sin(angle) * radius,
                        home[1] + math.cos(angle) * radius,
                        home,
                        False,
                        False,
                        None,
                    )
                )
        else:
            # Wild mobs appear outside the view, centred on the player's back.
            # A few all-direction fallbacks prevent a cliff or unloaded border
            # from permanently blocking a species slot.
            backward = math.radians(float(self.player.rotation_y)) + math.pi
            half_cone = math.radians(MOB_BEHIND_SPAWN_CONE_DEGREES) * 0.5
            player_structure_kind = (
                _nether_structure_kind_at(
                    getattr(self.world, "generator", None),
                    math.floor(float(self.player.x)),
                    math.floor(float(self.player.z)),
                )
                if self.world.dimension == "nether"
                else None
            )
            structure_local_hostile = bool(
                blueprint.hostile
                and player_structure_kind is not None
                and self._nether_spawn_habitat_accepts(
                    blueprint.key,
                    float(self.player.x),
                    float(self.player.z),
                )
            )
            for attempt in range(64):
                wants_cave = bool(
                    blueprint.cave_spawn
                    and self.world.dimension == "overworld"
                    and attempt < MOB_CAVE_CANDIDATE_COUNT
                )
                cave_all_directions = bool(
                    wants_cave
                    and attempt >= MOB_CAVE_BEHIND_CANDIDATE_COUNT
                )
                # A compact Bastion has no collision-safe Hoglin floor ten
                # blocks from its centre.  Reserve part of the existing rear
                # cone for exact-footprint structure mobs at 5-10 blocks;
                # candidates remain out of view and still pass the shared
                # player-spacing, full-AABB and world-collision checks below.
                structure_local_candidate = bool(
                    structure_local_hostile
                    and 36 <= attempt < 52
                    and not cave_all_directions
                )
                if attempt < 52 and not cave_all_directions:
                    angle = backward + state.rng.uniform(-half_cone, half_cone)
                    minimum_radius = (
                        MOB_MIN_SPAWN_DISTANCE
                        if structure_local_candidate
                        else max(
                            MOB_MIN_SPAWN_DISTANCE,
                            MOB_BEHIND_SPAWN_MIN_DISTANCE,
                        )
                    )
                    maximum_radius = (
                        min(
                            MOB_BEHIND_SPAWN_MIN_DISTANCE,
                            MOB_MAX_SPAWN_DISTANCE,
                        )
                        if structure_local_candidate
                        else MOB_MAX_SPAWN_DISTANCE
                    )
                    radius = state.rng.uniform(
                        minimum_radius,
                        maximum_radius,
                    )
                else:
                    angle = state.rng.uniform(0.0, math.tau)
                    radius = state.rng.uniform(MOB_MIN_SPAWN_DISTANCE, MOB_MAX_SPAWN_DISTANCE)
                if blueprint.hostile and not structure_local_candidate:
                    radius = max(radius, MOB_BEHIND_SPAWN_MIN_DISTANCE)
                candidates.append(
                    (
                        float(self.player.x) + math.sin(angle) * radius,
                        float(self.player.z) + math.cos(angle) * radius,
                        None,
                        wants_cave,
                        False,
                        None,
                    )
                )

        for x, z, home, wants_cave, is_portal_arrival, parked_y in candidates:
            if (
                self.world.dimension == "nether"
                and not is_portal_arrival
                and parked_y is None
                and not self._nether_spawn_habitat_accepts(
                    blueprint.key, x, z
                )
            ):
                continue
            if (
                not is_portal_arrival
                and parked_y is None
                and blueprint.preferred_biomes
                and self.world.dimension == "overworld"
            ):
                biome_name = self.world.generator.biome_name_at(math.floor(x), math.floor(z))
                if biome_name not in blueprint.preferred_biomes:
                    continue
            clearance = self._mob_required_clearance(state)
            if parked_y is not None:
                parked_resolver = (
                    _find_strider_walkable_feet_y
                    if blueprint.key == "strider"
                    else _find_nearby_walkable_feet_y
                )
                feet_y = parked_resolver(
                    self.world,
                    x,
                    z,
                    parked_y,
                    clearance=clearance,
                )
            elif wants_cave:
                feet_y = None
                # Cave tunnels are sparse at single-column scale.  Probe a
                # small nearest-first square around each behind-the-player
                # candidate so a skeleton slot reliably finds the same cave
                # opening a player would see, without scanning whole chunks.
                for offset_x, offset_z in MOB_CAVE_SEARCH_OFFSETS:
                    cave_x = x + offset_x
                    cave_z = z + offset_z
                    surface_feet_y = self.world.find_surface_feet_y(
                        cave_x,
                        cave_z,
                    )
                    if surface_feet_y is None:
                        continue
                    cave_feet_y = _find_cave_feet_y(
                        self.world,
                        cave_x,
                        cave_z,
                        surface_feet_y,
                        clearance=clearance,
                    )
                    if cave_feet_y is None:
                        continue
                    x, z, feet_y = cave_x, cave_z, cave_feet_y
                    break
            elif self.world.dimension == "nether" or is_portal_arrival:
                reference_y = (
                    state.portal_exit_position[1]
                    if is_portal_arrival and state.portal_exit_position is not None
                    else float(self.player.y)
                )
                if blueprint.key == "strider" and not is_portal_arrival:
                    feet_y = _find_lava_surface_feet_y(
                        self.world,
                        x,
                        z,
                        start_y=CHUNK_HEIGHT - 2,
                        clearance=clearance,
                    )
                else:
                    feet_y = self.world.find_surface_feet_y(
                        x,
                        z,
                        int(reference_y) + 6,
                    )
            else:
                feet_y = self.world.find_surface_feet_y(x, z)
            if feet_y is None:
                continue
            if (
                parked_y is None
                and not is_portal_arrival
                and blueprint.hostile
                and blueprint.cave_spawn
                and self.world.dimension == "overworld"
                and self.daylight_active
                and _has_direct_sky(
                    self.world,
                    x,
                    feet_y + blueprint.eye_height,
                    z,
                )
            ):
                # Cave-capable hostile slots may use the surface at night, but
                # never materialise in direct daytime sky merely because all
                # cave candidates failed.
                continue
            vx, vz = math.floor(x), math.floor(z)
            fy = math.floor(feet_y + 1e-6)
            if any(
                self.world.get_block(vx, fy + offset, vz) != AIR
                for offset in range(clearance)
            ):
                continue
            destination = (float(x), float(feet_y), float(z))
            spawn_yaw = state.rng.uniform(0.0, 360.0)
            if not self._mob_position_clear(
                state,
                destination,
                yaw=spawn_yaw,
            ):
                continue
            if (
                blueprint.key == "enderman"
                and not self._mob_position_avoids_enderman_hazards(
                    state,
                    destination,
                    yaw=spawn_yaw,
                )
            ):
                continue
            if any(
                other.entity.enabled
                and _spawn_positions_overlap(
                    (x, feet_y, z),
                    (
                        float(other.entity.x),
                        float(other.entity.y),
                        float(other.entity.z),
                    ),
                )
                for other in self.mobs
                if other is not state
            ):
                continue
            if _spawn_positions_overlap(
                (x, feet_y, z),
                (float(self.player.x), float(self.player.y), float(self.player.z)),
            ):
                continue
            state.generation += 1
            state.combat_target = None
            state.entity.position = destination
            state.entity.rotation_y = spawn_yaw
            state.entity.rotation_x = 0.0
            state.entity.rotation_z = 0.0
            state.entity.enabled = True
            state.stored_position = (float(x), float(feet_y), float(z))
            state.target_feet_y = feet_y
            state.desired_yaw = float(state.entity.rotation_y)
            state.moving = False
            state.walk_amount = 0.0
            state.home = home
            preserve_state = is_portal_arrival or state.preserve_on_respawn
            if not preserve_state:
                self._refund_despawned_piglin_barter(state)
                if state.enderman_carried_block != AIR:
                    self._enderman_block_controller().clear(state, restore=True)
                state.enderman_block_cooldown = 10.0
                state.health = blueprint.max_health
                if blueprint.key == "magma_cube":
                    state.magma_size = 4
                    state.health = 16
                # Freshly spawned golems and Endermen are neutral.  Only their
                # dedicated provocation paths start persistent anger.
                state.anger_remaining = 0.0
                state.enderman_teleport_cooldown = 0.0
            else:
                state.health = max(1, min(blueprint.max_health, state.health))
            if is_portal_arrival:
                state.resident_dimension = str(self.world.dimension)
                state.pending_dimension = None
                state.portal_exit_position = None
            elif not resident_reactivation:
                state.resident_dimension = str(self.world.dimension)
            if blueprint.key == "villager":
                # Respawning the same living resident restores their saved HP;
                # a dead resident's ordinary replacement starts a fresh life.
                if not preserve_state:
                    state.villager_identity_dimension = str(self.world.dimension)
                    state.villager_data = None
                state.villager_reputation_id = None
                profile = self.villager_profile(state)
                record = getattr(self, "_villager_reputations", {}).get(profile.villager_id)
                if not preserve_state and record is not None and record.health <= 0:
                    del self._villager_reputations[profile.villager_id]
            state.preserve_on_respawn = False
            state.action_cooldown = 0.0
            state.fuse_remaining = -1.0
            state.age_ticks = 0.0
            state.enderman_stare_elapsed = 0.0
            state.enderman_water_damage_cooldown = 0.0
            state.hop_cooldown = 0.0
            state.hop_remaining = 0.0
            state.attack_ticks_remaining = 0.0
            state.hurt_flash_remaining = 0.0
            state.death_delay_remaining = 0.0
            state.death_started = False
            state.drop_emitted = False
            state.pending_drop = None
            state.drop_attempts = 0
            state.sun_damage_cooldown = 0.0
            state.burning_in_sun = False
            state.fire_remaining = 0.0
            state.lava_damage_cooldown = 0.0
            state.idle_sound_remaining = state.rng.uniform(
                MOB_IDLE_SOUND_MIN_SECONDS,
                MOB_IDLE_SOUND_MAX_SECONDS,
            )
            state.spawned_in_cave = (
                False
                if is_portal_arrival
                else state.spawned_in_cave if parked_y is not None else wants_cave
            )
            state.portal_contact_elapsed = 0.0
            state.portal_cooldown = (
                PORTAL_COOLDOWN_SECONDS
                if is_portal_arrival
                else max(0.0, state.portal_cooldown)
            )
            state.entity.scale = 1.0 if self.minecraft_skin else blueprint.scale
            self._apply_magma_scale(state)
            state.respawn_delay = 0.0
            self._set_hurt_visual(state, 0.0)
            self._set_burning_visual(state, False)
            state.entity.set_shader_input("mob_walk_phase", float(state.walk_phase))
            state.entity.set_shader_input("mob_walk_amount", 0.0)
            if self.minecraft_skin:
                state.entity.set_shader_input("mob_age_ticks", 0.0)
                state.entity.set_shader_input("mob_attack_ticks", 0.0)
                state.entity.set_shader_input("mob_bow_pose", 0.0)
            self._update_mob_lighting(state)
            return
        # Strict biome eligibility is allowed to leave a species
        # dormant.  Backing off prevents that one slot from consuming the
        # per-frame spawn budget continuously and starving otherwise-eligible
        # mobs farther down the compact pool.
        state.respawn_delay = state.rng.uniform(0.35, 1.20)

    def _shoot_arrow(self, state: MobState, target: MobState | None = None) -> None:
        self._play_mob_sound(state, "attack")
        if not self.arrows:
            return
        arrow = next((item for item in self.arrows if not item.entity.enabled), None)
        if arrow is None:
            arrow = min(self.arrows, key=lambda item: item.lifetime)
        sx = float(state.entity.x)
        sy = float(state.entity.y) + 1.45
        sz = float(state.entity.z)
        tx = float(target.entity.x if target is not None else self.player.x)
        ty = (float(target.entity.y) + self._mob_collision_height(target) * 0.55
              if target is not None else float(self.player.y) + 1.05)
        tz = float(target.entity.z if target is not None else self.player.z)
        arrow.owner = state
        arrow.species = state.blueprint.key
        arrow.target = target
        arrow.target_generation = target.generation if target is not None else -1
        dx, dy, dz = tx - sx, ty - sy, tz - sz
        length = max(1e-6, math.sqrt(dx * dx + dy * dy + dz * dz))
        vx, vy, vz = (dx / length * SKELETON_ARROW_SPEED, dy / length * SKELETON_ARROW_SPEED, dz / length * SKELETON_ARROW_SPEED)
        arrow.entity.position = (sx, sy, sz)
        arrow.entity.rotation_y = math.degrees(math.atan2(vx, vz))
        arrow.entity.rotation_x = -math.degrees(math.atan2(vy, max(1e-6, math.hypot(vx, vz))))
        arrow.entity.enabled = True
        arrow.velocity = (vx, vy, vz)
        arrow.lifetime = 3.0

    def _update_arrows(self, dt: float) -> None:
        for arrow in self.arrows:
            if not arrow.entity.enabled:
                continue
            if arrow.target is not None and not self._target_is_live(arrow.target, arrow.target_generation):
                arrow.entity.enabled = False
                arrow.lifetime = 0.0
                continue
            arrow.lifetime -= dt
            if arrow.lifetime <= 0.0:
                arrow.entity.enabled = False
                continue
            vx, vy, vz = arrow.velocity
            substeps = max(1, math.ceil(SKELETON_ARROW_SPEED * dt / 0.28))
            step = dt / substeps
            hit = False
            for _ in range(substeps):
                arrow.entity.x += vx * step
                arrow.entity.y += vy * step
                arrow.entity.z += vz * step
                if self.world.is_solid(arrow.entity.x, arrow.entity.y, arrow.entity.z):
                    hit = True
                    break
                if arrow.target is not None:
                    target = arrow.target
                    half_x, half_z = self._mob_horizontal_half_extents(target)
                    if (abs(float(arrow.entity.x - target.entity.x)) <= half_x + 0.12
                        and float(target.entity.y) - 0.1 <= float(arrow.entity.y)
                        <= float(target.entity.y) + self._mob_collision_height(target) + 0.1
                        and abs(float(arrow.entity.z - target.entity.z)) <= half_z + 0.12):
                        self._damage_state(target, 5 if arrow.species == "piglin" else SKELETON_ARROW_DAMAGE,
                                           cause="piglin_arrow" if arrow.species == "piglin" else "skeleton_arrow",
                                           source=arrow.owner)
                        hit = True
                        break
                elif (
                    abs(float(arrow.entity.x - self.player.x)) <= self.player.width * 0.5 + 0.14
                    and self.player.y - 0.10 <= float(arrow.entity.y) <= self.player.y + self.player.height + 0.10
                    and abs(float(arrow.entity.z - self.player.z)) <= self.player.width * 0.5 + 0.14
                ):
                    if self.ui is not None:
                        self.ui.take_damage(SKELETON_ARROW_DAMAGE, source="Piglin arrow" if arrow.owner is not None and arrow.owner.blueprint.key == "piglin" else "Skeleton arrow")
                    hit = True
                    break
            if hit:
                arrow.entity.enabled = False
                arrow.lifetime = 0.0

    def _shoot_blaze_fireball(self, state: MobState, target: MobState | None = None) -> bool:
        pool = getattr(self, "blaze_fireballs", ())
        if not pool:
            return False
        self._play_mob_sound(state, "attack")
        fireball = next((item for item in pool if not item.entity.enabled), None)
        if fireball is None:
            fireball = min(pool, key=lambda item: item.lifetime)
        sx = float(state.entity.x)
        sy = float(state.entity.y) + state.blueprint.eye_height * 0.72
        sz = float(state.entity.z)
        tx = float(target.entity.x if target is not None else self.player.x)
        ty = (float(target.entity.y) + self._mob_collision_height(target) * 0.55
              if target is not None else float(self.player.y) + float(getattr(self.player, "height", 1.8)) * 0.55)
        tz = float(target.entity.z if target is not None else self.player.z)
        fireball.owner = state
        fireball.target = target
        fireball.target_generation = target.generation if target is not None else -1
        dx, dy, dz = tx - sx, ty - sy, tz - sz
        length = max(1.0e-6, math.sqrt(dx * dx + dy * dy + dz * dz))
        fireball.entity.position = (sx, sy, sz)
        fireball.entity.set_shader_input("mob_brightness", self.world_brightness)
        fireball.entity.enabled = True
        fireball.velocity = (
            dx / length * BLAZE_FIREBALL_SPEED,
            dy / length * BLAZE_FIREBALL_SPEED,
            dz / length * BLAZE_FIREBALL_SPEED,
        )
        fireball.lifetime = 4.0
        fireball.species = state.blueprint.key
        if fireball.rod_visual is not None:
            fireball.rod_visual.enabled = state.blueprint.key != "wither"
        if fireball.skull_visual is not None:
            fireball.skull_visual.enabled = state.blueprint.key == "wither"
        fireball.entity.rotation_y = math.degrees(math.atan2(dx, dz))
        fireball.entity.rotation_x = -math.degrees(math.atan2(dy, max(1e-6, math.hypot(dx, dz))))
        fireball.entity.color = color.white
        return True

    def _update_blaze_fireballs(self, dt: float) -> None:
        for fireball in getattr(self, "blaze_fireballs", ()):
            if not fireball.entity.enabled:
                continue
            if fireball.target is not None and not self._target_is_live(fireball.target, fireball.target_generation):
                fireball.entity.enabled = False
                fireball.lifetime = 0.0
                continue
            fireball.lifetime -= max(0.0, float(dt))
            if fireball.lifetime <= 0.0:
                fireball.entity.enabled = False
                continue
            if fireball.species != "wither":
                fireball.entity.rotation_z += max(0.0, float(dt)) * 360.0
                if fireball.rod_visual is not None:
                    from mob_equipment import update_blaze_rod_projectile
                    update_blaze_rod_projectile(fireball.rod_visual, dt)
            vx, vy, vz = fireball.velocity
            substeps = max(
                1,
                math.ceil(BLAZE_FIREBALL_SPEED * max(0.0, float(dt)) / 0.24),
            )
            step = max(0.0, float(dt)) / substeps
            hit = False
            for _ in range(substeps):
                fireball.entity.x += vx * step
                fireball.entity.y += vy * step
                fireball.entity.z += vz * step
                if self.world.is_solid(
                    fireball.entity.x,
                    fireball.entity.y,
                    fireball.entity.z,
                ):
                    hit = True
                    break
                if fireball.target is not None:
                    target = fireball.target
                    half_x, half_z = self._mob_horizontal_half_extents(target)
                    if (abs(float(fireball.entity.x - target.entity.x)) <= half_x + 0.18
                        and float(target.entity.y) - 0.1 <= float(fireball.entity.y)
                        <= float(target.entity.y) + self._mob_collision_height(target) + 0.1
                        and abs(float(fireball.entity.z - target.entity.z)) <= half_z + 0.18):
                        if (fireball.species != "wither" and target.blueprint.key not in MOB_FIRE_IMMUNE_KEYS
                            and not self._mob_is_in_water(target)):
                            target.fire_remaining = max(target.fire_remaining, BLAZE_FIRE_SECONDS)
                            self._set_burning_visual(target, True)
                        self._damage_state(target, 8 if fireball.species == "wither" else BLAZE_FIREBALL_DAMAGE,
                                           cause="wither_skull" if fireball.species == "wither" else "blaze_fireball",
                                           source=fireball.owner)
                        hit = True
                        break
                    continue
                player_width = float(getattr(self.player, "width", 0.6))
                player_height = float(getattr(self.player, "height", 1.8))
                if (
                    abs(float(fireball.entity.x - self.player.x))
                    <= player_width * 0.5 + 0.18
                    and float(self.player.y) - 0.10
                    <= float(fireball.entity.y)
                    <= float(self.player.y) + player_height + 0.10
                    and abs(float(fireball.entity.z - self.player.z))
                    <= player_width * 0.5 + 0.18
                ):
                    ignite = getattr(self.player, "set_on_fire", None)
                    if callable(ignite) and fireball.species != "wither":
                        ignite(BLAZE_FIRE_SECONDS)
                    if self.ui is not None:
                        self.ui.take_damage(
                            8 if fireball.species == "wither" else BLAZE_FIREBALL_DAMAGE,
                            source="Wither skull" if fireball.species == "wither" else "Blaze fireball",
                        )
                    hit = True
                    break
            if hit:
                fireball.entity.enabled = False
                fireball.lifetime = 0.0

    def _update_explosion_flash(self, dt: float) -> None:
        if not self.explosion_flash.enabled:
            return
        self._explosion_flash_remaining = max(0.0, self._explosion_flash_remaining - dt)
        if self._explosion_flash_remaining <= 0.0:
            self.explosion_flash.enabled = False
            return
        progress = 1.0 - self._explosion_flash_remaining / 0.38
        self.explosion_flash.scale = 0.35 + progress * CREEPER_EXPLOSION_RADIUS * 1.55
        alpha = max(0, round(210 * (1.0 - progress)))
        self.explosion_flash.color = color.rgba32(255, 184, 68, alpha)

    def explosion_targets(self, dimension: str) -> tuple[RadialDamageTarget, ...]:
        """Return active mob blast targets for :class:`ExplosionController`."""

        requested = str(dimension)
        if requested != str(self.world.dimension):
            return ()
        mob_targets = tuple(
            RadialDamageTarget(
                target=state,
                position=(
                    float(state.entity.x),
                    float(state.entity.y) + state.blueprint.eye_height * 0.5,
                    float(state.entity.z),
                ),
            )
            for state in self.mobs
            if (
                state.entity.enabled
                and state.health > 0
                and not state.death_started
                and state.pending_dimension is None
                and state.resident_dimension == requested
            )
        )
        boss = getattr(self, "end_boss", None)
        return mob_targets + (tuple(boss.explosion_targets(dimension)) if boss is not None else ())

    def radial_damage_targets(
        self,
        dimension: str,
    ) -> tuple[RadialDamageTarget, ...]:
        """Backward-friendly descriptive alias for ``explosion_targets``."""

        return self.explosion_targets(dimension)

    def apply_explosion_damage(self, event: ExplosionDamageEvent) -> bool:
        """Consume one typed radial-damage event from the shared controller."""

        state = event.target
        if bool(getattr(state, "boss_target", False)):
            boss = getattr(self, "end_boss", None)
            return bool(boss is not None and boss.apply_explosion_damage(event))
        if not isinstance(state, MobState):
            return False
        if event.owner is state:
            # A Creeper is removed before its own blast, but retain this guard
            # for custom providers and re-entrant adapters.
            return False
        if (
            str(event.dimension) != str(self.world.dimension)
            or state.resident_dimension != str(event.dimension)
        ):
            return False
        damaged = self._damage_state(
            state,
            event.amount,
            cause="explosion",
            source=event.owner if event.owner is not None else event.source,
        )
        if damaged:
            self.apply_impulse(state, event.knockback)
        if damaged and not state.death_started:
            horizontal = math.hypot(event.knockback[0], event.knockback[2])
            if horizontal > 1e-6:
                state.entity.rotation_z = max(
                    -12.0,
                    min(12.0, event.knockback[0] * 1.5),
                )
        return damaged

    def damage_from_explosion(self, event: ExplosionDamageEvent) -> bool:
        """Alias suitable for the controller's ``damage_mob`` callback."""

        return self.apply_explosion_damage(event)

    def damage_explosion_event(self, event: ExplosionDamageEvent) -> bool:
        """Stable explicit alias used by central runtime wiring."""

        return self.apply_explosion_damage(event)

    def damage_target(
        self,
        target: MobState | ExplosionDamageEvent,
        amount: int | None = None,
        *,
        cause: str = "environment",
        source: object | None = None,
    ) -> bool:
        """Public adapter into the common hurt/death/drop path."""

        if isinstance(target, ExplosionDamageEvent):
            return self.apply_explosion_damage(target)
        if bool(getattr(target, "boss_target", False)):
            boss = getattr(self, "end_boss", None)
            return bool(boss is not None and boss.damage(target, amount or 1, cause=cause, source=source))
        if not isinstance(target, MobState):
            return False
        if amount is None:
            raise TypeError("Mob target damage requires an amount")
        return self._damage_state(
            target,
            amount,
            cause=str(cause),
            source=source,
        )

    def _update_creeper_fuse(self, state: MobState, dt: float, distance_sq: float) -> bool:
        """Require sight of the player for the complete fuse, including expiry."""
        close_enough = distance_sq <= CREEPER_FUSE_DISTANCE ** 2
        if state.fuse_remaining < 0.0 and not close_enough:
            return False
        visible = (
            distance_sq <= CREEPER_CANCEL_DISTANCE ** 2
            and abs(float(state.entity.y - self.player.y)) < 3.0
            and self._mob_has_clear_path_to_player(state)
        )
        if not visible:
            state.fuse_remaining = -1.0
            state.entity.scale = 1.0 if self.minecraft_skin else state.blueprint.scale
            return False
        if state.fuse_remaining < 0.0:
            state.fuse_remaining = CREEPER_FUSE_SECONDS
            self._play_mob_sound(state, "attack")
        state.moving = False
        state.fuse_remaining -= max(0.0, float(dt))
        pulse = 1.0 + 0.045 * (1.0 + math.sin(state.fuse_remaining * 24.0))
        state.entity.scale = pulse if self.minecraft_skin else state.blueprint.scale * pulse
        if state.fuse_remaining <= 0.0:
            self._detonate_creeper(state)
            return True
        return False

    def _detonate_creeper(self, state: MobState) -> None:
        entity = state.entity
        center = (float(entity.x), float(entity.y) + 0.8, float(entity.z))
        controller = getattr(self, "_explosion_controller", None)
        explode = getattr(controller, "explode", None)
        if callable(explode):
            # Remove the source first so the target provider cannot route its
            # own blast back through the ordinary death/drop path.
            self._kill_mob(state, state.rng.uniform(3.0, 6.0))
            explode(
                center,
                dimension=str(self.world.dimension),
                source="Creeper explosion",
                owner=state,
                radius=CREEPER_EXPLOSION_RADIUS,
                damage_radius=CREEPER_EXPLOSION_RADIUS * 1.35,
                max_damage=CREEPER_MAX_DAMAGE,
            )
            return

        self.explosion_flash.position = center
        self.explosion_flash.scale = 0.35
        self.explosion_flash.color = color.rgba32(255, 205, 92, 220)
        self.explosion_flash.enabled = True
        self._explosion_flash_remaining = 0.38
        self.world.explode_blocks(center, CREEPER_EXPLOSION_RADIUS)
        dx = float(self.player.x) - center[0]
        dy = (float(self.player.y) + 0.9) - center[1]
        dz = float(self.player.z) - center[2]
        distance = math.sqrt(dx * dx + dy * dy + dz * dz)
        if distance < CREEPER_EXPLOSION_RADIUS * 1.35 and self.ui is not None:
            exposure = max(0.0, 1.0 - distance / (CREEPER_EXPLOSION_RADIUS * 1.35))
            damage = max(1, round(CREEPER_MAX_DAMAGE * exposure))
            self.ui.take_damage(damage, source="Creeper explosion")
        self._play_effect("tnt.explode", center)
        self._kill_mob(state, state.rng.uniform(3.0, 6.0))

    def _kill_mob(self, state: MobState, respawn_delay: float) -> None:
        """Return one pool slot to a clean, non-aggressive spawn state."""

        self._close_villager_trade(state)
        self._wake_villager(state)
        self._forget_mob_target(state)
        self._release_boat_passenger(state)
        state.generation += 1
        state.combat_target = None
        state.entity.enabled = False
        self._restore_native_spawn_identity(state)
        state.entity.scale = (
            1.0 if self.minecraft_skin else state.blueprint.scale
        )
        state.health = state.blueprint.max_health
        state.home = None
        state.villager_reputation_id = None
        state.villager_identity_dimension = None
        state.moving = False
        state.action_cooldown = 0.0
        state.fuse_remaining = -1.0
        state.respawn_delay = max(0.0, float(respawn_delay))
        state.age_ticks = 0.0
        state.anger_remaining = 0.0
        state.shulker_open = 0.0
        state.shulker_anchor = None
        self._sync_wolf_anger_visual(state)
        state.enderman_stare_elapsed = 0.0
        state.enderman_teleport_cooldown = 0.0
        state.enderman_water_damage_cooldown = 0.0
        state.hop_cooldown = 0.0
        state.hop_remaining = 0.0
        state.attack_ticks_remaining = 0.0
        state.hurt_flash_remaining = 0.0
        state.death_delay_remaining = 0.0
        state.death_started = False
        state.drop_emitted = False
        state.pending_drop = None
        state.drop_attempts = 0
        state.sun_damage_cooldown = 0.0
        state.burning_in_sun = False
        state.fire_remaining = 0.0
        state.lava_damage_cooldown = 0.0
        state.idle_sound_remaining = state.rng.uniform(
            MOB_IDLE_SOUND_MIN_SECONDS,
            MOB_IDLE_SOUND_MAX_SECONDS,
        )
        state.spawned_in_cave = False
        state.portal_contact_elapsed = 0.0
        state.portal_cooldown = 0.0
        state.pending_dimension = None
        state.preserve_on_respawn = False
        state.stored_position = None
        state.portal_exit_position = None
        self._set_hurt_visual(state, 0.0)
        self._set_burning_visual(state, False)
        if self.minecraft_skin:
            state.entity.set_shader_input("mob_attack_ticks", 0.0)
            state.entity.set_shader_input("mob_bow_pose", 0.0)

    def raycast(self, origin: Iterable[float], direction: Iterable[float], max_distance: float) -> MobHit | None:
        ox, oy, oz = (float(value) for value in origin)
        dx, dy, dz = (float(value) for value in direction)
        length = math.sqrt(dx * dx + dy * dy + dz * dz)
        if length <= 1e-9:
            return None
        dx, dy, dz = dx / length, dy / length, dz / length
        nearest: MobHit | None = None
        for state in self.mobs:
            if not state.entity.enabled or state.health <= 0:
                continue
            if self.minecraft_skin:
                # The baked creature bounds live in model-local space.
                # Rotate the ray into that space so selection remains tight as
                # each single-Entity mob turns, without adding Panda colliders.
                yaw = math.radians(float(state.entity.rotation_y))
                cosine = math.cos(yaw)
                sine = math.sin(yaw)
                relative_x = ox - float(state.entity.x)
                relative_z = oz - float(state.entity.z)
                local_origin = (
                    relative_x * cosine - relative_z * sine,
                    oy - float(state.entity.y),
                    relative_x * sine + relative_z * cosine,
                )
                local_direction = (
                    dx * cosine - dz * sine,
                    dy,
                    dx * sine + dz * cosine,
                )
                bounds_min, bounds_max = self._mob_visual_bounds(state)
                if state.blueprint.key == "shulker":
                    from end_mob_combat import shulker_bounds
                    bounds_min, bounds_max = shulker_bounds(state)
                if state.blueprint.key == "magma_cube":
                    factor = state.magma_size / 2.0
                    bounds_min = tuple(value * factor for value in bounds_min)
                    bounds_max = tuple(value * factor for value in bounds_max)
                distance = _ray_aabb_distance(
                    local_origin,
                    local_direction,
                    bounds_min,
                    bounds_max,
                    max_distance,
                )
                if distance is None:
                    continue
            else:
                # Preserve the original procedural-mob selection volume for
                # portable/open-assets builds.
                bound_x, bound_y, bound_z = self.blueprint_bounds[state.blueprint.key]
                scale = state.blueprint.scale * (state.magma_size / 2.0 if state.blueprint.key == "magma_cube" else 1.0)
                cx = float(state.entity.x)
                cy = float(state.entity.y) + bound_y * scale * 0.52
                cz = float(state.entity.z)
                radius = max(bound_x, bound_z, bound_y * 0.34) * scale + 0.12
                to_x, to_y, to_z = cx - ox, cy - oy, cz - oz
                projection = to_x * dx + to_y * dy + to_z * dz
                closest_sq = (
                    to_x * to_x + to_y * to_y + to_z * to_z
                ) - projection * projection
                if closest_sq > radius * radius:
                    continue
                offset = math.sqrt(max(0.0, radius * radius - closest_sq))
                # Test the sphere's entry/exit interval, not its center. Short
                # arrow segments can cross the near surface without reaching
                # the center, and a ray starting inside must hit immediately.
                if projection + offset < 0.0:
                    continue
                distance = max(0.0, projection - offset)
                if distance > max_distance:
                    continue
            if nearest is None or distance < nearest.distance:
                nearest = MobHit(state, distance)
        end_mobs = getattr(self, "end_mobs", None)
        if end_mobs is not None:
            bullet_hit = end_mobs.hit_bullet((ox, oy, oz), (dx, dy, dz), max_distance)
            if bullet_hit is not None and (nearest is None or bullet_hit[1] < nearest.distance):
                nearest = MobHit(bullet_hit[0].owner, bullet_hit[1], projectile=bullet_hit[0])
        boss = getattr(self, "end_boss", None)
        if boss is not None:
            boss_hit = boss.raycast((ox, oy, oz), (dx, dy, dz), max_distance)
            if boss_hit is not None and (nearest is None or boss_hit.distance < nearest.distance):
                nearest = boss_hit
        return nearest

    def damage(
        self,
        hit: MobHit,
        amount: int = 4,
        *,
        provoke: bool = True,
        projectile: bool = False,
    ) -> bool:
        """Apply a hit and provoke otherwise-neutral retaliating species."""

        state = hit.state
        bullet = getattr(hit, "projectile", None)
        if bullet is not None:
            was_active = bool(bullet.entity.enabled)
            bullet.entity.enabled = False
            bullet.lifetime = 0.0
            return was_active
        if bool(getattr(state, "boss_target", False)):
            boss = getattr(self, "end_boss", None)
            return bool(boss is not None and boss.damage(hit, amount, cause="arrow" if projectile else "player", source=self.player))
        if projectile and state.blueprint.key == "shulker" and state.shulker_open < .15:
            self._play_mob_sound(state, "hurt_closed")
            return True
        # Death can deliver loot through an external callback. Never apply a
        # late alarm or hit tilt to a recycled slot or a newly loaded realm.
        hit_context = (
            str(self.world.dimension),
            getattr(self.world, "dimension_revision", 0),
            int(getattr(self, "_combat_epoch", 0)),
            state.generation,
        )
        if not self._damage_state(
            state,
            amount,
            cause="player",
            source=self.player,
        ):
            return False
        if hit_context != (
            str(self.world.dimension),
            getattr(self.world, "dimension_revision", 0),
            int(getattr(self, "_combat_epoch", 0)),
            state.generation,
        ):
            return True
        # A tiny knock/tilt gives immediate feedback without spawning particles.
        state.entity.rotation_z = state.rng.choice((-7.0, 7.0))
        if provoke and state.blueprint.key == "iron_golem" and state.health > 0:
            state.anger_remaining = state.rng.uniform(
                IRON_GOLEM_ANGER_MIN_SECONDS,
                IRON_GOLEM_ANGER_MAX_SECONDS,
            )
            dx_player = float(self.player.x - state.entity.x)
            dz_player = float(self.player.z - state.entity.z)
            state.desired_yaw = math.degrees(
                math.atan2(dx_player, dz_player)
            ) % 360.0
            state.moving = True
            # Let the freshly angered golem retaliate promptly while retaining
            # the normal one-second cadence after its first swing.
            state.action_cooldown = min(state.action_cooldown, 0.15)
        elif provoke and state.blueprint.key == "wolf" and state.health > 0:
            state.anger_remaining = state.rng.uniform(20.0, 39.0)
            state.desired_yaw = math.degrees(math.atan2(float(self.player.x - state.entity.x),
                                                     float(self.player.z - state.entity.z))) % 360.0
            state.moving = True
            state.action_cooldown = min(state.action_cooldown, .15)
            state.ai_remaining = 0.0
            self._sync_wolf_anger_visual(state)
            self._play_mob_sound(state, "growl")
        elif provoke and state.blueprint.key == "enderman" and state.health > 0:
            self._provoke_enderman(state)
            # Direct melee does not guarantee a teleport, but a deterministic
            # per-state roll gives the mob its characteristic evasive response.
            if state.rng.random() < 0.35:
                self._try_enderman_teleport(state)
        elif (
            provoke
            and state.blueprint.key in NEUTRAL_NETHER_MOB_KEYS
            and (state.health > 0 or state.blueprint.key == "zombified_piglin")
        ):
            self._provoke_neutral_nether_group(state)
        if self._mob_is_boat_passenger(state):
            # Retaliation retains its anger for a later release, but the same
            # swing cannot start a seated attack or walking animation.
            state.moving = False
            state.attack_ticks_remaining = 0.0
            state.fuse_remaining = -1.0
        return True


# Backward-compatible name for external code built against the cow-only version.
CowManager = MobManager
