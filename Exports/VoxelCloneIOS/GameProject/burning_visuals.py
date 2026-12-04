"""Reusable animated fire visuals for mobs and the first-person camera.

The gameplay systems remain authoritative for whether an actor is burning.
This module only owns a small Entity hierarchy and a deterministic animation
clock, making it safe to drive from both the real Ursina runtime and the
project's graphics-free runtime stub.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import lru_cache
import math
from pathlib import Path
from typing import Final

from ursina import Entity, Shader, Texture, camera, color, destroy as destroy_entity


DEFAULT_FIRE_FRAMES_PER_SECOND: Final[float] = 20.0
DEFAULT_FALLBACK_CYCLE_SECONDS: Final[float] = 0.8

# Textures are shared by every mob fire effect instead of being loaded once per
# entity.  Missing files are deliberately not cached, so a later asset rebuild
# can become visible without restarting an editor session.
_TEXTURE_CACHE: dict[str, object] = {}


def _as_frame_tuple(value: object) -> tuple[object, ...]:
    if value is None:
        return ()
    if isinstance(value, (str, bytes, Path, Texture)):
        return (value,)
    if isinstance(value, Iterable):
        return tuple(frame for frame in value if frame is not None)
    return (value,)


def resolve_fire_texture_paths(
    texture_paths: Mapping[str, object] | Iterable[object] | object | None = None,
    *,
    settings_module: object | None = None,
) -> dict[str, tuple[object, ...]]:
    """Return normalized animation layers in stable render order.

    ``settings.FIRE_TEXTURE_PATHS`` is the preferred public integration name.
    ``FIRE_ANIMATION_TEXTURE_PATHS`` remains supported for the current asset
    builder, allowing this helper to land without forcing a settings migration.
    Passing an explicit empty mapping deliberately requests primitive fallback
    visuals instead of consulting settings.
    """

    configured = texture_paths
    if configured is None:
        try:
            if settings_module is None:
                import settings as settings_module  # type: ignore[no-redef]
            configured = getattr(settings_module, "FIRE_TEXTURE_PATHS", None)
            if configured is None:
                configured = getattr(
                    settings_module,
                    "FIRE_ANIMATION_TEXTURE_PATHS",
                    {},
                )
        except Exception:
            configured = {}

    if isinstance(configured, Mapping):
        items = list(configured.items())
        preferred_order = {"fire_0": 0, "fire_1": 1}
        items.sort(
            key=lambda item: (
                preferred_order.get(str(item[0]), 2),
                str(item[0]),
            )
        )
        return {
            str(layer): frames
            for layer, value in items
            if (frames := _as_frame_tuple(value))
        }

    frames = _as_frame_tuple(configured)
    return {"fire_0": frames} if frames else {}


def _has_fire_alpha(texture: object) -> bool:
    # The WebGL loader substitutes an opaque 1x1 texture on a decoding error.
    native = getattr(texture, "_texture", None)
    if native is None or not hasattr(native, "get_num_components"):
        return True
    return (native.get_x_size() > 1 and native.get_y_size() > 1
            and native.get_num_components() in (2, 4))


def load_fire_texture(source: object) -> object | None:
    if isinstance(source, Texture):
        return source if _has_fire_alpha(source) else None
    try:
        path = Path(source)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        # A caller may supply an already-loaded engine-specific texture object.
        return source
    if not path.is_file():
        return None
    cache_key = str(path.resolve())
    cached = _TEXTURE_CACHE.get(cache_key)
    if cached is not None:
        return cached
    try:
        loaded = Texture(str(path), filtering="nearest")
    except Exception:
        return None
    if not _has_fire_alpha(loaded):
        return None
    _TEXTURE_CACHE[cache_key] = loaded
    return loaded


def _loaded_fire_layers(
    texture_paths: Mapping[str, object] | Iterable[object] | object | None,
) -> tuple[tuple[object, ...], ...]:
    resolved = resolve_fire_texture_paths(texture_paths)
    layers: list[tuple[object, ...]] = []
    for sources in resolved.values():
        frames = tuple(
            loaded
            for source in sources
            if (loaded := load_fire_texture(source)) is not None
        )
        if frames:
            layers.append(frames)
    return tuple(layers)


@lru_cache(maxsize=1)
def _fire_panel_shader() -> Shader:
    return Shader(
        name="actor_and_hud_fire",
        language=Shader.GLSL,
        vertex="""#version 120
uniform mat4 p3d_ModelViewProjectionMatrix;
attribute vec4 p3d_Vertex;
attribute vec2 p3d_MultiTexCoord0;
varying vec2 fire_uv;
void main() {
    gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex;
    fire_uv = p3d_MultiTexCoord0;
}
""",
        fragment="""#version 120
uniform sampler2D p3d_Texture0;
uniform vec4 p3d_ColorScale;
uniform float fire_has_sprite;
varying vec2 fire_uv;
void main() {
    vec4 flame;
    if (fire_has_sprite > 0.5) {
        flame = texture2D(p3d_Texture0, fire_uv);
    } else {
        vec2 p = (floor(fire_uv * 16.0) + 0.5) / 16.0;
        float x = p.x - p.y * 0.12;
        float height = max(0.66 - abs(x - 0.22) * 2.8,
                        max(0.94 - abs(x - 0.53) * 3.2,
                            0.53 - abs(x - 0.78) * 2.9));
        if (p.y >= height) discard;
        vec3 amber = vec3(1.0, 0.42, 0.07);
        vec3 gold = vec3(1.0, 0.82, 0.22);
        flame = vec4(mix(amber, gold, step(p.y, height * 0.58)), 1.0);
    }
    if (flame.a <= 0.0039) discard;
    gl_FragColor = flame * p3d_ColorScale;
}
""",
        default_input={"fire_has_sprite": 0.0},
    )


def make_fire_panel(*, opacity: int, screen: bool = False, **kwargs) -> Entity:
    """Create an emissive cutout without letting clear pixels hide later draws."""
    panel = Entity(
        model="quad", collider=None, double_sided=True, unlit=True,
        shader=_fire_panel_shader(), color=color.rgba32(255, 255, 255, opacity),
        **kwargs,
    )
    panel.set_transparency(True)
    if screen:
        panel.always_on_top = True
        # The UI camera renders after the world, then draws its HUD over the flames.
        panel.set_bin("background", 0)
    else:
        panel.set_bin("transparent", 0)
    panel.set_depth_write(False)
    panel.set_shader_input("fire_has_sprite", 0.0)
    return panel


def bind_fire_texture(panel: Entity, frame: object | None) -> None:
    if frame is not None:
        panel.texture = frame
    panel.set_shader_input("fire_has_sprite", float(frame is not None))


@dataclass(slots=True)
class _Panel:
    entity: Entity
    layer_index: int
    phase_offset: float
    base_position: tuple[float, float, float]
    base_scale: tuple[float, float, float]
    last_frame: int = -1


class _AnimatedFireVisual:
    """Shared clock and render-state handling for world and screen fire."""

    def __init__(
        self,
        *,
        parent: Entity,
        name: str,
        texture_paths: Mapping[str, object] | Iterable[object] | object | None,
        frames_per_second: float,
        enabled: bool,
    ) -> None:
        rate = float(frames_per_second)
        if not math.isfinite(rate) or rate <= 0.0:
            raise ValueError("Fire animation frame rate must be positive and finite")
        self.frames_per_second = rate
        self._layers = _loaded_fire_layers(texture_paths)
        self._frame_count = max((len(layer) for layer in self._layers), default=0)
        self._cycle_seconds = (
            self._frame_count / self.frames_per_second
            if self._frame_count
            else DEFAULT_FALLBACK_CYCLE_SECONDS
        )
        self.phase = 0.0
        self.root = Entity(
            parent=parent,
            name=name,
            model=None,
            collider=None,
            enabled=bool(enabled),
        )
        self.panels: list[_Panel] = []
        self._disposed = False

    @property
    def enabled(self) -> bool:
        return bool(self.root.enabled) and not self._disposed

    @property
    def using_textures(self) -> bool:
        return bool(self._layers)

    @property
    def frame_count(self) -> int:
        return self._frame_count

    def _make_panel(
        self,
        *,
        name: str,
        layer_index: int,
        phase_offset: float,
        position: tuple[float, float, float],
        rotation: tuple[float, float, float],
        scale: tuple[float, float, float],
        always_on_top: bool = False,
    ) -> Entity:
        entity = make_fire_panel(
            parent=self.root, name=name, position=position, rotation=rotation,
            scale=scale, opacity=205 if always_on_top else 224,
            screen=always_on_top,
        )
        panel = _Panel(
            entity=entity,
            layer_index=int(layer_index),
            phase_offset=float(phase_offset) % 1.0,
            base_position=tuple(map(float, position)),
            base_scale=tuple(map(float, scale)),
        )
        self.panels.append(panel)
        return entity

    def set_phase(self, phase: float) -> float:
        raw_phase = float(phase)
        if not math.isfinite(raw_phase):
            raise ValueError("Fire animation phase must be finite")
        self.phase = raw_phase % 1.0
        self._apply_phase()
        return self.phase

    def set_enabled(self, enabled: bool, *, reset_phase: bool = False) -> None:
        if self._disposed:
            return
        if reset_phase:
            self.set_phase(0.0)
        self.root.enabled = bool(enabled)
        if enabled:
            self._apply_phase(force_texture=True)

    def enable(self, *, reset_phase: bool = False) -> None:
        self.set_enabled(True, reset_phase=reset_phase)

    def disable(self, *, reset_phase: bool = False) -> None:
        self.set_enabled(False, reset_phase=reset_phase)

    def update(self, delta_seconds: float) -> float:
        raw_delta = float(delta_seconds)
        if not math.isfinite(raw_delta):
            raise ValueError("Fire animation delta must be finite")
        if self.enabled and raw_delta > 0.0:
            self.set_phase(self.phase + raw_delta / self._cycle_seconds)
        return self.phase

    update_phase = update

    def _apply_phase(self, *, force_texture: bool = False) -> None:
        for panel_index, panel in enumerate(self.panels):
            local_phase = (self.phase + panel.phase_offset) % 1.0
            if self._layers:
                layer = self._layers[panel.layer_index % len(self._layers)]
                frame_index = min(len(layer) - 1, int(local_phase * len(layer)))
                if force_texture or frame_index != panel.last_frame:
                    bind_fire_texture(panel.entity, layer[frame_index])
                    panel.last_frame = frame_index

            # A subtle independent pulse keeps fallback primitives visibly
            # animated and prevents textured crossed planes moving in lockstep.
            wave = math.sin(math.tau * local_phase + panel_index * 0.71)
            width, height, depth = panel.base_scale
            panel.entity.scale = (
                width * (1.0 + 0.035 * wave),
                height * (1.0 + 0.055 * wave),
                depth,
            )
            x, y, z = panel.base_position
            panel.entity.position = (x, y + height * 0.018 * wave, z)

    def dispose(self) -> None:
        if self._disposed:
            return
        self.root.enabled = False
        for panel in self.panels:
            try:
                destroy_entity(panel.entity)
            except Exception:
                pass
        try:
            destroy_entity(self.root)
        except Exception:
            pass
        self.panels.clear()
        self._disposed = True


class MobBurningVisual(_AnimatedFireVisual):
    """Animated crossed flame planes attached to a mob Entity."""

    def __init__(
        self,
        parent: Entity,
        *,
        texture_paths: Mapping[str, object] | Iterable[object] | object | None = None,
        height: float = 1.8,
        width: float = 0.82,
        frames_per_second: float = DEFAULT_FIRE_FRAMES_PER_SECOND,
        enabled: bool = False,
    ) -> None:
        visual_height = float(height)
        visual_width = float(width)
        if (
            not math.isfinite(visual_height)
            or not math.isfinite(visual_width)
            or visual_height <= 0.0
            or visual_width <= 0.0
        ):
            raise ValueError("Mob fire width and height must be positive and finite")
        super().__init__(
            parent=parent,
            name="mob_burning_visual",
            texture_paths=texture_paths,
            frames_per_second=frames_per_second,
            enabled=enabled,
        )

        visible_layers = max(1, min(2, len(self._layers)))
        for layer_index in range(visible_layers):
            layer_scale = 1.0 - 0.13 * layer_index
            for cross_index, yaw in enumerate((45.0, -45.0)):
                self._make_panel(
                    name=f"mob_fire_{layer_index}_{cross_index}",
                    layer_index=layer_index,
                    phase_offset=layer_index * 0.17 + cross_index * 0.035,
                    position=(0.0, visual_height * (0.50 + layer_index * 0.045), 0.0),
                    rotation=(0.0, yaw, 0.0),
                    scale=(
                        visual_width * layer_scale,
                        visual_height * layer_scale,
                        1.0,
                    ),
                )
        self._apply_phase(force_texture=True)


class ScreenFireOverlay(_AnimatedFireVisual):
    """Lightweight animated first-person fire at the bottom of ``camera.ui``."""

    def __init__(
        self,
        *,
        parent: Entity | None = None,
        texture_paths: Mapping[str, object] | Iterable[object] | object | None = None,
        frames_per_second: float = DEFAULT_FIRE_FRAMES_PER_SECOND,
        enabled: bool = False,
    ) -> None:
        ui_parent = camera.ui if parent is None else parent
        super().__init__(
            parent=ui_parent,
            name="player_screen_fire_overlay",
            texture_paths=texture_paths,
            frames_per_second=frames_per_second,
            enabled=enabled,
        )
        layer_count = max(1, min(2, len(self._layers)))
        for index, x in enumerate((-0.285, 0.285)):
            layer_index = index % layer_count
            self._make_panel(
                name=f"screen_fire_{index}",
                layer_index=layer_index,
                phase_offset=index * 0.21,
                position=(x, -0.39, 0.02 + index * 0.001),
                rotation=(0.0, 0.0, -7.0 if index == 0 else 7.0),
                scale=(0.64, 0.34, 1.0),
                always_on_top=True,
            )
        self._apply_phase(force_texture=True)


# Short aliases make both likely integration call sites self-documenting.
BurningVisual = MobBurningVisual
PlayerFireOverlay = ScreenFireOverlay


__all__ = (
    "BurningVisual",
    "DEFAULT_FALLBACK_CYCLE_SECONDS",
    "DEFAULT_FIRE_FRAMES_PER_SECOND",
    "MobBurningVisual",
    "PlayerFireOverlay",
    "ScreenFireOverlay",
    "resolve_fire_texture_paths",
)
