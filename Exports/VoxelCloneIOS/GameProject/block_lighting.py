"""Deterministic block-light discovery and renderer-ready snapshots.

This module deliberately has no Ursina or Panda3D dependency.  The world may
use :func:`collect_chunk_light_sources` while preparing a mesh, then hand the
result from :func:`build_chunk_light_snapshot` to any renderer.  The fixed,
zero-padded uniform mapping is also convenient for GLSL versions where uniform
array indexing is unreliable.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
import math
from types import MappingProxyType
from typing import Final

from block_types import END_GATEWAY, END_PORTAL, END_ROD, END_ROD_HORIZONTAL, FIRE, LAVA
from settings import CHUNK_HEIGHT, CHUNK_SIZE_X, CHUNK_SIZE_Z
from world_objects import (
    BlockLightSource,
    BlockLightSpec,
    DEFAULT_BLOCK_LIGHT_SPECS,
    block_light_source,
    select_block_light_sources,
    smooth_block_light_attenuation,
)


BlockGetter = Callable[[int, int, int], int]
WorldPosition = tuple[float, float, float]
RGB = tuple[float, float, float]
Vec4 = tuple[float, float, float, float]

MAX_SHADER_BLOCK_LIGHTS: Final[int] = 8
MAX_LIGHT_SCAN_RADIUS: Final[int] = 32
LAVA_LIGHT_SPEC: Final[BlockLightSpec] = BlockLightSpec(
    "lava",
    15,
    (1.0, 0.34, 0.10),
)
FIRE_LIGHT_SPEC: Final[BlockLightSpec] = BlockLightSpec(
    "fire",
    15,
    (1.0, 0.52, 0.18),
)
END_ROD_LIGHT_SPEC: Final[BlockLightSpec] = BlockLightSpec(
    "end_rod", 14, (0.95, 0.93, 1.0),
)
END_PORTAL_LIGHT_SPEC: Final[BlockLightSpec] = BlockLightSpec(
    "end_portal", 15, (0.68, 0.40, 1.0),
)
END_GATEWAY_LIGHT_SPEC: Final[BlockLightSpec] = BlockLightSpec(
    "end_gateway", 15, (0.68, 0.40, 1.0),
)

# Do not mutate world_objects.DEFAULT_BLOCK_LIGHT_SPECS: tests, generation, and
# callers that intentionally want only placed fixtures must retain that exact
# registry. Runtime lighting additionally includes fluids, fire and End fixtures.
RUNTIME_BLOCK_LIGHT_SPECS: Final[Mapping[int, BlockLightSpec]] = MappingProxyType(
    {**DEFAULT_BLOCK_LIGHT_SPECS, LAVA: LAVA_LIGHT_SPEC, FIRE: FIRE_LIGHT_SPEC,
     END_ROD: END_ROD_LIGHT_SPEC, END_ROD_HORIZONTAL: END_ROD_LIGHT_SPEC,
     END_PORTAL: END_PORTAL_LIGHT_SPEC,
     END_GATEWAY: END_GATEWAY_LIGHT_SPEC}
)


def _finite_position(value: WorldPosition, *, name: str) -> WorldPosition:
    if len(value) != 3:
        raise ValueError(f"{name} must contain exactly three coordinates")
    result = tuple(float(channel) for channel in value)
    if not all(math.isfinite(channel) for channel in result):
        raise ValueError(f"{name} coordinates must be finite")
    return result  # type: ignore[return-value]


def _positive_extent(value: int, *, name: str) -> int:
    extent = int(value)
    if extent <= 0:
        raise ValueError(f"{name} must be positive")
    return extent


def _source_limit(max_sources: int) -> int:
    """Clamp a requested source count to the renderer's fixed safe capacity."""

    return min(MAX_SHADER_BLOCK_LIGHTS, max(0, int(max_sources)))


def _scan_radius(
    scan_radius: int | None,
    specs: Mapping[int, BlockLightSpec],
) -> int:
    if scan_radius is None:
        requested = max((math.ceil(spec.radius) for spec in specs.values()), default=0)
    else:
        requested = max(0, int(scan_radius))
    return min(MAX_LIGHT_SCAN_RADIUS, requested)


def _distance_squared_to_box(
    point: WorldPosition,
    minimum: WorldPosition,
    maximum: WorldPosition,
) -> float:
    distance_squared = 0.0
    for coordinate, low, high in zip(point, minimum, maximum, strict=True):
        delta = low - coordinate if coordinate < low else coordinate - high if coordinate > high else 0.0
        distance_squared += delta * delta
    return distance_squared


def _source_reaches_box(
    source: BlockLightSource,
    minimum: WorldPosition,
    maximum: WorldPosition,
) -> bool:
    return _distance_squared_to_box(source.position, minimum, maximum) <= (
        source.spec.radius * source.spec.radius
    )


def select_chunk_light_sources(
    sources: Iterable[BlockLightSource],
    chunk_x: int,
    chunk_z: int,
    *,
    max_sources: int = MAX_SHADER_BLOCK_LIGHTS,
    chunk_size_x: int = CHUNK_SIZE_X,
    chunk_size_z: int = CHUNK_SIZE_Z,
    world_height: int = CHUNK_HEIGHT,
) -> tuple[BlockLightSource, ...]:
    """Select emitters for the target chunk, independent of player position.

    A chunk renderer owns one uniform snapshot for all of its fragments.  The
    useful ranking is therefore proximity to that chunk's volume, not proximity
    to the player (which may be looking at the chunk from somewhere else).  A
    source that cannot reach the chunk is rejected first.  Reaching sources are
    ordered by distance to the chunk AABB, then by distance to its centre and
    finally by cell for deterministic ties.
    """

    size_x = _positive_extent(chunk_size_x, name="chunk_size_x")
    size_z = _positive_extent(chunk_size_z, name="chunk_size_z")
    height = _positive_extent(world_height, name="world_height")
    limit = _source_limit(max_sources)
    if limit == 0:
        return ()

    origin_x = int(chunk_x) * size_x
    origin_z = int(chunk_z) * size_z
    minimum: WorldPosition = (float(origin_x), 0.0, float(origin_z))
    maximum: WorldPosition = (
        float(origin_x + size_x),
        float(height),
        float(origin_z + size_z),
    )
    centre: WorldPosition = (
        origin_x + size_x * 0.5,
        height * 0.5,
        origin_z + size_z * 0.5,
    )
    ranked: list[
        tuple[float, float, tuple[int, int, int], BlockLightSource]
    ] = []
    seen: set[tuple[int, int, int]] = set()
    for source in sources:
        if source.cell in seen or not _source_reaches_box(source, minimum, maximum):
            continue
        seen.add(source.cell)
        box_distance = _distance_squared_to_box(source.position, minimum, maximum)
        centre_distance = sum(
            (source.position[index] - centre[index]) ** 2 for index in range(3)
        )
        ranked.append((box_distance, centre_distance, source.cell, source))
    ranked.sort(key=lambda item: (item[0], item[1], item[2]))
    return tuple(item[3] for item in ranked[:limit])


def select_point_light_sources(
    sources: Iterable[BlockLightSource],
    position: WorldPosition,
    *,
    max_sources: int = MAX_SHADER_BLOCK_LIGHTS,
) -> tuple[BlockLightSource, ...]:
    """Select cached emitters whose light reaches one moving world position.

    Rank the complete sparse source list before applying the shader limit. A
    chunk renderer's already limited selection can omit a nearby room torch
    in favor of lights elsewhere in that chunk's volume.
    """

    point = _finite_position(position, name="position")
    limit = _source_limit(max_sources)
    if limit == 0:
        return ()
    ranked: list[tuple[float, tuple[int, int, int], BlockLightSource]] = []
    seen: set[tuple[int, int, int]] = set()
    for source in sources:
        if source.cell in seen:
            continue
        seen.add(source.cell)
        distance_squared = sum(
            (source.position[index] - point[index]) ** 2 for index in range(3)
        )
        if distance_squared <= source.spec.radius * source.spec.radius:
            ranked.append((distance_squared, source.cell, source))
    ranked.sort(key=lambda item: (item[0], item[1]))
    return tuple(item[2] for item in ranked[:limit])


def collect_chunk_light_sources(
    get_block: BlockGetter,
    chunk_x: int,
    chunk_z: int,
    *,
    observer: WorldPosition | None = None,
    max_sources: int = MAX_SHADER_BLOCK_LIGHTS,
    scan_radius: int | None = None,
    chunk_size_x: int = CHUNK_SIZE_X,
    chunk_size_z: int = CHUNK_SIZE_Z,
    world_height: int = CHUNK_HEIGHT,
    specs: Mapping[int, BlockLightSpec] = RUNTIME_BLOCK_LIGHT_SPECS,
) -> tuple[BlockLightSource, ...]:
    """Discover the nearest relevant emitters in and around one chunk.

    The scan is finite: it covers the chunk footprint expanded by at most
    :data:`MAX_LIGHT_SCAN_RADIUS`, and exactly ``0 <= y < world_height``.
    Outside emitters are retained only when their radial light can reach the
    chunk's bounding box.  Selection is delegated to the shared deterministic
    distance/cell ordering in :mod:`world_objects`.

    ``observer`` should normally be the player position.  If absent, the chunk
    centre is used.  Supplying more than eight requested sources is harmless;
    it is capped to the shader capacity.
    """

    if not callable(get_block):
        raise TypeError("get_block must be callable")
    size_x = _positive_extent(chunk_size_x, name="chunk_size_x")
    size_z = _positive_extent(chunk_size_z, name="chunk_size_z")
    height = _positive_extent(world_height, name="world_height")
    limit = _source_limit(max_sources)
    if limit == 0 or not specs:
        return ()

    cx = int(chunk_x)
    cz = int(chunk_z)
    origin_x = cx * size_x
    origin_z = cz * size_z
    radius = _scan_radius(scan_radius, specs)
    minimum = (float(origin_x), 0.0, float(origin_z))
    maximum = (float(origin_x + size_x), float(height), float(origin_z + size_z))
    if observer is None:
        selection_point = (
            origin_x + size_x * 0.5,
            height * 0.5,
            origin_z + size_z * 0.5,
        )
    else:
        selection_point = _finite_position(observer, name="observer")

    candidates: list[tuple[tuple[int, int, int], int]] = []
    # Stable x/z/y traversal means even side-effect-free instrumentation sees
    # repeatable access order; source selection has its own explicit sort too.
    for x in range(origin_x - radius, origin_x + size_x + radius):
        for z in range(origin_z - radius, origin_z + size_z + radius):
            for y in range(height):
                block_id = int(get_block(x, y, z))
                source = block_light_source((x, y, z), block_id, specs)
                if source is not None and _source_reaches_box(source, minimum, maximum):
                    candidates.append((source.cell, source.block_id))

    return select_block_light_sources(
        candidates,
        selection_point,
        max_sources=limit,
        specs=specs,
    )


def collect_player_light_sources(
    get_block: BlockGetter,
    observer: WorldPosition,
    *,
    max_sources: int = MAX_SHADER_BLOCK_LIGHTS,
    scan_radius: int | None = None,
    world_height: int = CHUNK_HEIGHT,
    specs: Mapping[int, BlockLightSpec] = RUNTIME_BLOCK_LIGHT_SPECS,
) -> tuple[BlockLightSource, ...]:
    """Discover emitters whose radial light reaches a player/world position."""

    if not callable(get_block):
        raise TypeError("get_block must be callable")
    position = _finite_position(observer, name="observer")
    height = _positive_extent(world_height, name="world_height")
    limit = _source_limit(max_sources)
    if limit == 0 or not specs:
        return ()
    radius = _scan_radius(scan_radius, specs)
    centre_x, centre_y, centre_z = position
    minimum_x = math.floor(centre_x) - radius
    maximum_x = math.floor(centre_x) + radius
    minimum_y = max(0, math.floor(centre_y) - radius)
    maximum_y = min(height - 1, math.floor(centre_y) + radius)
    minimum_z = math.floor(centre_z) - radius
    maximum_z = math.floor(centre_z) + radius

    candidates: list[tuple[tuple[int, int, int], int]] = []
    for x in range(minimum_x, maximum_x + 1):
        for z in range(minimum_z, maximum_z + 1):
            for y in range(minimum_y, maximum_y + 1):
                block_id = int(get_block(x, y, z))
                source = block_light_source((x, y, z), block_id, specs)
                if source is None:
                    continue
                distance_squared = sum(
                    (source.position[index] - position[index]) ** 2 for index in range(3)
                )
                if distance_squared <= source.spec.radius * source.spec.radius:
                    candidates.append((source.cell, source.block_id))

    return select_block_light_sources(
        candidates,
        position,
        max_sources=limit,
        specs=specs,
    )


@dataclass(frozen=True, slots=True)
class ShaderBlockLight:
    """One block emitter expressed in the owning chunk's local coordinates."""

    source: BlockLightSource
    local_position: WorldPosition

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "local_position",
            _finite_position(self.local_position, name="local_position"),
        )

    @property
    def position_radius(self) -> Vec4:
        x, y, z = self.local_position
        return x, y, z, self.source.spec.radius

    @property
    def color_strength(self) -> Vec4:
        red, green, blue = self.source.spec.color
        return red, green, blue, self.source.spec.level / 15.0


def to_chunk_local_light(
    source: BlockLightSource,
    chunk_x: int,
    chunk_z: int,
    *,
    chunk_size_x: int = CHUNK_SIZE_X,
    chunk_size_z: int = CHUNK_SIZE_Z,
) -> ShaderBlockLight:
    """Translate a world-space source for a chunk-local vertex shader."""

    size_x = _positive_extent(chunk_size_x, name="chunk_size_x")
    size_z = _positive_extent(chunk_size_z, name="chunk_size_z")
    origin_x = int(chunk_x) * size_x
    origin_z = int(chunk_z) * size_z
    world_x, world_y, world_z = source.position
    return ShaderBlockLight(
        source,
        (world_x - origin_x, world_y, world_z - origin_z),
    )


@dataclass(frozen=True, slots=True)
class ChunkLightSnapshot:
    """Immutable, bounded shader-light state for one rendered chunk."""

    chunk_x: int
    chunk_z: int
    lights: tuple[ShaderBlockLight, ...]
    capacity: int = MAX_SHADER_BLOCK_LIGHTS

    def __post_init__(self) -> None:
        bounded_capacity = _source_limit(self.capacity)
        if bounded_capacity != int(self.capacity):
            raise ValueError(
                f"capacity must be in 0..{MAX_SHADER_BLOCK_LIGHTS}"
            )
        if len(self.lights) > bounded_capacity:
            raise ValueError("snapshot contains more lights than its capacity")
        object.__setattr__(self, "chunk_x", int(self.chunk_x))
        object.__setattr__(self, "chunk_z", int(self.chunk_z))
        object.__setattr__(self, "lights", tuple(self.lights))
        object.__setattr__(self, "capacity", bounded_capacity)

    @property
    def count(self) -> int:
        return len(self.lights)

    @property
    def sources(self) -> tuple[BlockLightSource, ...]:
        return tuple(light.source for light in self.lights)

    def shader_uniforms(self, *, prefix: str = "block_light") -> dict[str, float | Vec4]:
        """Return count plus fixed, zero-padded unrolled GLSL uniform values."""

        if not prefix or not prefix.replace("_", "a").isalnum():
            raise ValueError("uniform prefix must be a non-empty identifier")
        uniforms: dict[str, float | Vec4] = {f"{prefix}_count": float(self.count)}
        empty: Vec4 = (0.0, 0.0, 0.0, 0.0)
        for index in range(self.capacity):
            if index < self.count:
                light = self.lights[index]
                position_radius = light.position_radius
                color_strength = light.color_strength
            else:
                position_radius = empty
                color_strength = empty
            uniforms[f"{prefix}_position_radius_{index}"] = position_radius
            uniforms[f"{prefix}_color_strength_{index}"] = color_strength
        return uniforms


def build_chunk_light_snapshot(
    sources: Iterable[BlockLightSource],
    chunk_x: int,
    chunk_z: int,
    *,
    capacity: int = MAX_SHADER_BLOCK_LIGHTS,
    chunk_size_x: int = CHUNK_SIZE_X,
    chunk_size_z: int = CHUNK_SIZE_Z,
) -> ChunkLightSnapshot:
    """Convert an already ordered source sequence to one bounded snapshot."""

    bounded_capacity = _source_limit(capacity)
    if bounded_capacity != int(capacity):
        raise ValueError(f"capacity must be in 0..{MAX_SHADER_BLOCK_LIGHTS}")
    selected = tuple(sources)[:bounded_capacity]
    lights = tuple(
        to_chunk_local_light(
            source,
            chunk_x,
            chunk_z,
            chunk_size_x=chunk_size_x,
            chunk_size_z=chunk_size_z,
        )
        for source in selected
    )
    return ChunkLightSnapshot(int(chunk_x), int(chunk_z), lights, bounded_capacity)


def snapshot_chunk_lights(
    get_block: BlockGetter,
    chunk_x: int,
    chunk_z: int,
    **kwargs: object,
) -> ChunkLightSnapshot:
    """Collect and convert lights using the common keyword configuration.

    This convenience function accepts the same keyword arguments as
    :func:`collect_chunk_light_sources`.  ``max_sources`` becomes the snapshot
    capacity, so shader payloads remain fully bounded.
    """

    max_sources = _source_limit(int(kwargs.get("max_sources", MAX_SHADER_BLOCK_LIGHTS)))
    collection_kwargs = dict(kwargs)
    collection_kwargs["max_sources"] = max_sources
    sources = collect_chunk_light_sources(
        get_block,
        chunk_x,
        chunk_z,
        **collection_kwargs,  # type: ignore[arg-type]
    )
    return build_chunk_light_snapshot(
        sources,
        chunk_x,
        chunk_z,
        capacity=max_sources,
        chunk_size_x=int(kwargs.get("chunk_size_x", CHUNK_SIZE_X)),
        chunk_size_z=int(kwargs.get("chunk_size_z", CHUNK_SIZE_Z)),
    )


def reference_light_contribution(
    point: WorldPosition,
    source: BlockLightSource,
) -> RGB:
    """CPU reference for one shader emitter at a world-space point."""

    target = _finite_position(point, name="point")
    distance = math.sqrt(
        sum((target[index] - source.position[index]) ** 2 for index in range(3))
    )
    strength = (
        source.spec.level
        / 15.0
        * smooth_block_light_attenuation(distance, source.spec.radius)
    )
    return tuple(channel * strength for channel in source.spec.color)  # type: ignore[return-value]


def reference_snapshot_rgb(
    local_point: WorldPosition,
    snapshot: ChunkLightSnapshot,
    *,
    ambient_brightness: float = 0.0,
) -> RGB:
    """CPU reference for strongest-channel local light plus ambient headroom."""

    local = _finite_position(local_point, name="local_point")
    raw_ambient = float(ambient_brightness)
    if not math.isfinite(raw_ambient):
        raise ValueError("ambient_brightness must be finite")
    ambient = max(0.0, min(1.0, raw_ambient))
    strongest = [0.0, 0.0, 0.0]
    for light in snapshot.lights:
        distance = math.sqrt(
            sum((local[index] - light.local_position[index]) ** 2 for index in range(3))
        )
        strength = (
            light.source.spec.level
            / 15.0
            * smooth_block_light_attenuation(distance, light.source.spec.radius)
        )
        for channel in range(3):
            strongest[channel] = max(
                strongest[channel],
                light.source.spec.color[channel] * strength,
            )
    return tuple(
        ambient + (1.0 - ambient) * value for value in strongest
    )  # type: ignore[return-value]


__all__ = (
    "ChunkLightSnapshot",
    "LAVA_LIGHT_SPEC",
    "FIRE_LIGHT_SPEC",
    "END_ROD_LIGHT_SPEC",
    "END_PORTAL_LIGHT_SPEC",
    "END_GATEWAY_LIGHT_SPEC",
    "MAX_LIGHT_SCAN_RADIUS",
    "MAX_SHADER_BLOCK_LIGHTS",
    "RUNTIME_BLOCK_LIGHT_SPECS",
    "ShaderBlockLight",
    "build_chunk_light_snapshot",
    "collect_chunk_light_sources",
    "collect_player_light_sources",
    "reference_light_contribution",
    "reference_snapshot_rgb",
    "select_chunk_light_sources",
    "select_point_light_sources",
    "snapshot_chunk_lights",
    "to_chunk_local_light",
)
