"""Solar lighting, biome haze and the twilight sky for Voxel Clone."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable

from ursina import Entity, Shader, Vec3, color, scene, time, window

from block_types import WATER
from render_shaders import create_sky_shader
from settings import (
    ATMOSPHERE_UPDATE_INTERVAL,
    CHUNK_SIZE_X,
    DAY_LENGTH_SECONDS,
    DAY_NIGHT_ENABLED,
    DAY_START_FRACTION,
    END_AMBIENT_COLOR,
    END_FOG_COLOR,
    END_FOG_END,
    END_FOG_START,
    END_WORLD_BRIGHTNESS,
    MINECRAFT_DAY_TICKS,
    NETHER_AMBIENT_COLOR,
    NETHER_FOG_COLORS,
    NETHER_FOG_END,
    NETHER_FOG_START,
    OVERWORLD_BIOME_SKY_COLORS,
    OVERWORLD_FOG_COLOR,
    OVERWORLD_FOG_START_RATIO,
    OVERWORLD_SKY_COLOR,
    RENDER_DISTANCE,
)

if TYPE_CHECKING:
    from mobs import MobManager
    from world import VoxelWorld


RGB = tuple[int, int, int]
RGBA = tuple[int, int, int, int]
@dataclass(frozen=True)
class AtmosphereSample:
    """Pure sampled state, kept separate from Ursina for deterministic tests."""

    sky_rgb: RGB
    fog_rgb: RGB
    light_rgb: RGB
    world_brightness: float
    star_brightness: float
    sunrise_rgba: RGBA
    game_ticks: float


def clock_fraction_to_game_ticks(day_fraction: float) -> float:
    """Express the saved clock in ticks with sunrise at tick zero."""

    return ((float(day_fraction) - 0.25) % 1.0) * MINECRAFT_DAY_TICKS


def monsters_burn_in_daylight(day_fraction: float) -> bool:
    """Retain the game's dawn and dusk boundaries for vulnerable mobs."""

    tick = clock_fraction_to_game_ticks(day_fraction)
    return tick < 12_542 or tick >= 23_460


def celestial_angle_radians(day_fraction: float) -> float:
    """Solar orbit angle measured from local noon."""

    return ((float(day_fraction) - 0.5) % 1.0) * math.tau


def _mix_color(start: RGB, end: RGB, weight: float) -> RGB:
    return tuple(round(a + (b - a) * weight) for a, b in zip(start, end))


def _smooth_ramp(value: float, lower: float, upper: float) -> float:
    t = min(1.0, max(0.0, (value - lower) / (upper - lower)))
    return t * t * (3.0 - 2.0 * t)


def overworld_sky_rgb(biome_name: object) -> RGB:
    return OVERWORLD_BIOME_SKY_COLORS.get(
        normalize_biome_name(biome_name), OVERWORLD_SKY_COLOR
    )


def sample_overworld_atmosphere(
    day_fraction: float,
    base_sky_rgb: RGB = OVERWORLD_SKY_COLOR,
) -> AtmosphereSample:
    """Color fields follow solar altitude; a warm ribbon appears at the horizon."""

    phase = float(day_fraction) % 1.0
    altitude = math.cos(celestial_angle_radians(phase))
    daylight = _smooth_ramp(altitude, -0.22, 0.44)
    twilight = 1.0 - _smooth_ramp(abs(altitude), 0.02, 0.36)
    dawn = phase < 0.5
    rim = (255, 188, 117) if dawn else (246, 139, 158)
    horizon = _mix_color((30, 43, 69), OVERWORLD_FOG_COLOR, daylight)
    return AtmosphereSample(
        sky_rgb=_mix_color((23, 30, 60), base_sky_rgb, daylight),
        fog_rgb=_mix_color(horizon, rim, twilight * 0.55),
        light_rgb=_mix_color((140, 164, 220), (255, 245, 220), daylight),
        world_brightness=0.28 + 0.72 * daylight,
        star_brightness=0.72 * (1.0 - _smooth_ramp(altitude, -0.4, 0.05)),
        sunrise_rgba=(*rim, round(185 * twilight)),
        game_ticks=clock_fraction_to_game_ticks(phase),
    )


def normalize_biome_name(name: object) -> str:
    """Normalize display names and namespaced IDs for atmosphere lookups."""

    normalized = str(name or "").strip().lower()
    if ":" in normalized:
        normalized = normalized.rsplit(":", 1)[-1]
    return "_".join(normalized.replace("-", " ").split())


def nether_fog_rgb(biome_name: object) -> RGB:
    """Return the local haze palette, using wastes for unknown biomes."""

    key = normalize_biome_name(biome_name)
    return NETHER_FOG_COLORS.get(key, NETHER_FOG_COLORS["nether_wastes"])


def blended_nether_fog_rgb(
    biome_lookup: Callable[[int, int], object],
    world_x: float,
    world_z: float,
) -> RGB:
    """Continuously blend haze colors around the camera.

    Biomes are still sampled as integer block columns, but a separable
    eight-block tent filter weights those column centres against the camera's
    fractional position.  Samples enter and leave the filter with zero weight,
    so crossing a block or biome boundary cannot hard-switch the background.
    A homogeneous neighborhood remains exactly equal to its biome base color.
    """

    center_x = float(world_x)
    center_z = float(world_z)
    radius = 8.0
    extent = math.ceil(radius) + 1
    first_x = math.floor(center_x) - extent
    first_z = math.floor(center_z) - extent
    channels = [0.0, 0.0, 0.0]
    total_weight = 0.0

    for sample_x in range(first_x, first_x + extent * 2 + 2):
        x_weight = max(0.0, radius - abs((sample_x + 0.5) - center_x))
        if x_weight <= 0.0:
            continue
        for sample_z in range(first_z, first_z + extent * 2 + 2):
            z_weight = max(0.0, radius - abs((sample_z + 0.5) - center_z))
            if z_weight <= 0.0:
                continue
            weight = x_weight * z_weight
            rgb = nether_fog_rgb(biome_lookup(sample_x, sample_z))
            for channel in range(3):
                channels[channel] += rgb[channel] * weight
            total_weight += weight

    if total_weight <= 0.0:
        return NETHER_FOG_COLORS["nether_wastes"]
    return tuple(
        round(channel / total_weight) for channel in channels
    )  # type: ignore[return-value]


def nether_fog_distances(render_distance: int | float) -> tuple[float, float]:
    """Keep the haze inside the visible chunk radius."""

    # Rendered chunks span ``[-render_distance, +render_distance]`` around the
    # focus chunk.  At either edge of that focus chunk the nearest outer seam
    # is therefore only ``render_distance * chunk_size`` blocks away.  Finish
    # the fade there so no camera position can reveal the streamed boundary.
    fog_end = min(
        float(NETHER_FOG_END),
        max(float(CHUNK_SIZE_X), float(render_distance) * CHUNK_SIZE_X),
    )
    return min(float(NETHER_FOG_START), fog_end * 0.25), fog_end


def end_fog_distances(render_distance: int | float) -> tuple[float, float]:
    """Keep the fixed End fog inside the live streamed island boundary."""

    fog_end = min(
        float(END_FOG_END),
        max(float(CHUNK_SIZE_X), float(render_distance) * CHUNK_SIZE_X),
    )
    return min(float(END_FOG_START), fog_end * 0.25), fog_end


def create_end_sky_shader() -> Shader:
    """A fixed twilight dome with layered ribbons visible above the islands."""

    return Shader(
        language=Shader.GLSL,
        vertex=r"""
#version 120
uniform mat4 p3d_ModelViewProjectionMatrix;
attribute vec4 p3d_Vertex;
varying vec3 dome;
void main() {
    dome = p3d_Vertex.xyz;
    gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex;
}
""",
        fragment=r"""
#version 120
varying vec3 dome;
void main() {
    vec3 n = normalize(dome);
    float elevation = smoothstep(-0.04, 0.78, n.y);
    float ribbonCenter = 0.30 + 0.08 * sin(n.z * 5.0) + 0.06 * cos(n.x * 7.0);
    float ribbon = 1.0 - smoothstep(0.0, 0.09, abs(n.y - ribbonCenter));
    float echo = 1.0 - smoothstep(0.0, 0.025, abs(n.y - ribbonCenter - 0.13));
    vec3 mist = mix(vec3(0.16, 0.13, 0.22), vec3(0.053, 0.064, 0.14), elevation);
    vec3 glow = (0.65 + 0.35 * n.z) * vec3(0.05, 0.17, 0.16);
    gl_FragColor = vec4(mist + glow * (0.63 * ribbon + 0.22 * echo), 1.0);
}
""",
    )


class AtmosphereManager(Entity):
    def __init__(self, world: VoxelWorld, mobs: MobManager, sky: Entity | None) -> None:
        super().__init__(name="atmosphere_manager", model=None, collider=None)
        self.world = world
        self.mobs = mobs
        self.sky = sky
        self.day_fraction = float(DAY_START_FRACTION) % 1.0
        self._elapsed = ATMOSPHERE_UPDATE_INTERVAL
        self._last_nether_biome = ""
        self._seen_dimension_revision = int(
            getattr(self.world, "dimension_revision", 0)
        )
        self._seen_render_distance = int(
            getattr(self.world, "render_distance", RENDER_DISTANCE)
        )
        self._seen_underwater = self._player_is_underwater()
        self._overworld_sky_shader = None
        self._overworld_sky_texture = None
        self._end_sky_shader = None
        self._sky_dimension = "overworld"
        if self.sky is not None:
            # Retain the existing Sky entity, replacing only its fragment look.
            self._overworld_sky_texture = self.sky.texture
            self._overworld_sky_shader = create_sky_shader()
            self.sky.shader = self._overworld_sky_shader
        self._apply()

    @property
    def time_label(self) -> str:
        if self.world.dimension == "nether":
            return "Nether"
        if self.world.dimension == "end":
            return "End"
        total_minutes = int((self.day_fraction % 1.0) * 24.0 * 60.0)
        return f"{total_minutes // 60:02d}:{total_minutes % 60:02d}"

    @property
    def is_night(self) -> bool:
        # Beds become available once the ambient light falls below the threshold.
        return (
            self.world.dimension == "overworld"
            and sample_overworld_atmosphere(self.day_fraction).world_brightness <= 0.35
        )

    def advance_time(self, fraction: float) -> None:
        self.day_fraction = (self.day_fraction + float(fraction)) % 1.0
        self._elapsed = ATMOSPHERE_UPDATE_INTERVAL
        self._apply()

    def sleep_until_morning(self) -> bool:
        """Advance an Overworld night to six in the morning."""

        if self.world.dimension != "overworld" or not self.is_night:
            return False
        self.day_fraction = 0.25
        self._elapsed = ATMOSPHERE_UPDATE_INTERVAL
        self._apply()
        return True

    def update(self) -> None:
        dt = max(0.0, min(float(time.dt), 0.25))
        if DAY_NIGHT_ENABLED and DAY_LENGTH_SECONDS > 0.0:
            self.day_fraction = (self.day_fraction + dt / DAY_LENGTH_SECONDS) % 1.0
        self._elapsed += dt
        dimension_revision = int(getattr(self.world, "dimension_revision", 0))
        render_distance = int(
            getattr(self.world, "render_distance", RENDER_DISTANCE)
        )
        underwater = self._player_is_underwater()
        if (
            dimension_revision != self._seen_dimension_revision
            or render_distance != self._seen_render_distance
            or underwater != self._seen_underwater
        ):
            # Portal transitions and F6 changes should update the clear/fog
            # state in the same frame instead of waiting for the low-rate tick.
            self._seen_dimension_revision = dimension_revision
            self._seen_render_distance = render_distance
            self._seen_underwater = underwater
            self._elapsed = ATMOSPHERE_UPDATE_INTERVAL
        if self._elapsed < ATMOSPHERE_UPDATE_INTERVAL:
            return
        self._elapsed = 0.0
        self._apply()

    def _current_biome_name(self) -> str:
        generator = getattr(self.world, "generator", None)
        lookup = getattr(generator, "biome_name_at", None)
        player = getattr(self.world, "player", None) or getattr(
            self.mobs, "player", None
        )
        if not callable(lookup) or player is None:
            return "nether_wastes"
        try:
            return str(lookup(math.floor(float(player.x)), math.floor(float(player.z))))
        except (AttributeError, TypeError, ValueError):
            return "nether_wastes"

    def _overworld_base_sky_rgb(self) -> RGB:
        """Blend the colors of the biomes around the player."""

        generator = getattr(self.world, "generator", None)
        lookup = getattr(generator, "biome_name_at", None)
        player = getattr(self.world, "player", None) or getattr(
            self.mobs, "player", None
        )
        if not callable(lookup) or player is None:
            return OVERWORLD_SKY_COLOR

        # Five samples per axis keep this low-frequency update inexpensive while
        # still avoiding a hard color jump at a biome boundary.
        offsets = (-8, -4, 0, 4, 8)
        weights = (1, 2, 3, 2, 1)
        channels = [0.0, 0.0, 0.0]
        total_weight = 0.0
        center_x = math.floor(float(player.x))
        center_z = math.floor(float(player.z))
        try:
            for x_offset, x_weight in zip(offsets, weights):
                for z_offset, z_weight in zip(offsets, weights):
                    weight = float(x_weight * z_weight)
                    rgb = overworld_sky_rgb(
                        lookup(center_x + x_offset, center_z + z_offset)
                    )
                    for channel in range(3):
                        channels[channel] += rgb[channel] * weight
                    total_weight += weight
        except (AttributeError, TypeError, ValueError):
            return OVERWORLD_SKY_COLOR
        return tuple(
            round(channel / max(total_weight, 1.0)) for channel in channels
        )  # type: ignore[return-value]

    def _nether_base_fog_rgb(self) -> RGB:
        """Return spatially blended Nether fog at the camera position."""

        generator = getattr(self.world, "generator", None)
        lookup = getattr(generator, "biome_name_at", None)
        player = getattr(self.world, "player", None) or getattr(
            self.mobs, "player", None
        )
        if not callable(lookup) or player is None:
            return NETHER_FOG_COLORS["nether_wastes"]
        try:
            return blended_nether_fog_rgb(
                lookup,
                float(player.x),
                float(player.z),
            )
        except (AttributeError, TypeError, ValueError):
            return NETHER_FOG_COLORS["nether_wastes"]

    def _player_is_underwater(self) -> bool:
        """Return whether the camera's eye is below the local water surface."""

        if getattr(self.world, "dimension", "overworld") != "overworld":
            return False
        player = getattr(self.world, "player", None) or getattr(
            self.mobs, "player", None
        )
        get_block = getattr(self.world, "get_block", None)
        if player is None or not callable(get_block):
            return False
        try:
            eye_height = float(getattr(player, "eye_height", 1.62))
            eye_x = float(player.x)
            eye_y = float(player.y) + eye_height
            eye_z = float(player.z)
            block_y = math.floor(eye_y)
            if int(get_block(math.floor(eye_x), block_y, math.floor(eye_z))) != WATER:
                return False
            surface_query = getattr(self.world, "fluid_surface_y_at", None)
            if callable(surface_query):
                surface = surface_query(eye_x, block_y, eye_z, WATER)
                return surface is not None and eye_y < float(surface)
            return True
        except (AttributeError, TypeError, ValueError):
            return False

    @staticmethod
    def _set_scene_atmosphere(
        fog_rgb: RGB,
        fog_start: float,
        fog_end: float,
        *,
        light_rgb: RGB,
        underwater: bool,
    ) -> None:
        # Scene-level inputs are inherited by chunk entities.  The explicit
        # enable flag leaves shaders usable in isolated compile/render tools.
        scene.set_shader_input("atmosphere_fog_enabled", 1.0)
        scene.set_shader_input("atmosphere_fog_color", color.rgb32(*fog_rgb))
        scene.set_shader_input("atmosphere_fog_start", float(fog_start))
        scene.set_shader_input("atmosphere_fog_end", float(fog_end))
        scene.set_shader_input("atmosphere_light_color", color.rgb32(*light_rgb))
        scene.set_shader_input("atmosphere_underwater", float(bool(underwater)))
        scene.set_shader_input("atmosphere_underwater_fog_color", color.rgb32(14, 57, 78))

    def _set_sky_inputs(self, sample: AtmosphereSample) -> None:
        if self.sky is None:
            return
        angle = celestial_angle_radians(self.day_fraction)
        sun_direction = (0.0, math.cos(angle), -math.sin(angle))
        sun_tangent = (0.0, -math.sin(angle), -math.cos(angle))
        self.sky.set_shader_input("sky_zenith_color", color.rgb32(*sample.sky_rgb))
        self.sky.set_shader_input("sky_horizon_color", color.rgb32(*sample.fog_rgb))
        self.sky.set_shader_input("sky_sun_direction", Vec3(*sun_direction))
        self.sky.set_shader_input("sky_sun_tangent", Vec3(*sun_tangent))
        self.sky.set_shader_input("sky_star_rotation", float(angle))
        self.sky.set_shader_input("sky_star_brightness", float(sample.star_brightness))
        self.sky.set_shader_input("sky_sunrise_color", color.rgba32(*sample.sunrise_rgba))

    def _show_end_sky(self) -> None:
        if self.sky is None:
            return
        if self._end_sky_shader is None:
            self._end_sky_shader = create_end_sky_shader()
        if self._sky_dimension != "end":
            self.sky.shader = self._end_sky_shader
            self._sky_dimension = "end"
        self.sky.enabled = True

    def _show_overworld_sky(self) -> None:
        if self.sky is None:
            return
        if self._sky_dimension != "overworld":
            self.sky.texture = self._overworld_sky_texture
            self.sky.shader = self._overworld_sky_shader
            self._sky_dimension = "overworld"
        self.sky.enabled = True

    def _apply(self) -> None:
        self._seen_dimension_revision = int(
            getattr(self.world, "dimension_revision", 0)
        )
        self._seen_render_distance = int(
            getattr(self.world, "render_distance", RENDER_DISTANCE)
        )
        self._seen_underwater = self._player_is_underwater()
        if self.world.dimension == "nether":
            biome_name = self._current_biome_name()
            self._last_nether_biome = normalize_biome_name(biome_name)
            fog_rgb = self._nether_base_fog_rgb()
            window.color = color.rgb32(*fog_rgb)
            if self.sky is not None:
                self.sky.enabled = False
            render_distance = float(
                getattr(self.world, "render_distance", RENDER_DISTANCE)
            )
            fog_start, fog_end = nether_fog_distances(render_distance)
            self._set_scene_atmosphere(
                fog_rgb,
                fog_start,
                fog_end,
                light_rgb=NETHER_AMBIENT_COLOR,
                underwater=False,
            )
            brightness = 0.72
            daylight_active = False
        elif self.world.dimension == "end":
            window.color = color.rgb32(*END_FOG_COLOR)
            self._show_end_sky()
            render_distance = float(
                getattr(self.world, "render_distance", RENDER_DISTANCE)
            )
            fog_start, fog_end = end_fog_distances(render_distance)
            self._set_scene_atmosphere(
                END_FOG_COLOR,
                fog_start,
                fog_end,
                light_rgb=END_AMBIENT_COLOR,
                underwater=False,
            )
            brightness = END_WORLD_BRIGHTNESS
            daylight_active = False
        else:
            sample = sample_overworld_atmosphere(
                self.day_fraction,
                self._overworld_base_sky_rgb(),
            )
            window.color = color.rgb32(*sample.fog_rgb)
            if self.sky is not None:
                self._show_overworld_sky()
                self._set_sky_inputs(sample)
            render_distance = float(
                getattr(self.world, "render_distance", RENDER_DISTANCE)
            )
            fog_end = max(16.0, (render_distance + 0.5) * CHUNK_SIZE_X)
            self._set_scene_atmosphere(
                sample.fog_rgb,
                fog_end * OVERWORLD_FOG_START_RATIO,
                fog_end,
                light_rgb=sample.light_rgb,
                underwater=self._seen_underwater,
            )
            brightness = sample.world_brightness
            daylight_active = monsters_burn_in_daylight(self.day_fraction)

        self.world.set_world_brightness(brightness)
        self.mobs.set_world_brightness(min(1.10, brightness + 0.06))
        set_daylight_state = getattr(self.mobs, "set_daylight_state", None)
        if callable(set_daylight_state):
            set_daylight_state(daylight_active)
