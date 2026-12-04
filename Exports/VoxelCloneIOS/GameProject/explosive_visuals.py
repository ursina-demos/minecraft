"""Lightweight Ursina visuals for :mod:`explosives` events.

``ExplosionController`` owns gameplay and calls this adapter through its
``primed_*`` and ``flash`` callbacks.  The adapter deliberately has no world or
controller dependency: primed TNT is a textured, non-colliding cube with the
familiar accelerating white fuse pulse, while each completed explosion reuses
a small fixed set of entities for a short expanding flash.

The implementation also works with the project's graphics-free runtime stub.
A solid-color primitive also shows the effect when its texture is unavailable.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import math
from pathlib import Path
from typing import Callable, Final, Iterable

from ursina import Entity, Shader, Texture, color, destroy as destroy_entity, scene

from explosives import ExplosionFlashEvent, FuseAnimationState, PrimedTNT
from render_shaders import _FOG_FRAGMENT_LIBRARY, _install_root_shader_defaults


PROJECT_ROOT: Final[Path] = Path(__file__).resolve().parent
DEFAULT_TNT_TEXTURE_PATH: Final[Path] = (
    PROJECT_ROOT / "assets" / "textures" / "blocks" / "tnt_side.png"
)
DEFAULT_MAX_FLASHES: Final[int] = 8
DEFAULT_PARTICLE_COUNT: Final[int] = 10

_TEXTURE_CACHE: dict[str, object] = {}


@lru_cache(maxsize=1)
def _explosive_shader() -> Shader:
    """Preserve textured/tinted effects on the engine's OpenGL-2.1 path."""

    _install_root_shader_defaults()
    return Shader(
        language=Shader.GLSL,
        vertex=r"""#version 120
uniform mat4 p3d_ModelViewProjectionMatrix;
uniform mat4 p3d_ModelViewMatrix;
attribute vec4 p3d_Vertex;
attribute vec2 p3d_MultiTexCoord0;
varying vec2 explosive_uv;
varying float v_cylindrical_distance;
void main() {
    gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex;
    vec3 view_position = (p3d_ModelViewMatrix * p3d_Vertex).xyz;
    v_cylindrical_distance = max(length(view_position.xz), abs(view_position.y));
    explosive_uv = p3d_MultiTexCoord0;
}
""",
        fragment=r"""#version 120
uniform sampler2D p3d_Texture0;
uniform vec4 p3d_ColorScale;
varying vec2 explosive_uv;
""" + _FOG_FRAGMENT_LIBRARY + r"""
void main() {
    vec4 texel = texture2D(p3d_Texture0, explosive_uv) * p3d_ColorScale;
    gl_FragColor = apply_atmosphere_fog(texel);
}
""",
    )


def _load_optional_texture(source: object | None) -> object | None:
    """Return a ready texture or load an existing path with nearest filtering."""

    if source is None:
        return None
    if isinstance(source, Texture):
        return source
    try:
        path = Path(source)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return source
    if not path.is_file():
        return None
    key = str(path.resolve())
    cached = _TEXTURE_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        cached = Texture(str(path), filtering="nearest")
    except Exception:
        return None
    _TEXTURE_CACHE[key] = cached
    return cached


def _make_translucent(entity: Entity) -> None:
    """Enable alpha rendering when the active runtime exposes the helpers."""

    entity.shader = _explosive_shader()
    entity.texture = "white_cube"
    try:
        entity.set_transparency(True)
    except Exception:
        pass
    try:
        entity.set_depth_write(False)
    except Exception:
        pass
    try:
        entity.unlit = True
    except Exception:
        pass


def _retire_entity_tree(entity: Entity) -> None:
    """Make a hierarchy inert immediately, including in the no-op test stub."""

    for child in tuple(getattr(entity, "children", ())):
        _retire_entity_tree(child)
    try:
        entity.enabled = False
        entity.collider = None
        entity.model = None
    except Exception:
        pass
    parent = getattr(entity, "parent", None)
    try:
        destroy_entity(entity)
    except Exception:
        pass
    children = getattr(parent, "children", None)
    try:
        if entity in children:
            children.remove(entity)
    except (AttributeError, TypeError, ValueError):
        pass


def _finite_nonnegative(value: float, *, name: str) -> float:
    result = float(value)
    if not math.isfinite(result) or result < 0.0:
        raise ValueError(f"{name} must be finite and non-negative")
    return result


def _particle_direction(index: int, count: int) -> tuple[float, float, float]:
    """Even deterministic unit vectors without random allocations per flash."""

    # Fibonacci-sphere points distribute the tiny particle budget more evenly
    # than axis-aligned debris while remaining reproducible in focused tests.
    sample_count = max(1, int(count))
    fraction = (float(index) + 0.5) / float(sample_count)
    y = 1.0 - 2.0 * fraction
    radial = math.sqrt(max(0.0, 1.0 - y * y))
    theta = float(index) * 2.399963229728653  # golden angle in radians
    return radial * math.cos(theta), y, radial * math.sin(theta)


@dataclass(slots=True)
class PrimedTNTVisual:
    """The render handle returned to ``PrimedTNT.visual_handle``."""

    entity_id: int
    dimension: str
    root: Entity
    body: Entity
    white_flash: Entity
    requested_visible: bool = True
    destroyed: bool = False

    def apply(self, primed: PrimedTNT, state: FuseAnimationState) -> None:
        """Apply an authoritative fuse pose without advancing a local clock."""

        if self.destroyed:
            return
        self.dimension = str(primed.dimension)
        self.requested_visible = bool(state.visible)
        self.root.position = tuple(map(float, primed.position))
        pulse = max(0.01, float(state.pulse_scale))
        self.root.scale = (pulse, pulse, pulse)
        self.white_flash.enabled = bool(state.flash_on and state.visible)
        if state.flash_on:
            alpha = round(120.0 + max(0.0, min(1.0, state.progress)) * 120.0)
            self.white_flash.color = color.rgba32(255, 255, 255, alpha)


@dataclass(slots=True)
class ExplosionFlashVisual:
    """One bounded, preallocated blast effect advanced by :meth:`tick`."""

    event: ExplosionFlashEvent
    root: Entity
    core: Entity
    shell: Entity
    particles: tuple[Entity, ...]
    directions: tuple[tuple[float, float, float], ...]
    elapsed: float = 0.0
    destroyed: bool = False

    @property
    def progress(self) -> float:
        duration = max(1e-9, float(self.event.duration))
        return max(0.0, min(1.0, self.elapsed / duration))

    def apply(self) -> None:
        if self.destroyed:
            return
        progress = self.progress
        # Fast ease-out reads as an impulse instead of an inflating balloon.
        expansion = 1.0 - (1.0 - progress) ** 3
        visible_radius = float(self.event.radius) * (0.08 + 0.92 * expansion)
        diameter = max(0.01, visible_radius * 2.0)
        fade = (1.0 - progress) ** 2

        self.shell.scale = (diameter, diameter, diameter)
        self.core.scale = (diameter * 0.56,) * 3
        self.shell.color = color.rgba32(255, 246, 210, round(142.0 * fade))
        self.core.color = color.rgba32(255, 176, 48, round(205.0 * fade))

        travel = float(self.event.radius) * (0.16 + 1.05 * expansion)
        particle_scale = max(
            0.015,
            float(self.event.radius) * (0.12 * (1.0 - progress) + 0.018),
        )
        particle_alpha = round(220.0 * fade)
        for index, (particle, direction) in enumerate(
            zip(self.particles, self.directions)
        ):
            lift = float(self.event.radius) * 0.18 * progress * progress
            particle.position = (
                direction[0] * travel,
                direction[1] * travel + lift,
                direction[2] * travel,
            )
            local_scale = particle_scale * (0.82 + 0.08 * (index % 4))
            particle.scale = (local_scale,) * 3
            particle.rotation = (
                31.0 * index + 210.0 * progress,
                47.0 * index + 275.0 * progress,
                19.0 * index + 165.0 * progress,
            )
            particle.color = color.rgba32(
                255,
                116 + (index % 3) * 36,
                22,
                particle_alpha,
            )


class ExplosionVisualController:
    """Adapter for every visual callback exposed by ``ExplosionController``.

    Pass ``spawn``, ``update_primed``, ``destroy_primed`` and ``flash`` to the
    correspondingly named constructor hooks.  Call :meth:`tick` from the game
    update loop to animate and retire completed blast flashes.  There is no
    ambiguous ``update`` alias: ``update_primed`` consumes a controller
    callback, whereas ``tick`` consumes frame delta time.
    """

    def __init__(
        self,
        *,
        parent: Entity | None = None,
        dimension_provider: Callable[[], str] | None = None,
        tnt_texture_path: object | None = DEFAULT_TNT_TEXTURE_PATH,
        max_flashes: int = DEFAULT_MAX_FLASHES,
        particle_count: int = DEFAULT_PARTICLE_COUNT,
    ) -> None:
        flash_limit = int(max_flashes)
        debris_count = int(particle_count)
        if flash_limit < 1:
            raise ValueError("max_flashes must be at least one")
        if debris_count < 0 or debris_count > 32:
            raise ValueError("particle_count must be between zero and 32")
        self.root = Entity(
            parent=scene if parent is None else parent,
            name="explosion_visual_controller",
            model=None,
            collider=None,
        )
        self.dimension_provider = dimension_provider
        self.tnt_texture = _load_optional_texture(tnt_texture_path)
        self.max_flashes = flash_limit
        self.particle_count = debris_count
        self._primed: dict[int, PrimedTNTVisual] = {}
        self._flashes: list[ExplosionFlashVisual] = []
        self._destroyed = False

    @property
    def active_primed_count(self) -> int:
        return len(self._primed)

    @property
    def active_flash_count(self) -> int:
        return len(self._flashes)

    @property
    def active_flashes(self) -> tuple[ExplosionFlashVisual, ...]:
        return tuple(self._flashes)

    def visual_for(self, primed_or_id: PrimedTNT | int) -> PrimedTNTVisual | None:
        entity_id = (
            int(primed_or_id.entity_id)
            if isinstance(primed_or_id, PrimedTNT)
            else int(primed_or_id)
        )
        return self._primed.get(entity_id)

    def callback_bundle(self) -> dict[str, object]:
        """Return keyword arguments accepted directly by ExplosionController."""

        return {
            "primed_spawn": self.spawn,
            "primed_update": self.update_primed,
            "primed_destroy": self.destroy_primed,
            "flash": self.flash,
        }

    def _dimension_visible(self, dimension: str, requested: bool = True) -> bool:
        if not requested:
            return False
        if self.dimension_provider is None:
            return True
        try:
            return str(self.dimension_provider()) == str(dimension)
        except Exception:
            # Visual callbacks must never prevent a gameplay explosion.
            return bool(requested)

    def _ensure_alive(self) -> None:
        if self._destroyed:
            raise RuntimeError("ExplosionVisualController has been destroyed")

    def spawn(self, primed: PrimedTNT) -> PrimedTNTVisual:
        """Create and return the visual handle for a newly primed TNT entity."""

        self._ensure_alive()
        previous = self._primed.pop(int(primed.entity_id), None)
        if previous is not None:
            self._retire_primed(previous)

        root = Entity(
            parent=self.root,
            name=f"primed_tnt_{int(primed.entity_id)}",
            model=None,
            collider=None,
            position=tuple(map(float, primed.position)),
            enabled=self._dimension_visible(str(primed.dimension)),
        )
        body = Entity(
            parent=root,
            name="primed_tnt_body",
            model="cube",
            texture=self.tnt_texture or "white_cube",
            shader=_explosive_shader(),
            collider=None,
            scale=(0.98, 0.98, 0.98),
            color=(
                color.rgba32(255, 255, 255, 255)
                if self.tnt_texture is not None
                else color.rgba32(192, 42, 34, 255)
            ),
        )
        white_flash = Entity(
            parent=root,
            name="primed_tnt_white_flash",
            model="cube",
            collider=None,
            scale=(1.015, 1.015, 1.015),
            color=color.rgba32(255, 255, 255, 190),
            unlit=True,
            enabled=False,
        )
        _make_translucent(white_flash)
        try:
            body.unlit = False
        except Exception:
            pass
        visual = PrimedTNTVisual(
            entity_id=int(primed.entity_id),
            dimension=str(primed.dimension),
            root=root,
            body=body,
            white_flash=white_flash,
        )
        self._primed[visual.entity_id] = visual
        return visual

    def update_primed(
        self,
        primed: PrimedTNT,
        state: FuseAnimationState,
    ) -> PrimedTNTVisual:
        """Apply one authoritative fuse-animation state and return its handle."""

        self._ensure_alive()
        visual = self.visual_for(primed)
        if visual is None:
            visual = self.spawn(primed)
        visual.apply(primed, state)
        visual.root.enabled = self._dimension_visible(
            visual.dimension,
            visual.requested_visible,
        )
        if not visual.root.enabled:
            visual.white_flash.enabled = False
        return visual

    def destroy_primed(self, primed: PrimedTNT) -> bool:
        """Retire one TNT visual.  Repeated controller callbacks are harmless."""

        visual = self._primed.pop(int(primed.entity_id), None)
        if visual is None:
            return False
        self._retire_primed(visual)
        return True

    @staticmethod
    def _retire_primed(visual: PrimedTNTVisual) -> None:
        if visual.destroyed:
            return
        visual.destroyed = True
        _retire_entity_tree(visual.root)

    def flash(self, event: ExplosionFlashEvent) -> ExplosionFlashVisual | None:
        """Spawn a bounded translucent blast flash for one explosion event."""

        self._ensure_alive()
        radius = float(event.radius)
        duration = float(event.duration)
        if not math.isfinite(radius) or radius <= 0.0:
            raise ValueError("Explosion flash radius must be positive and finite")
        if not math.isfinite(duration) or duration <= 0.0:
            return None

        while len(self._flashes) >= self.max_flashes:
            oldest = self._flashes.pop(0)
            self._retire_flash(oldest)

        root = Entity(
            parent=self.root,
            name="explosion_flash",
            model=None,
            collider=None,
            position=tuple(map(float, event.position)),
            enabled=self._dimension_visible(str(event.dimension)),
        )
        try:
            shell = Entity(
                parent=root,
                name="explosion_shell",
                model="sphere",
                collider=None,
                wireframe=True,
                unlit=True,
            )
            core = Entity(
                parent=root,
                name="explosion_core",
                model="sphere",
                collider=None,
                unlit=True,
            )
        except Exception:
            shell = Entity(
                parent=root,
                name="explosion_shell",
                model="cube",
                collider=None,
                wireframe=True,
            )
            core = Entity(
                parent=root,
                name="explosion_core",
                model="cube",
                collider=None,
            )
        _make_translucent(shell)
        _make_translucent(core)

        particles: list[Entity] = []
        directions: list[tuple[float, float, float]] = []
        for index in range(self.particle_count):
            particle = Entity(
                parent=root,
                name=f"explosion_particle_{index}",
                model="cube",
                collider=None,
                unlit=True,
            )
            _make_translucent(particle)
            particles.append(particle)
            directions.append(_particle_direction(index, self.particle_count))

        visual = ExplosionFlashVisual(
            event=event,
            root=root,
            core=core,
            shell=shell,
            particles=tuple(particles),
            directions=tuple(directions),
        )
        visual.apply()
        self._flashes.append(visual)
        return visual

    @staticmethod
    def _retire_flash(visual: ExplosionFlashVisual) -> None:
        if visual.destroyed:
            return
        visual.destroyed = True
        _retire_entity_tree(visual.root)

    def tick(self, delta_seconds: float) -> None:
        """Advance flashes, refresh dimension visibility, and clean up effects."""

        elapsed = _finite_nonnegative(delta_seconds, name="Explosion visual delta")
        if self._destroyed:
            return

        for visual in self._primed.values():
            visual.root.enabled = self._dimension_visible(
                visual.dimension,
                visual.requested_visible,
            )
            if not visual.root.enabled:
                visual.white_flash.enabled = False

        survivors: list[ExplosionFlashVisual] = []
        for visual in self._flashes:
            visual.elapsed += elapsed
            visual.root.enabled = self._dimension_visible(visual.event.dimension)
            if visual.elapsed >= float(visual.event.duration):
                self._retire_flash(visual)
                continue
            visual.apply()
            survivors.append(visual)
        self._flashes = survivors

    def destroy(self) -> None:
        """Retire all owned hierarchies; safe to call more than once."""

        if self._destroyed:
            return
        self._destroyed = True
        for visual in tuple(self._primed.values()):
            self._retire_primed(visual)
        self._primed.clear()
        for visual in tuple(self._flashes):
            self._retire_flash(visual)
        self._flashes.clear()
        _retire_entity_tree(self.root)


__all__ = [
    "DEFAULT_MAX_FLASHES",
    "DEFAULT_PARTICLE_COUNT",
    "DEFAULT_TNT_TEXTURE_PATH",
    "ExplosionFlashVisual",
    "ExplosionVisualController",
    "PrimedTNTVisual",
]
