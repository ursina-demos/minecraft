"""End populations and Shulker combat using the shared mob pool and damage path."""
from __future__ import annotations

from dataclasses import dataclass
import math
import random

from ursina import Entity, Mesh, color, destroy
from block_types import AIR, is_solid_block
from voxel_raycast import voxel_dda

SHULKER_RANGE = 24.0
SHULKER_BULLET_SPEED = 4.2
SHULKER_BULLET_DAMAGE = 4
SHULKER_LEVITATION_SECONDS = 10.0


@dataclass(slots=True)
class ShulkerBullet:
    entity: object
    owner: object | None = None
    generation: int = -1
    velocity: tuple[float, float, float] = (0.0, 0.0, 0.0)
    lifetime: float = 0.0


def anchor_key(position):
    return ",".join(str(math.floor(float(v))) for v in position)


def shulker_bounds(state):
    """Enclose the shell and the gap under its raised cap."""
    opening = min(1.0, max(0.0, float(state.shulker_open)))
    return (-0.43, 0.0, -0.43), (0.43, 0.9 + 0.45 * opening, 0.43)


class EndMobController:
    """Bounded native End population, attached shells and homing projectiles."""

    def __init__(self, manager):
        self.manager = manager
        self.rng = random.Random(0xE11D)
        self.spawn_remaining = 0.0
        self.bullets: list[ShulkerBullet] = []
        self.defeated_anchors: set[str] = set()
        self._bullet_mesh = None
        self._disposed = False

    def dispose(self):
        self.clear_projectiles()
        for bullet in self.bullets:
            destroy(bullet.entity)
        self.bullets.clear()
        self._bullet_mesh = None
        self._disposed = True

    def _bullet_visual(self, parent):
        """Build a four-sided glowing spindle with alternating bright facets."""
        if self._bullet_mesh is None:
            rim = ((0.15, 0.02, 0), (0, 0.02, 0.15), (-0.15, 0.02, 0), (0, 0.02, -0.15))
            vertices, colors = [], []
            for i, point in enumerate(rim):
                neighbor = rim[(i + 1) % len(rim)]
                vertices.extend((point, (0, 0.21, 0), neighbor,
                                 point, neighbor, (0, -0.17, 0)))
                upper = color.rgb32(134, 241, 240) if i % 2 else color.rgb32(245, 180, 246)
                lower = color.rgb32(77, 134, 182) if i % 2 else color.rgb32(152, 100, 177)
                colors.extend((upper,) * 3 + (lower,) * 3)
            self._bullet_mesh = Mesh(vertices=vertices, triangles=list(range(len(vertices))),
                                     colors=colors, mode="triangle", static=True)
        node = Entity(parent=parent, model=None, unlit=True, double_sided=True)
        node.model = self._bullet_mesh.copyTo(node)

    def clear_projectiles(self):
        for bullet in self.bullets:
            bullet.entity.enabled = False
            bullet.lifetime = 0.0
            bullet.owner = None

    def _is_live(self, bullet):
        state = bullet.owner
        return bool(state is not None and state.generation == bullet.generation
                    and state.health > 0 and not state.death_started
                    and state.entity.enabled
                    and state.resident_dimension == self.manager.world.dimension)

    def update(self, dt):
        if self._disposed:
            return
        manager = self.manager
        if manager.world.dimension != "end":
            self.clear_projectiles()
            return
        self._update_bullets(dt)
        if not manager.player.movement_ready:
            return
        self.spawn_remaining -= dt
        if self.spawn_remaining > 0:
            return
        self.spawn_remaining = 1.5
        self._spawn_population()

    def _spawn_population(self):
        manager = self.manager
        player = manager.player
        generator = getattr(manager.world, "generator", None)
        anchors_for = getattr(generator, "shulker_spawn_anchors", None)
        if callable(anchors_for):
            radius = 38
            anchors = anchors_for(math.floor(player.x) - radius, math.floor(player.x) + radius,
                                  math.floor(player.z) - radius, math.floor(player.z) + radius)
            claimed = {anchor_key(s.shulker_anchor) for s in manager.mobs
                       if s.blueprint.key == "shulker" and s.shulker_anchor is not None
                       and (s.entity.enabled or s.preserve_on_respawn)}
            persisted = getattr(manager.world, "is_end_shulker_defeated", None)
            budget = 2
            for anchor in sorted(anchors, key=lambda a: (a[0] - player.x) ** 2 + (a[2] - player.z) ** 2):
                key = anchor_key(anchor)
                if (key in claimed or key in self.defeated_anchors
                    or callable(persisted) and persisted(anchor)):
                    continue
                x, y, z = map(float, anchor)
                position = (math.floor(x) + .5, y, math.floor(z) + .5)
                state = manager._spawn_runtime_mob("shulker", position, yaw=0.0)
                if state is not None:
                    state.shulker_anchor = tuple(map(float, anchor))
                    state.action_cooldown = 1.0
                    budget -= 1
                    if budget <= 0:
                        break
        living = [s for s in manager.mobs if s.blueprint.key == "enderman"
                  and s.resident_dimension == "end" and s.entity.enabled and s.health > 0]
        import settings
        target = 5 if settings.PROFILE == "rpi" else 9
        if len(living) >= target:
            return
        # Endermen are neutral ordinary actors on every island and around cities.
        # A fresh nearby spawn is collision-tested before allocating a pool slot.
        height_at = getattr(generator, "surface_height", None)
        if not callable(height_at):
            return
        for _ in range(18):
            angle = self.rng.uniform(0, math.tau)
            radius = self.rng.uniform(8, 26)
            x, z = math.floor(player.x + math.sin(angle) * radius) + .5, math.floor(player.z + math.cos(angle) * radius) + .5
            floor = height_at(math.floor(x), math.floor(z))
            if floor is None or float(floor) < 0:
                continue
            y = manager.world.find_surface_feet_y(x, z)
            if y is None:
                continue
            if manager._spawn_runtime_mob("enderman", (x, y, z), avoid_mobs=True) is not None:
                break

    def on_death(self, state):
        if state.blueprint.key != "shulker" or state.shulker_anchor is None:
            return
        self.defeated_anchors.add(anchor_key(state.shulker_anchor))
        mark = getattr(self.manager.world, "mark_end_shulker_defeated", None)
        if callable(mark):
            mark(state.shulker_anchor)
        for bullet in self.bullets:
            if bullet.owner is state:
                bullet.entity.enabled = False
                bullet.lifetime = 0

    def update_shulker(self, state, dt):
        manager = self.manager
        player = manager.player
        state.moving = False
        dx, dy, dz = player.x - state.entity.x, player.y + .9 - state.entity.y, player.z - state.entity.z
        target = dx * dx + dy * dy + dz * dz <= SHULKER_RANGE ** 2
        target = target and manager._mob_has_clear_path_to_player(state)
        # Shell closes between bursts; the player can exploit its open firing window.
        desired_open = 1.0 if target and state.action_cooldown < 2.0 else 0.0
        previous_open = state.shulker_open
        state.shulker_open += max(-dt * 2.5, min(dt * 2.5, desired_open - state.shulker_open))
        if state.shulker_open > previous_open and not manager._mob_position_clear(state, tuple(state.entity.position)):
            state.shulker_open = previous_open
        state.entity.set_shader_input("mob_shulker_open", float(state.shulker_open))
        state.desired_yaw = math.degrees(math.atan2(dx, dz)) % 360
        if target and state.shulker_open > .8 and state.action_cooldown <= 0:
            self._shoot(state)
            state.action_cooldown = state.rng.uniform(3.0, 4.5)
        # A broken attachment moves the shell to a nearby supported clear cell.
        if not is_solid_block(manager.world.get_block(math.floor(state.entity.x), math.floor(state.entity.y) - 1, math.floor(state.entity.z))):
            self.teleport(state)

    def teleport(self, state):
        manager = self.manager
        if manager._mob_is_boat_passenger(state):
            return False
        origin = tuple(float(v) for v in state.entity.position)
        for _ in range(12):
            x, z = math.floor(origin[0]) + state.rng.randint(-6, 6) + .5, math.floor(origin[2]) + state.rng.randint(-6, 6) + .5
            for offset in (0, -1, 1, -2, 2):
                y = math.floor(origin[1]) + offset
                if y < 1 or not is_solid_block(manager.world.get_block(math.floor(x), y - 1, math.floor(z))):
                    continue
                destination = (x, float(y), z)
                if manager._mob_position_clear(state, destination):
                    state.entity.position = destination
                    state.target_feet_y = float(y)
                    state.shulker_open = 0
                    manager._play_effect("shulker.teleport", destination)
                    return True
        return False

    def _shoot(self, state):
        bullet = next((b for b in self.bullets if not b.entity.enabled), None)
        if bullet is None:
            if len(self.bullets) >= 12:
                return False
            entity = Entity(name="shulker_bullet", model=None, collider=None, enabled=False)
            self._bullet_visual(entity)
            bullet = ShulkerBullet(entity)
            self.bullets.append(bullet)
        bullet.entity.position = (state.entity.x, state.entity.y + .85, state.entity.z)
        bullet.owner = state
        bullet.generation = state.generation
        bullet.velocity = (0, 2.5, 0)
        bullet.lifetime = 12
        bullet.entity.enabled = True
        self.manager._play_mob_sound(state, "shoot")
        return True

    def _update_bullets(self, dt):
        manager = self.manager
        epoch = int(getattr(manager, "_combat_epoch", 0))
        for bullet in self.bullets:
            if not bullet.entity.enabled:
                continue
            if not self._is_live(bullet):
                bullet.entity.enabled = False
                continue
            bullet.lifetime -= dt
            if bullet.lifetime <= 0:
                bullet.entity.enabled = False
                continue
            start = tuple(float(v) for v in bullet.entity.position)
            target = (float(manager.player.x), float(manager.player.y) + .9, float(manager.player.z))
            direction = tuple(target[i] - start[i] for i in range(3))
            length = math.sqrt(sum(v * v for v in direction))
            desired = tuple(v / max(length, 1e-9) * SHULKER_BULLET_SPEED for v in direction)
            blend = min(1.0, dt * 3.0)
            bullet.velocity = tuple(bullet.velocity[i] + (desired[i] - bullet.velocity[i]) * blend for i in range(3))
            displacement = tuple(v * dt for v in bullet.velocity)
            distance = math.sqrt(sum(v * v for v in displacement))
            from mobs import _ray_aabb_distance
            width = float(getattr(manager.player, "width", .6)) * .5 + .16
            low = (target[0] - width, float(manager.player.y) - .1, target[2] - width)
            high = (target[0] + width, float(manager.player.y) + float(getattr(manager.player, "height", 1.8)) + .1, target[2] + width)
            ray = tuple(v / max(distance, 1e-9) for v in displacement)
            block = voxel_dda(start, ray, distance, manager.world.get_block, is_targetable=is_solid_block)
            hit = _ray_aabb_distance(start, ray, low, high, distance)
            if hit is not None and (block is None or hit < block.distance):
                bullet.entity.enabled = False
                bullet.lifetime = 0
                shield = bool(getattr(manager.player, "shield_raised", False))
                if shield:
                    manager._play_effect("shield.block", target)
                else:
                    if manager.ui is not None:
                        manager.ui.take_damage(SHULKER_BULLET_DAMAGE, source="Shulker projectile")
                    # A lethal hit may synchronously respawn: never carry levitation
                    # into the fresh life after its projectiles have been cleared.
                    if int(getattr(manager, "_combat_epoch", 0)) != epoch:
                        return
                    apply = getattr(manager.player, "apply_levitation", None)
                    if callable(apply):
                        apply(SHULKER_LEVITATION_SECONDS)
                continue
            if block is not None:
                bullet.entity.enabled = False
                bullet.lifetime = 0
                continue
            bullet.entity.position = tuple(start[i] + displacement[i] for i in range(3))
            age_ticks = (12.0 - bullet.lifetime) * 20.0
            bullet.entity.rotation = (math.cos(age_ticks * .1) * 180,
                                      math.sin(age_ticks * .1) * 180,
                                      math.sin(age_ticks * .15) * 360)

    def hit_bullet(self, origin, direction, max_distance):
        """Return the closest active bullet, permitting defensive melee/arrows."""
        from mobs import _ray_aabb_distance
        nearest = None
        for bullet in self.bullets:
            if not bullet.entity.enabled:
                continue
            position = tuple(float(v) for v in bullet.entity.position)
            distance = _ray_aabb_distance(origin, direction,
                                         tuple(v - .18 for v in position),
                                         tuple(v + .18 for v in position), max_distance)
            if distance is not None and (nearest is None or distance < nearest[1]):
                nearest = bullet, distance
        return nearest
