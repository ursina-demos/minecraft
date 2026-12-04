"""Bounded, swept player-arrow simulation using the shared dart mesh.

The interaction controller owns inventory, damage, dimensions, and destruction;
this module only moves one projectile and reports its first impact.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache
from typing import Callable, Iterable

from ursina import Entity, Texture, color

from block_types import is_solid_block
from gear_meshes import make_arrow_mesh
from render_shaders import create_arrow_shader
from settings import PROJECTILE_ARROW_PATH
from voxel_raycast import BlockGetter, RaycastHit, voxel_dda

Vec3 = tuple[float, float, float]
MobRaycast = Callable[[Vec3, Vec3, float], object | None]
ARROW_GRAVITY = 20.0
ARROW_DRAG_PER_TICK = 0.99
ARROW_MAX_AGE = 8.0
ARROW_MAX_FRAME_DT = 0.25
ARROW_MAX_STEP_DT = 0.02


@dataclass(slots=True)
class PlayerArrowProjectile:
    entity: Entity
    dimension: str
    dimension_revision: int
    velocity: Vec3
    damage: int
    age: float = 0.0


@dataclass(frozen=True, slots=True)
class ArrowImpact:
    position: Vec3
    mob_hit: object | None = None
    block_hit: RaycastHit | None = None
    expired: bool = False


def _vector(values: Iterable[float]) -> Vec3:
    x, y, z = (float(value) for value in values)
    return x, y, z


def _orient(entity: Entity, direction: Vec3) -> None:
    dx, dy, dz = direction
    if math.hypot(dx, dy, dz) <= 1.0e-9:
        return
    entity.rotation_y = math.degrees(math.atan2(dx, dz))
    entity.rotation_x = -math.degrees(math.atan2(dy, math.hypot(dx, dz)))


@lru_cache(maxsize=1)
def _arrow_resources() -> tuple[object, Texture, object]:
    return (
        make_arrow_mesh(),
        Texture(str(PROJECTILE_ARROW_PATH), filtering="nearest"),
        create_arrow_shader(),
    )


def create_arrow_entity(
    position: Iterable[float],
    direction: Iterable[float],
    *,
    brightness: float = 1.0,
) -> Entity:
    """Instance the shared dart mesh without reparenting earlier arrows."""

    origin, look = _vector(position), _vector(direction)
    if not all(math.isfinite(value) for value in (*origin, *look, brightness)):
        raise ValueError("Arrow position, direction, and brightness must be finite")
    mesh, texture, shader = _arrow_resources()
    entity = Entity(
        name="player_arrow",
        position=origin,
        model=None,
        collider=None,
        shader=shader,
        color=color.white,
    )
    entity.model = mesh.instanceTo(entity)
    entity.texture = texture
    entity.set_shader_input("mob_brightness", max(0.0, min(1.0, brightness)))
    _orient(entity, look)
    return entity


def step_arrow(
    arrow: PlayerArrowProjectile,
    dt: float,
    get_collision_block: BlockGetter,
    mob_raycast: MobRaycast | None = None,
    object_raycast: Callable[[Vec3, Vec3, float], RaycastHit | None] | None = None,
) -> ArrowImpact | None:
    """Move at most .25 seconds and report the first swept collision or expiry.

    All raycasts use the same segment. A solid voxel wins coincident hits, so
    targets behind walls cannot be damaged. The caller handles returned hits
    exactly once and removes the arrow from its own projectile collection.
    """

    position = _vector(arrow.entity.position)
    velocity = _vector(arrow.velocity)
    dt = float(dt)
    if not all(math.isfinite(value) for value in (*position, *velocity, arrow.age, dt)):
        safe_position = tuple(value if math.isfinite(value) else 0.0 for value in position)
        return ArrowImpact(safe_position, expired=True)
    if arrow.age >= ARROW_MAX_AGE or arrow.age < 0.0:
        return ArrowImpact(position, expired=True)
    remaining = min(max(0.0, dt), ARROW_MAX_FRAME_DT, ARROW_MAX_AGE - arrow.age)
    while remaining > 1.0e-9:
        step = min(ARROW_MAX_STEP_DT, remaining)
        dx = velocity[0] * step
        dy = velocity[1] * step - 0.5 * ARROW_GRAVITY * step * step
        dz = velocity[2] * step
        direction = (dx, dy, dz)
        distance = math.hypot(dx, dy, dz)
        if not math.isfinite(distance):
            return ArrowImpact(position, expired=True)
        block_hit = None
        mob_hit = None
        if distance > 1.0e-12:
            block_hit = voxel_dda(position, direction, distance, get_collision_block, is_solid_block)
            if object_raycast is not None:
                object_hit = object_raycast(position, direction, distance)
                if (object_hit is not None and math.isfinite(object_hit.distance)
                    and 0.0 <= object_hit.distance <= distance + 1e-9
                    and (block_hit is None or object_hit.distance < block_hit.distance - 1e-9)):
                    block_hit = object_hit
            if mob_raycast is not None:
                mob_hit = mob_raycast(position, direction, distance)
                if mob_hit is not None:
                    mob_distance = float(getattr(mob_hit, "distance", math.inf))
                    if not math.isfinite(mob_distance) or not 0.0 <= mob_distance <= distance + 1.0e-9:
                        mob_hit = None
            if block_hit is not None and (
                mob_hit is None or block_hit.distance <= float(mob_hit.distance) + 1.0e-9
            ):
                mob_hit = None
                impact_distance = block_hit.distance
            elif mob_hit is not None:
                block_hit = None
                impact_distance = min(distance, float(mob_hit.distance))
            else:
                impact_distance = None
            if impact_distance is not None:
                fraction = impact_distance / distance
                position = tuple(position[index] + direction[index] * fraction for index in range(3))
                arrow.entity.position = position
                arrow.age += step * fraction
                _orient(arrow.entity, direction)
                return ArrowImpact(position, mob_hit, block_hit)
        position = tuple(position[index] + direction[index] for index in range(3))
        if not all(math.isfinite(value) for value in position):
            return ArrowImpact(_vector(arrow.entity.position), expired=True)
        drag = ARROW_DRAG_PER_TICK ** (step * 20.0)
        velocity = (
            velocity[0] * drag,
            (velocity[1] - ARROW_GRAVITY * step) * drag,
            velocity[2] * drag,
        )
        arrow.entity.position = position
        arrow.velocity = velocity
        arrow.age += step
        remaining -= step
    _orient(arrow.entity, velocity)
    if arrow.age >= ARROW_MAX_AGE - 1.0e-9:
        arrow.age = ARROW_MAX_AGE
        return ArrowImpact(position, expired=True)
    return None
