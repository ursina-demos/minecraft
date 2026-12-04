"""One persistent Ender Dragon with bounded combat, crystals, and an articulated flight rig.

The mob manager owns this helper's update/hit routing.  The world owns crystal
voxels and durable End progress; this controller never generates chunks, edits
another dimension, or creates a replacement dragon after a recorded victory.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache
from typing import Callable, Iterable

from ursina import Entity, camera, color, destroy, scene

from block_types import AIR, END_CRYSTAL, is_solid_block
from chunk import world_to_chunk
from explosives import ExplosionDamageEvent, RadialDamageTarget
from dragon_death_visuals import DRAGON_DEATH_SECONDS, DRAGON_DEATH_RISE_SPEED
from mob_blueprints import BLUEPRINT_BY_KEY
from voxel_raycast import voxel_dda

Vec3 = tuple[float, float, float]
Cell = tuple[int, int, int]
DRAGON_MAX_HEALTH = 200
CRYSTAL_HEAL_RANGE = 36.0
CRYSTAL_BACKLASH_RANGE = 16.0
MAX_BREATH_PROJECTILES = 4
MAX_BREATH_CLOUDS = 6
_PHASES = (("circle", 12.0), ("strafe", 8.0), ("circle", 9.0),
           ("dive", 5.0), ("perch", 12.0))


@lru_cache(maxsize=1)
def _effect_shader():
    from ursina import Shader
    from render_shaders import _FOG_FRAGMENT_LIBRARY
    return Shader(language=Shader.GLSL, vertex="""#version 120
uniform mat4 p3d_ModelViewProjectionMatrix;
uniform mat4 p3d_ModelViewMatrix;
attribute vec4 p3d_Vertex;
varying float v_cylindrical_distance;
void main() {
    gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex;
    vec3 p = (p3d_ModelViewMatrix * p3d_Vertex).xyz;
    v_cylindrical_distance = max(length(p.xz), abs(p.y));
}
""", fragment="""#version 120
uniform vec4 effect_color;
""" + _FOG_FRAGMENT_LIBRARY + """
void main() { gl_FragColor = apply_atmosphere_fog(effect_color); }
""")


def _add(a: Vec3, b: Vec3) -> Vec3:
    return tuple(a[i] + b[i] for i in range(3))


def _sub(a: Vec3, b: Vec3) -> Vec3:
    return tuple(a[i] - b[i] for i in range(3))


def _mul(a: Vec3, scale: float) -> Vec3:
    return tuple(v * scale for v in a)


def _length(v: Vec3) -> float:
    return math.sqrt(sum(a * a for a in v))


def _wrap(angle: float) -> float:
    return (angle + 180.0) % 360.0 - 180.0


def _ray_box(origin: Vec3, direction: Vec3, low: Vec3, high: Vec3, limit: float):
    near, far = 0.0, float(limit)
    for axis in range(3):
        if abs(direction[axis]) < 1e-10:
            if not low[axis] <= origin[axis] <= high[axis]:
                return None
            continue
        first = (low[axis] - origin[axis]) / direction[axis]
        second = (high[axis] - origin[axis]) / direction[axis]
        near, far = max(near, min(first, second)), min(far, max(first, second))
        if near > far:
            return None
    return near


@dataclass(slots=True)
class DragonState:
    entity: Entity
    blueprint: object
    health: int = DRAGON_MAX_HEALTH
    generation: int = 0
    boss_target: bool = True
    resident_dimension: str = "end"
    death_started: bool = False


@dataclass(frozen=True, slots=True)
class DragonHit:
    state: DragonState
    distance: float
    generation: int


@dataclass(slots=True)
class BreathProjectile:
    position: Vec3
    velocity: Vec3
    remaining: float = 5.0


@dataclass(slots=True)
class BreathCloud:
    position: Vec3
    remaining: float = 7.0
    radius: float = 3.4


class EndBossController:
    """A single manager-owned boss; ``visuals=False`` supports logic fixtures."""

    def __init__(self, manager, *, visuals: bool = True) -> None:
        self.manager = manager
        self.world = manager.world
        self.player = manager.player
        self.visuals = bool(visuals)
        parent = manager if isinstance(manager, Entity) else scene
        self.entity = Entity(parent=parent, name="ender_dragon_boss", enabled=False,
                             model=None, collider=None)
        self.state = DragonState(self.entity, BLUEPRINT_BY_KEY["ender_dragon"])
        self.max_health = DRAGON_MAX_HEALTH
        self.phase = "circle"
        self.phase_elapsed = 0.0
        self.age = 0.0
        self._phase_index = 0
        self._phase_duration = _PHASES[0][1]
        self._angle = 0.0
        self._flight_height = 48.0
        self._center: Vec3 = (0.0, 25.0, 0.0)
        self._phase_target: Vec3 = (0.0, 25.0, 0.0)
        self._spawned = False
        self._disposed = False
        self._visual_root = None
        self.parts: dict[str, Entity] = {}
        self._posed_hit_bounds = None
        self._beam = self._beam_glow = self._bar = self._bar_fill = self._bar_label = None
        self._projectile_visuals: list[Entity] = []
        self._cloud_visuals: list[Entity] = []
        self.projectiles: list[BreathProjectile] = []
        self.clouds: list[BreathCloud] = []
        self.crystals_alive: tuple[Cell, ...] = ()
        self.healing_crystal: Cell | None = None
        self._crystal_plans: tuple[Cell, ...] = ()
        self._plan_generator = None
        self._seen_destroyed: set[Cell] = set()
        self._crystal_timer = 0.0
        self._heal_elapsed = 0.0
        self._shot_cooldown = 1.5
        self._contact_cooldown = 0.0
        self._breath_damage_cooldown = 0.0
        self._hurt_remaining = 0.0
        self._death_remaining = 0.0
        self._death_visuals = None
        self._victory_handler: Callable[[], object] | None = None
        self._victory_emitted = False
        self._epoch = 0
        self._seen_context = self._context()
        self._health_callback: Callable[[int, int, bool], object] | None = None
        self._last_health_payload = None
        if self._defeated():
            self.state.health = 0
            self.state.death_started = True

    @property
    def health(self) -> int:
        return self.state.health

    @health.setter
    def health(self, value: int) -> None:
        # Useful to load a health checkpoint or prepare an isolated acceptance
        # fixture.  Gameplay defeats still go through damage()/the world hook.
        self.state.health = max(0, min(self.max_health, int(value)))

    @property
    def position(self) -> Vec3:
        return tuple(map(float, self.entity.position))

    @property
    def active(self) -> bool:
        return (not self._disposed and str(getattr(self.world, "dimension", "")) == "end"
                and bool(self.entity.enabled) and self.health > 0
                and not self.state.death_started and not self._defeated())

    def _context(self):
        return (str(getattr(self.world, "dimension", "")),
                getattr(self.world, "dimension_revision", 0),
                getattr(self.manager, "_combat_epoch", 0), self._epoch)

    @property
    def death_animation_active(self) -> bool:
        return (not self._disposed and self.state.death_started
                and str(getattr(self.world, "dimension", "")) == "end"
                and self._death_remaining > 0)

    def _defeated(self) -> bool:
        return bool(getattr(self.world, "end_progress", {}).get("dragon_defeated", False))

    def set_victory_handler(self, callback: Callable[[], object] | None) -> None:
        """Notify one newly earned victory; loading defeated progress never fires."""
        self._victory_handler = callback

    def set_health_callback(self, callback) -> None:
        self._health_callback = callback
        self._last_health_payload = None
        self._notify_health()

    def _notify_health(self) -> None:
        payload = (self.health, self.max_health, self.active)
        if payload == self._last_health_payload:
            return
        self._last_health_payload = payload
        if self._bar is not None:
            self._bar.enabled = payload[2]
            self._bar_fill.scale_x = 0.46 * self.health / self.max_health
            self._bar_label.text = f"Ender Dragon  {self.health} / {self.max_health}"
        if self._health_callback is not None:
            self._health_callback(*payload)

    def _ensure_visuals(self) -> None:
        if not self.visuals or self._visual_root is not None:
            return
        from minecraft_mob_models import build_end_dragon_visual
        from ui import Entity as UIEntity, Text
        texture = getattr(self.manager, "textures", {}).get("ender_dragon")
        shader = getattr(self.manager, "shader", None)
        self._visual_root, self.parts = build_end_dragon_visual(
            self.entity, texture=texture, shader=shader
        )
        self.entity.set_shader_input("mob_emissive_eyes", 3.0)
        glow_shader = _effect_shader()
        for name, width, alpha in (("_beam", 0.09, 220), ("_beam_glow", 0.24, 70)):
            node = Entity(parent=scene, name="dragon_crystal_healing_beam", model="cube",
                          color=color.rgba32(208, 92, 255, alpha), shader=glow_shader,
                          collider=None, enabled=False, scale=(width, width, 1.0))
            node.set_shader_input("mob_brightness", 1.0)
            node.set_shader_input("effect_color", (208 / 255, 92 / 255, 1.0, alpha / 255))
            setattr(self, name, node)
        for index in range(MAX_BREATH_PROJECTILES):
            node = Entity(parent=scene, name=f"dragon_breath_orb_{index}", model="sphere",
                          color=color.rgba32(177, 58, 226, 220), scale=0.65,
                          shader=glow_shader, collider=None, enabled=False)
            node.set_shader_input("mob_brightness", 1.0)
            node.set_shader_input("effect_color", (177 / 255, 58 / 255, 226 / 255, 0.86))
            self._projectile_visuals.append(node)
        for index in range(MAX_BREATH_CLOUDS):
            node = Entity(parent=scene, name=f"dragon_breath_cloud_{index}", model="sphere",
                          color=color.rgba32(171, 57, 220, 100), shader=glow_shader,
                          collider=None, enabled=False, double_sided=True)
            node.set_shader_input("mob_brightness", 1.0)
            node.set_shader_input("effect_color", (171 / 255, 57 / 255, 220 / 255, 0.39))
            self._cloud_visuals.append(node)
        self._bar = UIEntity(parent=camera.ui, name="dragon_boss_bar", enabled=False)
        UIEntity(parent=self._bar, model="quad", position=(0, 0.43), scale=(0.466, 0.019),
               color=color.rgba32(28, 12, 33, 225), collider=None)
        self._bar_fill = UIEntity(parent=self._bar, model="quad", position=(-0.23, 0.43, -0.001),
                                origin_x=-0.5, scale=(0.46, 0.013),
                                color=color.rgba32(188, 70, 223, 255), collider=None)
        self._bar_label = Text(parent=self._bar, text="Ender Dragon", origin=(0, 0),
                               position=(0, 0.455), scale=0.9)
        self._last_health_payload = None

    def clear_projectiles(self) -> None:
        self._epoch += 1
        self.state.generation += 1
        self.projectiles.clear()
        self.clouds.clear()
        self._contact_cooldown = self._breath_damage_cooldown = 1.0
        for node in self._projectile_visuals + self._cloud_visuals:
            node.enabled = False

    def _set_hidden(self) -> None:
        self.entity.enabled = False
        if self._death_visuals is not None:
            self._death_visuals.hide()
        for node in (self._beam, self._beam_glow, self._bar):
            if node is not None:
                node.enabled = False
        self.healing_crystal = None
        self._notify_health()

    def _loaded(self, cell: Cell) -> bool:
        chunks = getattr(self.world, "chunks", None)
        return not isinstance(chunks, dict) or world_to_chunk(cell[0], cell[2]) in chunks

    def _refresh_plans(self) -> None:
        generator = getattr(self.world, "generator", None)
        if generator is self._plan_generator:
            return
        self._plan_generator = generator
        plans = getattr(generator, "crystal_plans", None)
        records = tuple(plans()) if callable(plans) else ()
        self._crystal_plans = tuple(dict.fromkeys(tuple(map(int, p.position)) for p in records))[:10]
        center = getattr(generator, "exit_portal_center", (0, 25, 0))
        center = center() if callable(center) else center
        self._center = tuple(map(float, center))
        self._flight_height = max(45.0, max((p[1] for p in self._crystal_plans), default=38) + 7.0)
        self._crystal_timer = 0.0

    def _crystal_destroyed(self, position: Cell) -> bool:
        predicate = getattr(self.world, "is_end_crystal_destroyed", None)
        if callable(predicate):
            return bool(predicate(position))
        key = ",".join(map(str, position))
        return key in getattr(self.world, "end_progress", {}).get("destroyed_crystals", ())

    def on_crystal_destroyed(self, position: Iterable[int]) -> bool:
        """Post-commit event: mark once and apply one nearby-dragon backlash."""

        cell = tuple(map(int, position))
        if len(cell) != 3 or cell in self._seen_destroyed:
            return False
        if self._crystal_destroyed(cell):
            self._seen_destroyed.add(cell)
            return False
        self._seen_destroyed.add(cell)
        context = self._context()
        mark = getattr(self.world, "mark_end_crystal_destroyed", None)
        if callable(mark):
            mark(cell)
        self.crystals_alive = tuple(p for p in self.crystals_alive if p != cell)
        if self.healing_crystal == cell:
            self.healing_crystal = None
        if context != self._context():
            return True
        if self.active and _length(_sub(_add(tuple(map(float, cell)), (0.5, 0.5, 0.5)),
                                      self._body_point())) <= CRYSTAL_BACKLASH_RANGE:
            self.damage(self.state, 10, cause="crystal")
        return True

    def _scan_crystals(self) -> None:
        alive = []
        edits = getattr(self.world, "modifications", {})
        context = self._context()
        for cell in self._crystal_plans:
            if self._crystal_destroyed(cell):
                self._seen_destroyed.add(cell)
                continue
            edit = edits.get(cell)
            explicitly_removed = edit is not None and int(edit[0]) != END_CRYSTAL
            if explicitly_removed or (self._loaded(cell) and self.world.get_block(*cell) != END_CRYSTAL):
                self.on_crystal_destroyed(cell)
                if context != self._context() or self._defeated():
                    return
                continue
            # An untouched generated crystal remains authoritative while its
            # chunk is outside the stream.  Never read placeholder AIR there.
            alive.append(cell)
        self.crystals_alive = tuple(alive)

    def _body_point(self) -> Vec3:
        return self._local_point((0.0, 2.26, 0.0))

    def _local_point(self, point: Vec3) -> Vec3:
        yaw = math.radians(float(self.entity.rotation_y))
        c, s = math.cos(yaw), math.sin(yaw)
        x, y, z = self.position
        return x + point[0] * c + point[2] * s, y + point[1], z - point[0] * s + point[2] * c

    def _mouth_point(self) -> Vec3:
        head = self.parts.get("head")
        if head is not None:
            return tuple(map(float, scene.getRelativePoint(head, (0.0, -0.22, 1.07))))
        return self._local_point((0.0, 2.51, 5.31))

    def _player_center(self) -> Vec3:
        return (float(self.player.x), float(self.player.y) + 0.9, float(self.player.z))

    def _clear_line(self, origin: Vec3, target: Vec3) -> bool:
        delta = _sub(target, origin)
        length = _length(delta)
        if length <= 0.05:
            return True
        return voxel_dda(origin, delta, max(0.0, length - 0.08), self.world.get_block,
                         is_targetable=is_solid_block) is None

    def set_phase(self, phase: str) -> None:
        """Enter a supported phase, also useful for bounded native validation."""

        if phase not in {p[0] for p in _PHASES}:
            raise ValueError(f"Unknown dragon phase: {phase!r}")
        self.phase, self.phase_elapsed = phase, 0.0
        self._phase_duration = next(duration for name, duration in _PHASES if name == phase)
        target = self._player_center()
        dx, dz = target[0] - self._center[0], target[2] - self._center[2]
        radius = max(1.0, math.hypot(dx, dz) / 28.0)
        self._phase_target = (self._center[0] + dx / radius,
                              max(self._center[1] + 1.0, target[1]),
                              self._center[2] + dz / radius)
        self._shot_cooldown = 1.8

    def _move(self, dt: float) -> None:
        self._angle += dt * (0.26 if self.phase == "circle" else 0.18)
        if self.phase == "circle":
            target = (self._center[0] + math.sin(self._angle) * 32.0,
                      self._flight_height + math.sin(self.age * 0.4) * 2.0,
                      self._center[2] + math.cos(self._angle) * 32.0)
            speed = 12.0
        elif self.phase == "strafe":
            target = (self._phase_target[0] + math.sin(self._angle) * 18.0,
                      max(self._phase_target[1] + 11.0, self._flight_height - 7.0),
                      self._phase_target[2] + math.cos(self._angle) * 18.0)
            speed = 13.0
        elif self.phase == "dive":
            target = _add(self._phase_target, (0.0, -0.7, -5.0))
            speed = 18.0
        else:
            target = (self._center[0], self._center[1] + 0.5, self._center[2] - 7.0)
            speed = 13.0
        delta = _sub(target, self.position)
        distance = _length(delta)
        step = _mul(delta, min(1.0, speed * dt / max(distance, 1e-6)))
        # Do not drive the torso straight through a pillar.  The wings remain
        # decorative sweep; attacking the player still requires line of sight.
        body = self._body_point()
        if _length(step) > 0.0 and not self._clear_line(body, _add(body, _mul(step, 2.0))):
            step = (step[0] * 0.25, abs(step[1]) + dt * 7.0, step[2] * 0.25)
        self.entity.position = _add(self.position, step)
        if self.phase == "perch" and distance < 1.5:
            desired_yaw = 0.0
        elif self.phase == "strafe":
            look = _sub(self._player_center(), self.position)
            desired_yaw = math.degrees(math.atan2(look[0], look[2]))
        else:
            desired_yaw = math.degrees(math.atan2(delta[0], delta[2]))
        self.entity.rotation_y += _wrap(desired_yaw - float(self.entity.rotation_y)) * min(1.0, dt * 3.0)

    def _pose(self, dt: float) -> None:
        self._posed_hit_bounds = None
        if not self.parts:
            return
        perched = self.phase == "perch"
        beat = self.age * (2.1 if perched else 4.3)
        lift = 4.0 if perched else 29.0
        self.parts["head"].rotation_x = 6 * math.sin(beat * .49)
        self.parts["head"].rotation_y = 9 * math.sin(beat * .21)
        for side, sign in (("l", -1), ("r", 1)):
            self.parts["wing_" + side].rotation_z = sign * (9 + lift * math.sin(beat))
            self.parts["tip_" + side].rotation_z = sign * (5 + lift * .55 * math.sin(beat - .8))
        for index in range(5):
            tail = self.parts[f"tail{index}"]
            tail.rotation_y = 6 * math.sin(beat * .57 - index * .56)
            tail.rotation_x = 3 * math.cos(beat * .38 - index * .37)

    def _damage_player(self, amount: int, source: str) -> None:
        callback = getattr(getattr(self.manager, "ui", None), "take_damage", None)
        if callable(callback):
            callback(amount, source=source)

    def _create_cloud(self, position: Vec3) -> None:
        if len(self.clouds) < MAX_BREATH_CLOUDS:
            self.clouds.append(BreathCloud(position))

    def _attack(self, dt: float) -> None:
        context = self._context()
        player = self._player_center()
        mouth = self._mouth_point()
        distance = _length(_sub(player, mouth))
        self._contact_cooldown = max(0.0, self._contact_cooldown - dt)
        self._shot_cooldown -= dt
        self._breath_damage_cooldown = max(0.0, self._breath_damage_cooldown - dt)
        contact = min((_length(_sub(player, point)), point) for point in (mouth, self._body_point()))
        if contact[0] < 2.8 and self._contact_cooldown <= 0 and self._clear_line(contact[1], player):
            self._contact_cooldown = 1.2
            self._damage_player(8, "Ender Dragon")
            if context != self._context():
                return
        if self.phase in ("strafe", "perch") and self._shot_cooldown <= 0:
            self._shot_cooldown = 2.5 if self.phase == "strafe" else 1.5
            yaw = math.radians(float(self.entity.rotation_y))
            towards = _sub(player, mouth)
            facing = (towards[0] * math.sin(yaw) + towards[2] * math.cos(yaw)) / max(distance, 1e-9)
            if 1.0 < distance <= 42.0 and facing >= 0.15 and self._clear_line(mouth, player):
                if self.phase == "perch" and distance <= 12.0:
                    self._create_cloud((player[0], float(self.player.y) + 0.2, player[2]))
                elif len(self.projectiles) < MAX_BREATH_PROJECTILES:
                    self.projectiles.append(BreathProjectile(mouth, _mul(_sub(player, mouth), 17.0 / distance)))
        survivors = []
        for shot in self.projectiles:
            shot.remaining -= dt
            delta = _mul(shot.velocity, dt)
            length = _length(delta)
            hit = voxel_dda(shot.position, delta, length, self.world.get_block, is_targetable=is_solid_block)
            direction = _mul(delta, 1.0 / max(length, 1e-9))
            p_low = (player[0] - 0.5, float(self.player.y), player[2] - 0.5)
            p_high = (player[0] + 0.5, float(self.player.y) + 1.9, player[2] + 0.5)
            player_hit = _ray_box(shot.position, direction, p_low, p_high, length)
            if player_hit is not None and (hit is None or player_hit < hit.distance):
                self._create_cloud((player[0], float(self.player.y) + 0.2, player[2]))
                if self._breath_damage_cooldown <= 0:
                    self._breath_damage_cooldown = 0.75
                    self._damage_player(4, "Dragon breath")
                    if context != self._context():
                        return
                continue
            if hit is not None:
                self._create_cloud(_add(shot.position, _mul(direction, max(0.0, hit.distance - 0.12))))
                continue
            shot.position = _add(shot.position, delta)
            if shot.remaining > 0:
                survivors.append(shot)
        self.projectiles = survivors
        for cloud in self.clouds:
            cloud.remaining -= dt
            if (self._breath_damage_cooldown <= 0 and abs(player[1] - cloud.position[1]) < 2.5
                    and math.hypot(player[0] - cloud.position[0], player[2] - cloud.position[2]) <= cloud.radius
                    and self._clear_line(cloud.position, player)):
                self._breath_damage_cooldown = 0.75
                self._damage_player(3, "Dragon breath")
                if context != self._context():
                    return
        self.clouds = [c for c in self.clouds if c.remaining > 0]

    def _update_effects(self) -> None:
        for i, node in enumerate(self._projectile_visuals):
            node.enabled = i < len(self.projectiles) and self.active
            if node.enabled:
                node.position = self.projectiles[i].position
                node.rotation_y = self.age * 130.0
        for i, node in enumerate(self._cloud_visuals):
            node.enabled = i < len(self.clouds) and self.active
            if node.enabled:
                cloud = self.clouds[i]
                node.position = cloud.position
                pulse = 0.92 + math.sin(self.age * 3.0 + i) * 0.08
                node.scale = (cloud.radius * 2.0 * pulse, 0.65, cloud.radius * 2.0 / pulse)
                node.rotation_y = self.age * 18.0 + i * 51.0
        for node in (self._beam, self._beam_glow):
            if node is None:
                continue
            node.enabled = self.active and self.healing_crystal is not None
            if node.enabled:
                start = _add(tuple(map(float, self.healing_crystal)), (0.5, 1.0, 0.5))
                end = self._body_point()
                node.position = _mul(_add(start, end), 0.5)
                node.scale_z = _length(_sub(end, start))
                node.look_at(end)

    def update(self, dt: float) -> None:
        if self._disposed:
            return
        value = float(dt)
        dt = min(0.1, max(0.0, value)) if math.isfinite(value) else 0.0
        context = self._context()
        if context != self._seen_context:
            self.clear_projectiles()
            self._seen_context = self._context()
            self._crystal_timer = 0.0
        if str(getattr(self.world, "dimension", "")) != "end":
            # A completed victory is durable. Cancel its transient spectacle on
            # leaving so returning never replays an old death or leaks rays.
            self._death_remaining = 0.0
            self._set_hidden()
            return
        if self._defeated() or self.state.death_started:
            if self._death_remaining > 0:
                step = min(dt, self._death_remaining)
                self._death_remaining = max(0.0, self._death_remaining - step)
                if self._death_remaining < 1e-8:
                    self._death_remaining = 0.0
                self.age += step
                self.entity.y += step * DRAGON_DEATH_RISE_SPEED
                self._pose(step)
                if self._death_visuals is not None:
                    self._death_visuals.update(DRAGON_DEATH_SECONDS - self._death_remaining,
                                               self._body_point())
            if self._death_remaining <= 0:
                self._set_hidden()
            return
        ready = bool(getattr(self.player, "movement_ready", True))
        near_island = math.hypot(float(self.player.x), float(self.player.z)) <= 128.0
        if not ready or not near_island:
            self.clear_projectiles()
            self._seen_context = self._context()
            self._set_hidden()
            return
        self._refresh_plans()
        self._ensure_visuals()
        if not self._spawned:
            self._spawned = True
            self.entity.position = (self._center[0], self._flight_height, self._center[2] + 32.0)
        self.entity.enabled = True
        context = self._context()
        self.age += dt
        self.phase_elapsed += dt
        self._hurt_remaining = max(0.0, self._hurt_remaining - dt)
        if self.phase_elapsed >= self._phase_duration:
            self._phase_index = (self._phase_index + 1) % len(_PHASES)
            name, duration = _PHASES[self._phase_index]
            self.set_phase(name)
            self._phase_duration = duration
        self._move(dt)
        self._pose(dt)
        self._crystal_timer -= dt
        if self._crystal_timer <= 0:
            self._crystal_timer = 0.5
            self._scan_crystals()
            if context != self._context() or not self.active:
                return
        closest = min(self.crystals_alive,
                      key=lambda cell: _length(_sub(tuple(map(float, cell)), self._body_point())), default=None)
        self.healing_crystal = (
            closest if closest is not None and _length(_sub(tuple(map(float, closest)), self._body_point())) <= CRYSTAL_HEAL_RANGE
            else None
        )
        if self.healing_crystal is None:
            self._heal_elapsed = 0.0
        else:
            self._heal_elapsed += dt
            if self._heal_elapsed + 1e-9 >= 1.0:
                self._heal_elapsed %= 1.0
                self.health = self.health + 1
        if dt > 0.0:
            self._attack(dt)
        if context != self._context() or not self.active:
            return
        self.entity.set_shader_input("mob_brightness", max(0.45, float(getattr(self.manager, "world_brightness", 1.0))))
        self.entity.set_shader_input("mob_hurt", self._hurt_remaining / 0.25)
        self.entity.set_shader_input("mob_age_ticks", self.age * 20.0)
        self.entity.set_shader_input("mob_dragon_perched", float(self.phase == "perch"))
        binder = getattr(self.manager, "_update_entity_block_lighting", None)
        if callable(binder):
            binder(self.entity, self._body_point())
        self._update_effects()
        self._notify_health()

    def raycast(self, origin: Iterable[float], direction: Iterable[float], max_distance: float) -> DragonHit | None:
        if not self.active:
            return None
        origin, direction = tuple(map(float, origin)), tuple(map(float, direction))
        if len(origin) != 3 or len(direction) != 3 or not all(math.isfinite(v) for v in (*origin, *direction, max_distance)):
            return None
        length = _length(direction)
        if length < 1e-9 or max_distance < 0:
            return None
        direction = _mul(direction, 1.0 / length)
        yaw = math.radians(float(self.entity.rotation_y))
        c, s = math.cos(yaw), math.sin(yaw)
        relative = _sub(origin, self.position)
        local_origin = (relative[0] * c - relative[2] * s, relative[1], relative[0] * s + relative[2] * c)
        local_direction = (direction[0] * c - direction[2] * s, direction[1], direction[0] * s + direction[2] * c)
        # Native meshes supply separate, pose-aware bounds for every wing,
        # neck, tail and limb. Cache only until the next pose; mesh children
        # must not join their parent's box across otherwise empty space.
        if self.parts and self._posed_hit_bounds is None:
            self._posed_hit_bounds = tuple(
                (tuple(float(v) - 0.06 for v in bounds[0]),
                 tuple(float(v) + 0.06 for v in bounds[1]))
                for part in self.parts.values() if part.model is not None
                if (bounds := part.model.getTightBounds(self.entity)) is not None
            )
        # Headless simulation queries the same shapes in their resting pose.
        boxes = self._posed_hit_bounds
        if not boxes:
            boxes = tuple(
                (tuple(p.center[i] - p.size[i] / 2 for i in range(3)),
                 tuple(p.center[i] + p.size[i] / 2 for i in range(3)))
                for p in BLUEPRINT_BY_KEY["ender_dragon"].parts
            )
        hits = [hit for low, high in boxes
                if (hit := _ray_box(local_origin, local_direction, low, high, max_distance)) is not None]
        if not hits:
            return None
        distance = min(hits)
        block = voxel_dda(origin, direction, max(0.0, distance - 0.02), self.world.get_block,
                          is_targetable=is_solid_block)
        return None if block is not None else DragonHit(self.state, distance, self.state.generation)

    def damage(self, hit_or_state, amount: int = 4, *, cause: str = "player", source=None) -> bool:
        target = getattr(hit_or_state, "state", hit_or_state)
        if target is not self.state or not self.active:
            return False
        generation = getattr(hit_or_state, "generation", self.state.generation)
        if generation != self.state.generation:
            return False
        value = max(0, int(amount))
        if not value:
            return False
        self.health = self.health - value
        self._hurt_remaining = 0.25
        if self.health <= 0:
            self.state.death_started = True
            self._death_remaining = DRAGON_DEATH_SECONDS
            if self.visuals:
                from dragon_death_visuals import DragonDeathVisuals
                self._death_visuals = DragonDeathVisuals()
            self.clear_projectiles()
            mark = getattr(self.world, "mark_end_dragon_defeated", None)
            if not callable(mark):
                mark = getattr(self.world, "on_dragon_defeated", None)
            if callable(mark):
                mark()
            self.healing_crystal = None
            self._update_effects()
        audio = getattr(self.manager, "_play_mob_sound", None)
        if callable(audio) and str(getattr(self.world, "dimension", "")) == "end":
            audio(self.state, "death" if self.health <= 0 else "hurt")
        self._notify_health()
        if self.state.death_started and not self._victory_emitted:
            self._victory_emitted = True
            if self._victory_handler is not None:
                self._victory_handler()
        return True

    def explosion_targets(self, dimension: str) -> tuple[RadialDamageTarget, ...]:
        return (RadialDamageTarget(self.state, self._body_point()),) if dimension == "end" and self.active else ()

    def apply_explosion_damage(self, event: ExplosionDamageEvent) -> bool:
        if event.dimension != "end" or event.target is not self.state or event.owner is self.state:
            return False
        return self.damage(self.state, event.amount, cause="explosion", source=event.owner)

    def dispose(self) -> None:
        if self._disposed:
            return
        self._disposed = True
        self.clear_projectiles()
        self._set_hidden()
        self._victory_handler = None
        if self._death_visuals is not None:
            self._death_visuals.dispose()
            self._death_visuals = None
        for node in [self.entity, self._beam, self._beam_glow, self._bar,
                     *self._projectile_visuals, *self._cloud_visuals]:
            if node is not None:
                destroy(node)
        self.parts.clear()


# Both names read naturally in downstream integrations.
DragonBossController = EndBossController
