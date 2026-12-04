"""Deterministic biome terrain, ores, vegetation and cross-chunk villages.

Every feature is derived only from the world seed and integer world
coordinates.  A chunk can therefore build its own slice of trees and complete
villages without coordinating mutable state with neighbouring chunks.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import IntEnum
from functools import lru_cache
from statistics import median
from typing import Generator, Mapping

from block_types import (
    AIR,
    BED,
    BEDROCK,
    BLACK_WOOL,
    BLUE_WOOL,
    BOOKSHELF,
    BRICK,
    CACTUS,
    CHEST,
    CLAY,
    COAL_ORE,
    COBBLESTONE,
    COBBLESTONE_SLAB,
    COBBLESTONE_STAIRS,
    COBBLESTONE_STAIRS_TOP,
    COBBLESTONE_WALL,
    COBBLESTONE_WALL_END,
    CRAFTING_TABLE,
    DARK_LEAVES,
    DARK_LOG,
    DARK_PLANKS,
    DIAMOND_ORE,
    DIRT,
    EMERALD_ORE,
    FARMLAND,
    FURNACE,
    GLASS,
    GLASS_PANE,
    GLOWSTONE,
    GOLD_ORE,
    GRASS,
    GRAVEL,
    GREEN_WOOL,
    HAY_BALE,
    IRON_ORE,
    JACK_O_LANTERN,
    LAMP_BLOCK,
    LAVA,
    LEAVES,
    LOG,
    MOSSY_COBBLE,
    MOSSY_STONE_BRICKS,
    NETHERRACK,
    NETHER_BRICKS,
    OBSIDIAN,
    OAK_DOOR,
    OAK_DOOR_TOP,
    OAK_FENCE_END,
    OAK_FENCE_POST,
    OAK_FENCE_STRAIGHT,
    OAK_LOG_HORIZONTAL,
    OAK_STAIRS,
    OAK_STAIRS_OUTER_LEFT,
    OAK_STAIRS_OUTER_RIGHT,
    OAK_STAIRS_TOP,
    PACKED_MUD,
    PATH,
    PLANKS,
    PUMPKIN,
    RED_WOOL,
    SAND,
    SANDSTONE,
    SANDSTONE_BRICKS,
    SNOW,
    SOUL_SAND,
    SMOOTH_STONE_SLAB,
    SPRUCE_LEAVES,
    SPRUCE_LOG,
    SPRUCE_PLANKS,
    STONE,
    STONE_BRICKS,
    TERRACOTTA,
    WATER,
    VILLAGE_LADDER,
    VILLAGE_BREWING_STAND,
    VILLAGE_GRINDSTONE,
    VILLAGE_IRON_BARS,
    VILLAGE_LECTERN,
    VILLAGE_PRESSURE_PLATE,
    VILLAGE_TORCH,
    VILLAGE_WALL_TORCH,
    VILLAGE_WHITE_BED,
    VILLAGE_WHITE_BED_HEAD,
    VILLAGE_YELLOW_BED,
    VILLAGE_YELLOW_BED_HEAD,
    WOOL,
)
from chunk import Chunk, local_index
from settings import (
    BASE_HEIGHT,
    BIOME_DETAIL_SCALE,
    BIOME_SCALE,
    CACTUS_CHANCE,
    CAVES_ENABLED,
    CAVE_DETAIL_THRESHOLD,
    CAVE_MIN_Y,
    CAVE_SCALE,
    CAVE_SPAWN_CLEAR_RADIUS,
    CAVE_SURFACE_MARGIN,
    CAVE_THRESHOLD,
    CAVE_Y_SCALE,
    CHUNK_HEIGHT,
    LEGACY_TERRAIN_HEIGHT,
    CHUNK_SIZE_X,
    CHUNK_SIZE_Z,
    DESERT_THRESHOLD,
    DIRT_DEPTH,
    FOREST_THRESHOLD,
    GENERATE_BEDROCK,
    HEIGHT_CACHE_SIZE,
    NATURAL_SURFACE_ROTATION,
    NOISE_FREQUENCY,
    NOISE_LACUNARITY,
    NOISE_OCTAVES,
    NOISE_PERSISTENCE,
    ORE_COAL_CHANCE,
    ORE_DIAMOND_CHANCE,
    ORE_GOLD_CHANCE,
    ORE_IRON_CHANCE,
    PUMPKIN_CHANCE,
    SAND_LEVEL,
    SNOW_THRESHOLD,
    TAIGA_HUMIDITY_THRESHOLD,
    TERRAIN_AMPLITUDE,
    TREE_CACHE_SIZE,
    TREE_CANOPY_RADIUS,
    TREE_CHANCE,
    TREE_MAX_HEIGHT,
    TREE_MAX_SLOPE,
    TREE_MIN_HEIGHT,
    TREE_SPAWN_CLEAR_RADIUS,
    RUINED_PORTAL_CACHE_SIZE,
    RUINED_PORTAL_CHANCE,
    RUINED_PORTAL_GRID_SIZE,
    RUINED_PORTAL_RADIUS,
    RUINED_PORTAL_STARTER_CENTER,
    RUINED_PORTALS_ENABLED,
    VILLAGE_CACHE_SIZE,
    VILLAGE_CHANCE,
    VILLAGE_GRID_SIZE,
    VILLAGE_MAX_SLOPE,
    VILLAGE_PATH_HALF_WIDTH,
    VILLAGE_RADIUS,
    VILLAGE_STARTER_CENTER,
    VILLAGES_ENABLED,
    WORLD_SEED,
)
from village_templates import (
    VILLAGE_TEMPLATES,
    VILLAGE_TEMPLATE_ROTATIONS,
)
from mineshafts import (
    MINESHAFT_CHANCE,
    MINESHAFT_GRID_SIZE,
    MINESHAFT_MAX_RADIUS,
    MINESHAFT_SURFACE_COVER,
    MineshaftChestInfo,
    MineshaftPlan,
    mineshaft_layout,
)
from strongholds import (
    STRONGHOLD_GRID_SIZE, STRONGHOLD_MAX_RADIUS, STRONGHOLD_SURFACE_COVER,
    StrongholdChestInfo, StrongholdPlan, stronghold_layout,
)
from rivers import (
    RIVER_BANK_WIDTH, RIVER_GRID_STEP, RIVER_HALF_WIDTH_MAX,
    RIVER_LANE_OFFSET, RIVER_LANE_SPACING, RIVER_MAX_OFFSET,
    RIVER_ROUTE_OVERSHOOT, RIVER_SEGMENT_LENGTH, build_river_route,
)

_MASK_64 = (1 << 64) - 1
EditValue = tuple[int, int]  # block ID, yaw rotation
EditMapping = Mapping[tuple[int, int, int], EditValue]


class Biome(IntEnum):
    PLAINS = 0
    FOREST = 1
    TAIGA = 2
    DESERT = 3
    SNOWY = 4
    DARK_FOREST = 5
    BADLANDS = 6
    OCEAN = 7
    # Append-only: biome values can be persisted by external tooling and the
    # established 0..7 IDs therefore keep their original meaning.
    MEADOW = 8


BIOME_NAMES: dict[Biome, str] = {
    Biome.PLAINS: "Plains",
    Biome.FOREST: "Forest",
    Biome.TAIGA: "Taiga",
    Biome.DESERT: "Desert",
    Biome.SNOWY: "Snowy Plains",
    Biome.DARK_FOREST: "Dark Forest",
    Biome.BADLANDS: "Badlands",
    Biome.OCEAN: "Ocean",
    Biome.MEADOW: "Meadow",
}


# Vanilla uses a low-frequency continentalness field to separate inland terrain
# from oceans.  This compact generator mirrors that idea with its own seed so
# an ocean is a broad, coherent biome instead of isolated flooded depressions.
# A value below the threshold covers roughly eight percent of the default
# world's sampled area; the coast band eases ordinary terrain down toward sea
# level before the biome changes to OCEAN.
_OCEAN_SCALE = BIOME_SCALE * 0.42
_OCEAN_THRESHOLD = -0.25
_OCEAN_COAST_START = -0.16
# The compact world has sea level at y=17 and bedrock at y=0.  A seven-block
# basin made every ocean read as a shallow pond.  Fourteen blocks lets the
# deepest ocean floor settle at y=2, leaving a Minecraft-like full water
# column while preserving one stone layer above indestructible bedrock.
_OCEAN_MAX_DEPTH = 14
# A separate broad field keeps meadows in contiguous highland patches instead
# of sprinkling isolated grass columns through Plains.  Temperature and
# humidity still gate the field below, matching Minecraft's temperate meadows.
_MEADOW_SCALE = BIOME_SCALE * 0.72
# Keep the biome uncommon like Vanilla's mountain meadows.  For the default
# seed this also leaves every column of the guaranteed starter village in its
# established biome, so adding Meadows cannot reshape that saved-world fixture.
_MEADOW_THRESHOLD = 0.30
# At most one isolated emerald attempt in 512 chunks (0.1953125%). Only
# highland stone accepts it; caves, other ores and later structures can reject
# the candidate, making the actual density lower. Never walk or expand veins.
EMERALD_ORE_CHUNK_CHANCE = 1.0 / 512.0
EMERALD_ORE_MIN_Y = 5
EMERALD_ORE_MAX_Y = 32
EMERALD_ORE_HILL_HEIGHT = BASE_HEIGHT + 8
_STARTER_CONTINENT_RADIUS = VILLAGE_RADIUS + 16
# Keep the whole starter village on ordinary land, then ease the artificial
# continental lift out on both sides of the former hard boundary.  Centering
# the transition on ``_STARTER_CONTINENT_RADIUS`` preserves the intended size
# of the protected start without moving its old one-cell seam farther out.
_STARTER_CONTINENT_BLEND_WIDTH = 16
_STARTER_CONTINENT_INNER_RADIUS = (
    _STARTER_CONTINENT_RADIUS - _STARTER_CONTINENT_BLEND_WIDTH
)
_STARTER_CONTINENT_OUTER_RADIUS = (
    _STARTER_CONTINENT_RADIUS + _STARTER_CONTINENT_BLEND_WIDTH
)

# One candidate per large world-coordinate cell keeps lava pools occasional,
# with identical terrain on both hardware profiles and across chunk borders.
# The complete basin is at most thirteen blocks wide, including its stone rim.
_LAVA_LAKE_GRID_SIZE = 64
_LAVA_LAKE_CHANCE = 0.30
_LAVA_LAKE_MAX_RADIUS = 6
_LAVA_LAKE_SPAWN_CLEAR_RADIUS = 24


@dataclass(frozen=True, slots=True)
class LavaLakePlan:
    """A small surface pool with a level lava surface and a sealed stone basin."""

    center_x: int
    center_z: int
    lava_y: int
    radius_x: int
    radius_z: int
    seed: int


@dataclass(frozen=True, slots=True)
class TreeInfo:
    surface_y: int
    trunk_height: int
    kind: str = "oak"


@dataclass(frozen=True, slots=True)
class VillagePlan:
    center_x: int
    center_z: int
    base_y: int
    biome: Biome
    seed: int
    starter: bool = False

    @property
    def style(self) -> str:
        if self.biome == Biome.DESERT:
            return "desert"
        if self.biome in (Biome.TAIGA, Biome.SNOWY):
            return "spruce"
        if self.biome == Biome.DARK_FOREST:
            return "dark"
        if self.biome == Biome.BADLANDS:
            return "badlands"
        return "oak"


@dataclass(frozen=True, slots=True)
class VillageChestInfo:
    """Identity of one chest placed by deterministic village generation."""

    position: tuple[int, int, int]
    kind: str
    seed: int


@dataclass(frozen=True, slots=True)
class _VillageBuildingLayout:
    center_x: int
    center_z: int
    base_y: int
    yaw: int
    kind: str
    half_width: int
    half_depth: int
    wall_height: int
    seed: int

    @property
    def chest_position(self) -> tuple[int, int, int] | None:
        offset = _VILLAGE_CHEST_OFFSETS.get(self.kind)
        if offset is None:
            return None
        dx, dz = TerrainGenerator._rotate(offset[0], offset[1], self.yaw)
        return self.center_x + dx, self.base_y + 1, self.center_z + dz


@dataclass(frozen=True, slots=True)
class RuinedPortalPlan:
    """Deterministic cross-chunk ruined portal and loot-chest layout."""

    center_x: int
    center_z: int
    base_y: int
    yaw: int
    seed: int
    starter: bool = False

    def rotate(self, dx: int, dz: int) -> tuple[int, int]:
        if self.yaw & 1:
            return -dz, dx
        return dx, dz

    @property
    def chest_position(self) -> tuple[int, int, int]:
        dx, dz = self.rotate(4, 2)
        return self.center_x + dx, self.base_y + 1, self.center_z + dz


# Anchors are (x, z, yaw, kind).  The roads branch to these points.
_VILLAGE_BUILDINGS: tuple[tuple[int, int, int, str], ...] = (
    (-12, -14, 0, "house"),
    (12, -14, 0, "smithy"),
    (-15, 4, 1, "house"),
    (15, 5, 3, "library"),
    (-10, 17, 2, "house"),
    (11, 18, 2, "house"),
    (0, -23, 0, "tower"),
)
_FARM_ANCHOR = (-23, 18)
_MARKET_ANCHOR = (23, -19)

_VILLAGE_TEMPLATES = VILLAGE_TEMPLATES
_VILLAGE_TEMPLATE_ROTATIONS = VILLAGE_TEMPLATE_ROTATIONS

_VILLAGE_HOUSE_TEMPLATE_BY_ANCHOR: dict[tuple[int, int], str] = {
    (-12, -14): "house",
    (-15, 4): "house_2",
    (-10, 17): "house_3",
    (11, 18): "house_4",
}

# Chest positions use the same local coordinates as the building loot lookup.
_VILLAGE_CHEST_OFFSETS: dict[str, tuple[int, int]] = {
    "smithy": (-1, -2),
}


def splitmix64(value: int) -> int:
    value = (value + 0x9E3779B97F4A7C15) & _MASK_64
    value = ((value ^ (value >> 30)) * 0xBF58476D1CE4E5B9) & _MASK_64
    value = ((value ^ (value >> 27)) * 0x94D049BB133111EB) & _MASK_64
    return (value ^ (value >> 31)) & _MASK_64


def coordinate_hash(seed: int, x: int, z: int, salt: int = 0) -> int:
    value = seed & _MASK_64
    value ^= (int(x) * 0xD6E8FEB86659FD93) & _MASK_64
    value ^= (int(z) * 0xA5A3564E27F8862D) & _MASK_64
    value ^= (int(salt) * 0x9E3779B185EBCA87) & _MASK_64
    return splitmix64(value)


def coordinate_hash3(seed: int, x: int, y: int, z: int, salt: int = 0) -> int:
    value = coordinate_hash(seed, x, z, salt)
    value ^= (int(y) * 0x94D049BB133111EB) & _MASK_64
    return splitmix64(value)


def coordinate_random(seed: int, x: int, z: int, salt: int = 0) -> float:
    return ((coordinate_hash(seed, x, z, salt) >> 11) & ((1 << 53) - 1)) / float(1 << 53)


def coordinate_random3(seed: int, x: int, y: int, z: int, salt: int = 0) -> float:
    return ((coordinate_hash3(seed, x, y, z, salt) >> 11) & ((1 << 53) - 1)) / float(1 << 53)


class PerlinNoise2D:
    _GRADIENTS = (
        (1.0, 0.0), (-1.0, 0.0), (0.0, 1.0), (0.0, -1.0),
        (0.70710678118, 0.70710678118), (-0.70710678118, 0.70710678118),
        (0.70710678118, -0.70710678118), (-0.70710678118, -0.70710678118),
    )

    def __init__(self, seed: int) -> None:
        values = list(range(256))
        state = int(seed) & _MASK_64
        for index in range(255, 0, -1):
            state = splitmix64(state + index)
            swap_index = state % (index + 1)
            values[index], values[swap_index] = values[swap_index], values[index]
        self._permutation = values + values

    def noise(self, x: float, z: float) -> float:
        x0 = math.floor(x)
        z0 = math.floor(z)
        local_x = x - x0
        local_z = z - z0
        xi = x0 & 255
        zi = z0 & 255
        p = self._permutation
        aa = p[p[xi] + zi]
        ab = p[p[xi] + zi + 1]
        ba = p[p[xi + 1] + zi]
        bb = p[p[xi + 1] + zi + 1]
        u = local_x * local_x * local_x * (local_x * (local_x * 6.0 - 15.0) + 10.0)
        v = local_z * local_z * local_z * (local_z * (local_z * 6.0 - 15.0) + 10.0)
        gradients = self._GRADIENTS
        aa_x, aa_z = gradients[aa & 7]
        ba_x, ba_z = gradients[ba & 7]
        ab_x, ab_z = gradients[ab & 7]
        bb_x, bb_z = gradients[bb & 7]
        dot_aa = aa_x * local_x + aa_z * local_z
        dot_ba = ba_x * (local_x - 1.0) + ba_z * local_z
        dot_ab = ab_x * local_x + ab_z * (local_z - 1.0)
        dot_bb = bb_x * (local_x - 1.0) + bb_z * (local_z - 1.0)
        lower = dot_aa + u * (dot_ba - dot_aa)
        upper = dot_ab + u * (dot_bb - dot_ab)
        return lower + v * (upper - lower)


class TerrainGenerator:
    def __init__(self, seed: int = WORLD_SEED) -> None:
        self.seed = int(seed)
        self.noise = PerlinNoise2D(self.seed)
        self.biome_noise = PerlinNoise2D(self.seed ^ 0xB10B1E)
        self.humidity_noise = PerlinNoise2D(self.seed ^ 0xA11CE)
        self.detail_noise = PerlinNoise2D(self.seed ^ 0xD37A11)
        self.continentalness_noise = PerlinNoise2D(self.seed ^ 0x0CEA5EED)
        self.meadow_noise = PerlinNoise2D(self.seed ^ 0x4D34D0)
        self.river_noise = PerlinNoise2D(self.seed ^ 0x5249564552)

    def fractal_noise(self, world_x: int, world_z: int) -> float:
        frequency = NOISE_FREQUENCY
        amplitude = 1.0
        total = 0.0
        weight = 0.0
        for _ in range(NOISE_OCTAVES):
            total += self.noise.noise(world_x * frequency, world_z * frequency) * amplitude
            weight += amplitude
            amplitude *= NOISE_PERSISTENCE
            frequency *= NOISE_LACUNARITY
        return total / weight if weight else 0.0

    @staticmethod
    def _starter_continent_blend(world_x: int, world_z: int) -> float:
        """Return the smooth radial strength of the starter land guarantee."""

        center_x, center_z = VILLAGE_STARTER_CENTER
        dx = int(world_x) - center_x
        dz = int(world_z) - center_z
        distance = math.hypot(dx, dz)
        if distance <= _STARTER_CONTINENT_INNER_RADIUS:
            return 1.0
        if distance >= _STARTER_CONTINENT_OUTER_RADIUS:
            return 0.0
        blend = (
            (_STARTER_CONTINENT_OUTER_RADIUS - distance)
            / (_STARTER_CONTINENT_OUTER_RADIUS - _STARTER_CONTINENT_INNER_RADIUS)
        )
        return blend * blend * (3.0 - 2.0 * blend)

    @lru_cache(maxsize=HEIGHT_CACHE_SIZE)
    def continentalness_at(self, world_x: int, world_z: int) -> float:
        """Return the broad land/ocean field at an integer world column."""

        x, z = int(world_x), int(world_z)
        return self.continentalness_noise.noise(
            x * _OCEAN_SCALE + 317.4,
            z * _OCEAN_SCALE - 91.8,
        )

    def _effective_continentalness(self, world_x: int, world_z: int) -> float:
        """Blend low continentalness toward a safe starter-land value.

        The previous boolean exclusion made an ocean column switch directly
        to full-height land at the protected radius.  Raising the same broad
        field used by biome selection and coastal shaping lets the existing
        coast band lower terrain continuously before it becomes ocean.
        """

        continentalness = self.continentalness_at(world_x, world_z)
        if continentalness >= _OCEAN_COAST_START:
            return continentalness
        blend = self._starter_continent_blend(world_x, world_z)
        return continentalness + (_OCEAN_COAST_START - continentalness) * blend

    @lru_cache(maxsize=HEIGHT_CACHE_SIZE)
    def biome_at(self, world_x: int, world_z: int) -> Biome:
        x, z = int(world_x), int(world_z)
        if self._effective_continentalness(x, z) < _OCEAN_THRESHOLD:
            return Biome.OCEAN
        temperature = self.biome_noise.noise(x * BIOME_SCALE + 41.7, z * BIOME_SCALE - 88.1)
        humidity = self.humidity_noise.noise(x * BIOME_SCALE - 133.2, z * BIOME_SCALE + 19.4)
        detail = self.detail_noise.noise(x * BIOME_DETAIL_SCALE + 9.0, z * BIOME_DETAIL_SCALE - 15.0)
        if temperature <= DESERT_THRESHOLD:
            return Biome.SNOWY
        if temperature >= SNOW_THRESHOLD and humidity < TAIGA_HUMIDITY_THRESHOLD:
            return Biome.DESERT
        if temperature > 0.18 and humidity < -0.30 and detail > 0.05:
            return Biome.BADLANDS
        if humidity > 0.34:
            return Biome.DARK_FOREST
        if humidity > FOREST_THRESHOLD:
            return Biome.FOREST
        if temperature < -0.05:
            return Biome.TAIGA
        meadowness = self.meadow_noise.noise(
            x * _MEADOW_SCALE + 227.3,
            z * _MEADOW_SCALE - 164.9,
        )
        if humidity >= -0.12 and temperature <= 0.34 and meadowness > _MEADOW_THRESHOLD:
            return Biome.MEADOW
        return Biome.PLAINS

    def biome_name_at(self, world_x: int, world_z: int) -> str:
        return BIOME_NAMES[self.biome_at(int(world_x), int(world_z))]

    @lru_cache(maxsize=HEIGHT_CACHE_SIZE)
    def surface_height(self, world_x: int, world_z: int) -> int:
        """Final ground height, with local river valleys cut into old terrain."""

        x, z = int(world_x), int(world_z)
        base = self._base_surface_height(x, z)
        distance = self.river_distance_at(x, z)
        if distance is None or self.biome_at(x, z) == Biome.OCEAN:
            return base
        width = self.river_half_width_at(x, z)
        if distance <= width:
            # Three blocks deep at the center, one along the shallow margins.
            depth = 1.0 + 2.0 * (1.0 - (distance / width) ** 2)
            return min(base, SAND_LEVEL - max(1, int(round(depth))))
        t = min(1.0, (distance - width) / RIVER_BANK_WIDTH)
        blend = t * t * (3.0 - 2.0 * t)
        return min(base, int(round(SAND_LEVEL + (base - SAND_LEVEL) * blend)))

    @lru_cache(maxsize=HEIGHT_CACHE_SIZE)
    def _base_surface_height(self, world_x: int, world_z: int) -> int:
        """Established terrain used by feature planning, before river carving.

        Village/portal/lake/mine locations and loot identities must not depend
        on rivers which in turn route around those same protected features.
        """

        x, z = int(world_x), int(world_z)
        noise_value = self.fractal_noise(x, z)
        biome = self.biome_at(x, z)
        detail = self.detail_noise.noise(x * 0.026, z * 0.026)
        amplitude = TERRAIN_AMPLITUDE
        offset = 0.0
        if biome == Biome.DESERT:
            amplitude *= 0.48
            offset = -1.0
        elif biome == Biome.SNOWY:
            amplitude *= 0.76
            offset = 2.0
        elif biome == Biome.TAIGA:
            amplitude *= 0.86
            offset = 1.0
        elif biome == Biome.DARK_FOREST:
            amplitude *= 0.70
            offset = 1.0
        elif biome == Biome.BADLANDS:
            amplitude *= 1.10
            offset = 3.0 + max(0.0, detail) * 4.0
        elif biome == Biome.MEADOW:
            # Meadows occupy broad, softly rolling uplands: visibly higher
            # than Plains, but smooth enough for uninterrupted running and
            # deterministic village slope checks.
            amplitude *= 0.82
            offset = 2.0 + max(0.0, detail) * 0.5
        elif biome == Biome.OCEAN:
            # The first ocean column starts just below sea level and becomes
            # gradually deeper as continentalness falls.  Detail keeps the
            # seabed natural without ever lifting it out of the water.
            depth_factor = min(
                1.0,
                max(
                    0.0,
                    (_OCEAN_THRESHOLD - self._effective_continentalness(x, z))
                    / 0.18,
                ),
            )
            ocean_floor = (
                SAND_LEVEL
                - 1.0
                - depth_factor * _OCEAN_MAX_DEPTH
                + detail * 1.35
            )
            return max(2, min(SAND_LEVEL - 1, int(round(ocean_floor))))
        height = BASE_HEIGHT + offset + noise_value * amplitude + detail * 1.7

        # Lower the land-side coast continuously.  The ocean floor itself is
        # handled above; this band prevents a wall of full-height terrain at
        # the exact biome boundary.
        continentalness = self._effective_continentalness(x, z)
        if continentalness < _OCEAN_COAST_START:
            blend = (
                (_OCEAN_COAST_START - continentalness)
                / (_OCEAN_COAST_START - _OCEAN_THRESHOLD)
            )
            blend = min(1.0, max(0.0, blend))
            blend = blend * blend * (3.0 - 2.0 * blend)
            height = height * (1.0 - blend) + (SAND_LEVEL + 1.0) * blend
        height = round(height)
        return max(2, min(LEGACY_TERRAIN_HEIGHT - 12, int(height)))

    def cave_value(self, world_x: int, y: int, world_z: int) -> float:
        x = float(world_x)
        z = float(world_z)
        yf = float(y)
        main = self.noise.noise(x * CAVE_SCALE + yf * CAVE_Y_SCALE * 0.53, z * CAVE_SCALE - yf * CAVE_Y_SCALE * 0.47)
        cross = self.noise.noise(x * CAVE_SCALE * 0.63 - yf * CAVE_Y_SCALE * 0.31, z * CAVE_SCALE * 0.63 + yf * CAVE_Y_SCALE * 0.59)
        return 0.72 * main + 0.28 * cross

    def is_cave(self, world_x: int, y: int, world_z: int, surface: int) -> bool:
        if not CAVES_ENABLED or y <= CAVE_MIN_Y or y >= surface - CAVE_SURFACE_MARGIN:
            return False
        if abs(world_x) <= CAVE_SPAWN_CLEAR_RADIUS and abs(world_z) <= CAVE_SPAWN_CLEAR_RADIUS:
            return False
        return self._is_cave_field(world_x, y, world_z)

    def _is_cave_field(self, world_x: int, y: int, world_z: int) -> bool:
        value = self.cave_value(world_x, y, world_z)
        if value < CAVE_THRESHOLD:
            return False
        detail = self.noise.noise(world_x * CAVE_SCALE * 1.91 + y * 0.077, world_z * CAVE_SCALE * 1.91 - y * 0.083)
        return detail > CAVE_DETAIL_THRESHOLD or value > CAVE_THRESHOLD + 0.18

    def _ore_for(self, world_x: int, y: int, world_z: int) -> int:
        """Return an ore block for a stone cell, or STONE.

        A coarse-cell decision plus a local hash creates small clusters without a
        3-D noise dependency or mutable vein walker.
        """
        if y <= 3:
            return STONE
        cell_x, cell_y, cell_z = world_x // 2, y // 2, world_z // 2
        local = coordinate_random3(self.seed, world_x, y, world_z, 0x0A0E)
        if y <= 9:
            field = coordinate_random3(self.seed, cell_x, cell_y, cell_z, 0xD1A)
            if field < ORE_DIAMOND_CHANCE * 14 and local < 0.72:
                return DIAMOND_ORE
        if y <= 18:
            field = coordinate_random3(self.seed, cell_x, cell_y, cell_z, 0x601D)
            if field < ORE_GOLD_CHANCE * 11 and local < 0.74:
                return GOLD_ORE
        if y <= 34:
            field = coordinate_random3(self.seed, cell_x, cell_y, cell_z, 0x1A0F)
            if field < ORE_IRON_CHANCE * 7 and local < 0.70:
                return IRON_ORE
        if y <= 46:
            field = coordinate_random3(self.seed, cell_x, cell_y, cell_z, 0xC0A1)
            if field < ORE_COAL_CHANCE * 5 and local < 0.72:
                return COAL_ORE
        return STONE

    def _emerald_ore_candidate(self, chunk_x: int, chunk_z: int) -> tuple[int, int, int] | None:
        """One seed-stable highland candidate; existing non-stone always wins."""

        cx, cz = int(chunk_x), int(chunk_z)
        if coordinate_random(self.seed, cx, cz, 0xE0A1D) >= EMERALD_ORE_CHUNK_CHANCE:
            return None
        # A one-block border keeps deposits in adjacent chunks isolated too.
        x = cx * CHUNK_SIZE_X + 1 + coordinate_hash(self.seed, cx, cz, 0xE0A1E) % (CHUNK_SIZE_X - 2)
        z = cz * CHUNK_SIZE_Z + 1 + coordinate_hash(self.seed, cx, cz, 0xE0A1F) % (CHUNK_SIZE_Z - 2)
        biome = self.biome_at(x, z)
        if biome in (Biome.DESERT, Biome.BADLANDS, Biome.OCEAN):
            return None
        surface = self.surface_height(x, z)
        if biome != Biome.MEADOW and surface < EMERALD_ORE_HILL_HEIGHT:
            return None
        maximum_y = min(
            EMERALD_ORE_MAX_Y,
            surface - DIRT_DEPTH - 1,
            self._base_surface_height(x, z) - CAVE_SURFACE_MARGIN - 1,
        )
        if maximum_y < EMERALD_ORE_MIN_Y:
            return None
        y = EMERALD_ORE_MIN_Y + coordinate_hash(self.seed, cx, cz, 0xE0A20) % (maximum_y - EMERALD_ORE_MIN_Y + 1)
        return int(x), int(y), int(z)

    # ------------------------------------------------------------------
    # Rivers
    # ------------------------------------------------------------------
    def river_preferred_x(self, lane: int, world_z: float) -> float:
        """Slow seed-derived meanders are the route's preferred valley line."""

        return (int(lane) * RIVER_LANE_SPACING + RIVER_LANE_OFFSET
                + 48.0 * self.river_noise.noise(lane * 13.7 + 91.3, world_z * 0.008)
                + 24.0 * self.river_noise.noise(lane * 7.1 - 55.4, world_z * 0.021))

    @lru_cache(maxsize=256)
    def _river_obstacles(
        self, min_x: int, max_x: int, min_z: int, max_z: int
    ) -> tuple[tuple[int, int, float], ...]:
        # Include the entire carve shoulder and a grid/smoothing margin in
        # routing clearance.  No post-carve mask is needed to dam a river at a
        # village edge: the complete watercourse and banks go around it.
        clearance = math.ceil(RIVER_HALF_WIDTH_MAX + RIVER_BANK_WIDTH) + 2
        padding = VILLAGE_RADIUS + clearance + 8
        bounds = (min_x - padding, max_x + padding, min_z - padding, max_z + padding)
        obstacles: set[tuple[int, int, float]] = {(0, 0, float(24 + clearance))}
        for plan in self.village_plans_in_bounds(*bounds):
            obstacles.add((plan.center_x, plan.center_z, float(VILLAGE_RADIUS + 4 + clearance)))
        for plan in self.ruined_portal_plans_in_bounds(*bounds):
            obstacles.add((plan.center_x, plan.center_z, float(RUINED_PORTAL_RADIUS + 2 + clearance)))
        for plan in self.lava_lake_plans_in_bounds(*bounds):
            obstacles.add((plan.center_x, plan.center_z, float(_LAVA_LAKE_MAX_RADIUS + 2 + clearance)))
        for plan in self.mineshaft_plans_in_bounds(*bounds):
            # Deep mines can safely pass below a river's solid bed.  Only a
            # gallery reaching the lowest bed level needs a surface detour.
            if plan.floor_y + 4 >= SAND_LEVEL - 3:
                obstacles.add((plan.center_x, plan.center_z, float(MINESHAFT_MAX_RADIUS + 2 + clearance)))
        return tuple(sorted(
            (x, z, radius) for x, z, radius in obstacles
            if min_x - radius <= x <= max_x + radius and min_z - radius <= z <= max_z + radius
        ))

    @lru_cache(maxsize=1024)
    def river_anchor(self, lane: int, boundary: int) -> tuple[int, int] | None:
        """One shared, protected endpoint for both adjacent route segments."""

        z = int(boundary) * RIVER_SEGMENT_LENGTH
        desired_x = self.river_preferred_x(lane, z)
        center_x = int(round(desired_x / RIVER_GRID_STEP)) * RIVER_GRID_STEP
        reach_z = RIVER_SEGMENT_LENGTH // 2
        obstacles = self._river_obstacles(
            center_x - RIVER_MAX_OFFSET, center_x + RIVER_MAX_OFFSET,
            z - reach_z, z + reach_z,
        )
        # A point between overlapping protection circles can be outside every
        # circle but trapped in a closed pocket.  Select the shared anchor only
        # from a free component that crosses the entire local N/S window.
        # The one-block guard also clears straight eight-block grid edges.
        free = {
            (x, zz)
            for x in range(center_x - RIVER_MAX_OFFSET, center_x + RIVER_MAX_OFFSET + 1, RIVER_GRID_STEP)
            for zz in range(z - reach_z, z + reach_z + 1, RIVER_GRID_STEP)
            if not any((x - ox) ** 2 + (zz - oz) ** 2 <= (radius + 1) ** 2
                       for ox, oz, radius in obstacles)
        }
        through = set()
        while free:
            first = min(free)
            component, pending = {first}, [first]
            free.remove(first)
            while pending:
                x, zz = pending.pop()
                for neighbor in ((x - RIVER_GRID_STEP, zz), (x + RIVER_GRID_STEP, zz),
                                 (x, zz - RIVER_GRID_STEP), (x, zz + RIVER_GRID_STEP)):
                    if neighbor in free:
                        free.remove(neighbor)
                        component.add(neighbor)
                        pending.append(neighbor)
            if (any(zz == z - reach_z for _, zz in component)
                    and any(zz == z + reach_z for _, zz in component)):
                through.update(component)
        candidates = []
        for offset in range(-RIVER_MAX_OFFSET, RIVER_MAX_OFFSET + 1, RIVER_GRID_STEP):
            x = center_x + offset
            if (x, z) not in through:
                continue
            if any((x - ox) ** 2 + (z - oz) ** 2 <= (radius + RIVER_GRID_STEP) ** 2
                   for ox, oz, radius in obstacles):
                continue
            # Favor lower terrain without moving a route just for a one-block
            # height change.  Ties are resolved from coordinates, never order.
            cost = abs(x - desired_x) + max(0, self._base_surface_height(x, z) - SAND_LEVEL) * 0.5
            candidates.append((cost, x))
        if not candidates:
            return None
        return min(candidates)[1], z

    @lru_cache(maxsize=256)
    def river_route(self, lane: int, segment: int) -> tuple[tuple[float, float], ...]:
        """Build a bounded smooth route, independent of chunk loading order."""

        start, end = self.river_anchor(lane, segment), self.river_anchor(lane, segment + 1)
        if start is None or end is None:
            return ()
        baseline = lane * RIVER_LANE_SPACING + RIVER_LANE_OFFSET
        extent = RIVER_MAX_OFFSET + 80
        obstacles = self._river_obstacles(baseline - extent, baseline + extent,
                                         start[1] - RIVER_ROUTE_OVERSHOOT,
                                         end[1] + RIVER_ROUTE_OVERSHOOT)
        route = build_river_route(
            start, end, obstacles, self._base_surface_height,
            lambda z: self.river_preferred_x(lane, z), seed=self.seed,
        )
        return () if route is None else route

    @lru_cache(maxsize=1024)
    def _river_segments_for_chunk(self, chunk_x: int, chunk_z: int) -> tuple[tuple[float, float, float, float], ...]:
        ox, oz = chunk_x * CHUNK_SIZE_X, chunk_z * CHUNK_SIZE_Z
        bank = math.ceil(RIVER_HALF_WIDTH_MAX + RIVER_BANK_WIDTH)
        reach = RIVER_MAX_OFFSET + 80 + bank
        lane_min = math.ceil((ox - reach - RIVER_LANE_OFFSET) / RIVER_LANE_SPACING)
        lane_max = math.floor((ox + CHUNK_SIZE_X - 1 + reach - RIVER_LANE_OFFSET) / RIVER_LANE_SPACING)
        result = []
        for lane in range(lane_min, lane_max + 1):
            for segment in range((oz - bank - RIVER_ROUTE_OVERSHOOT) // RIVER_SEGMENT_LENGTH,
                                 (oz + CHUNK_SIZE_Z - 1 + bank + RIVER_ROUTE_OVERSHOOT) // RIVER_SEGMENT_LENGTH + 1):
                route = self.river_route(lane, segment)
                for (ax, az), (bx, bz) in zip(route, route[1:]):
                    if (max(ax, bx) + bank >= ox and min(ax, bx) - bank <= ox + CHUNK_SIZE_X - 1
                            and max(az, bz) + bank >= oz and min(az, bz) - bank <= oz + CHUNK_SIZE_Z - 1):
                        result.append((ax, az, bx, bz))
        return tuple(result)

    def river_half_width_at(self, world_x: int, world_z: int) -> float:
        return 4.5 + self.river_noise.noise(world_x * 0.024 + 23.4, world_z * 0.024 - 16.5)

    @lru_cache(maxsize=HEIGHT_CACHE_SIZE)
    def river_distance_at(self, world_x: int, world_z: int) -> float | None:
        x, z = int(world_x), int(world_z)
        limit = RIVER_HALF_WIDTH_MAX + RIVER_BANK_WIDTH
        closest = limit * limit
        for ax, az, bx, bz in self._river_segments_for_chunk(x // CHUNK_SIZE_X, z // CHUNK_SIZE_Z):
            dx, dz = bx - ax, bz - az
            length_sq = dx * dx + dz * dz
            t = max(0.0, min(1.0, ((x - ax) * dx + (z - az) * dz) / length_sq)) if length_sq else 0.0
            distance_sq = (x - ax - t * dx) ** 2 + (z - az - t * dz) ** 2
            closest = min(closest, distance_sq)
        return math.sqrt(closest) if closest < limit * limit else None

    def is_river(self, world_x: int, world_z: int) -> bool:
        """True for an inland channel water column, excluding ocean water."""

        distance = self.river_distance_at(world_x, world_z)
        return (distance is not None and distance <= self.river_half_width_at(world_x, world_z)
                and self.biome_at(world_x, world_z) != Biome.OCEAN)

    # ------------------------------------------------------------------
    # Villages
    # ------------------------------------------------------------------
    def _starter_plan(self) -> VillagePlan:
        x, z = VILLAGE_STARTER_CENTER
        heights = [
            self._base_surface_height(x + dx, z + dz)
            for dx, dz in ((0, 0), (-12, 0), (12, 0), (0, -12), (0, 12))
        ]
        return VillagePlan(x, z, int(median(heights)) + 1, self.biome_at(x, z), self.seed ^ 0x57A27, True)

    @lru_cache(maxsize=VILLAGE_CACHE_SIZE)
    def village_plan_for_cell(self, cell_x: int, cell_z: int) -> VillagePlan | None:
        if not VILLAGES_ENABLED:
            return None
        cx, cz = int(cell_x), int(cell_z)
        if coordinate_random(self.seed, cx, cz, 0x711A6E) >= VILLAGE_CHANCE:
            return None
        jitter = VILLAGE_GRID_SIZE // 4
        center_x = cx * VILLAGE_GRID_SIZE + VILLAGE_GRID_SIZE // 2
        center_z = cz * VILLAGE_GRID_SIZE + VILLAGE_GRID_SIZE // 2
        center_x += int(coordinate_hash(self.seed, cx, cz, 0xA11) % (jitter * 2 + 1)) - jitter
        center_z += int(coordinate_hash(self.seed, cx, cz, 0xB22) % (jitter * 2 + 1)) - jitter
        starter_x, starter_z = VILLAGE_STARTER_CENTER
        if (center_x - starter_x) ** 2 + (center_z - starter_z) ** 2 < (VILLAGE_RADIUS * 2) ** 2:
            return None
        samples = [
            self._base_surface_height(center_x + dx, center_z + dz)
            for dx, dz in (
                (0, 0), (-18, 0), (18, 0), (0, -18), (0, 18),
                (-14, -14), (14, -14), (-14, 14), (14, 14),
            )
        ]
        if max(samples) - min(samples) > VILLAGE_MAX_SLOPE:
            return None
        biome = self.biome_at(center_x, center_z)
        # Deep forests are still valid, but oceans and wet shoreline cells are
        # not.  This keeps the existing village grid/count rules unchanged
        # while preventing a plan from being accepted on the new seabed biome.
        if biome == Biome.OCEAN or min(samples) <= SAND_LEVEL:
            return None
        return VillagePlan(
            center_x,
            center_z,
            int(median(samples)) + 1,
            biome,
            coordinate_hash(self.seed, cx, cz, 0xC33),
            False,
        )

    def village_plans_in_bounds(self, min_x: int, max_x: int, min_z: int, max_z: int) -> tuple[VillagePlan, ...]:
        if not VILLAGES_ENABLED:
            return ()
        expanded_min_x = min_x - VILLAGE_RADIUS
        expanded_max_x = max_x + VILLAGE_RADIUS
        expanded_min_z = min_z - VILLAGE_RADIUS
        expanded_max_z = max_z + VILLAGE_RADIUS
        plans: list[VillagePlan] = []
        starter = self._starter_plan()
        if expanded_min_x <= starter.center_x <= expanded_max_x and expanded_min_z <= starter.center_z <= expanded_max_z:
            plans.append(starter)
        min_cell_x = math.floor(expanded_min_x / VILLAGE_GRID_SIZE) - 1
        max_cell_x = math.floor(expanded_max_x / VILLAGE_GRID_SIZE) + 1
        min_cell_z = math.floor(expanded_min_z / VILLAGE_GRID_SIZE) - 1
        max_cell_z = math.floor(expanded_max_z / VILLAGE_GRID_SIZE) + 1
        for cell_x in range(min_cell_x, max_cell_x + 1):
            for cell_z in range(min_cell_z, max_cell_z + 1):
                plan = self.village_plan_for_cell(cell_x, cell_z)
                if plan is None:
                    continue
                if expanded_min_x <= plan.center_x <= expanded_max_x and expanded_min_z <= plan.center_z <= expanded_max_z:
                    plans.append(plan)
        plans.sort(key=lambda p: (not p.starter, p.center_x, p.center_z))
        return tuple(plans)

    def nearest_village_center(self, world_x: int, world_z: int, max_distance: int = VILLAGE_RADIUS * 2) -> tuple[int, int] | None:
        x, z = int(world_x), int(world_z)
        plans = self.village_plans_in_bounds(x - max_distance, x + max_distance, z - max_distance, z + max_distance)
        if not plans:
            return None
        best = min(plans, key=lambda p: (p.center_x - x) ** 2 + (p.center_z - z) ** 2)
        if (best.center_x - x) ** 2 + (best.center_z - z) ** 2 > max_distance * max_distance:
            return None
        return best.center_x, best.center_z

    def is_village_zone(self, world_x: int, world_z: int, padding: int = 0) -> bool:
        x, z = int(world_x), int(world_z)
        radius = VILLAGE_RADIUS + int(padding)
        plans = self.village_plans_in_bounds(x - radius, x + radius, z - radius, z + radius)
        return any((p.center_x - x) ** 2 + (p.center_z - z) ** 2 <= radius * radius for p in plans)

    @staticmethod
    def _rotate(dx: int, dz: int, yaw: int) -> tuple[int, int]:
        rotation = int(yaw) & 3
        if rotation == 1:
            return dz, -dx
        if rotation == 2:
            return -dx, -dz
        if rotation == 3:
            return -dz, dx
        return dx, dz

    @staticmethod
    def _building_dimensions(kind: str) -> tuple[int, int, int]:
        template = _VILLAGE_TEMPLATES.get(kind, _VILLAGE_TEMPLATES["house"])
        source_height = len(template)
        source_depth = len(template[0])
        source_width = len(template[0][0])
        source_center_x = (source_width - 1) // 2
        source_center_z = (source_depth - 1) // 2
        # The source's X axis becomes local Z and source Z becomes local X.
        half_width = max(source_center_z, source_depth - 1 - source_center_z)
        half_depth = max(source_center_x, source_width - 1 - source_center_x)
        return half_width, half_depth, source_height - 1

    def _building_layout(
        self,
        plan: VillagePlan,
        anchor_x: int,
        anchor_z: int,
        yaw: int,
        kind: str,
    ) -> _VillageBuildingLayout:
        """Calculate geometry once for generation and chest identification."""

        center_x = plan.center_x + int(anchor_x)
        center_z = plan.center_z + int(anchor_z)
        half_width, half_depth, wall_height = self._building_dimensions(kind)
        footprint_heights = [
            self._base_surface_height(center_x + dx, center_z + dz)
            for dx, dz in (
                (0, 0),
                (-half_width, -half_depth),
                (half_width, -half_depth),
                (-half_width, half_depth),
                (half_width, half_depth),
            )
        ]
        base_y = max(plan.base_y, int(median(footprint_heights)) + 1)
        layout_seed = coordinate_hash(
            plan.seed,
            int(anchor_x),
            int(anchor_z),
            0xC4E57 ^ (int(yaw) & 3),
        )
        return _VillageBuildingLayout(
            center_x,
            center_z,
            base_y,
            int(yaw) & 3,
            str(kind),
            half_width,
            half_depth,
            wall_height,
            layout_seed,
        )

    def village_chests_for_plan(
        self,
        plan: VillagePlan,
    ) -> tuple[VillageChestInfo, ...]:
        """Return the exact generated chest positions for one village plan."""

        chests: list[VillageChestInfo] = []
        for anchor_x, anchor_z, yaw, kind in _VILLAGE_BUILDINGS:
            layout = self._building_layout(
                plan, anchor_x, anchor_z, yaw, kind
            )
            if layout.chest_position is not None:
                chests.append(
                    VillageChestInfo(
                        layout.chest_position,
                        layout.kind,
                        layout.seed,
                    )
                )
        return tuple(chests)

    def village_chest_at(
        self,
        world_x: int,
        y: int,
        world_z: int,
    ) -> VillageChestInfo | None:
        """Identify generated village chests without matching arbitrary chests.

        This repeats only the small deterministic building-plan calculation and
        is called on interaction, not during every terrain column update.
        """

        position = int(world_x), int(y), int(world_z)
        for plan in self.village_plans_in_bounds(
            position[0], position[0], position[2], position[2]
        ):
            for chest in self.village_chests_for_plan(plan):
                if chest.position == position:
                    return chest
        return None

    def is_village_chest(self, world_x: int, y: int, world_z: int) -> bool:
        """Compatibility-friendly predicate for generated village chests."""

        return self.village_chest_at(world_x, y, world_z) is not None

    @staticmethod
    def _building_palette(style: str) -> tuple[int, int, int, int, int]:
        # foundation, wall, beam, floor, roof
        if style == "desert":
            return SANDSTONE, SANDSTONE, SANDSTONE_BRICKS, SANDSTONE, SANDSTONE
        if style == "spruce":
            return COBBLESTONE, COBBLESTONE, SPRUCE_LOG, SPRUCE_PLANKS, SPRUCE_PLANKS
        if style == "dark":
            return MOSSY_COBBLE, MOSSY_COBBLE, DARK_LOG, DARK_PLANKS, DARK_PLANKS
        if style == "badlands":
            return PACKED_MUD, TERRACOTTA, DARK_LOG, DARK_PLANKS, TERRACOTTA
        # Vanilla plains houses use cobblestone walls/courses, oak corner
        # timbers and oak-plank/stair roofs.
        return COBBLESTONE, COBBLESTONE, LOG, PLANKS, PLANKS

    @staticmethod
    def _village_template_palette(style: str) -> dict[str, int]:
        """Map the village building roles to biome-specific materials."""

        foundation, wall, beam, floor, roof = TerrainGenerator._building_palette(style)
        ground = SAND if style == "desert" else (TERRACOTTA if style == "badlands" else DIRT)
        return {
            "B": beam,
            "X": OAK_LOG_HORIZONTAL,
            "c": foundation,      # raw cobblestone; processor may mossify it
            "C": foundation,      # compatibility with occupancy-only maps
            "P": floor,
            "R": OAK_STAIRS,
            "T": OAK_STAIRS_TOP,
            "O": OAK_STAIRS_OUTER_LEFT,
            "Q": OAK_STAIRS_OUTER_RIGHT,
            "A": COBBLESTONE_STAIRS,
            "I": COBBLESTONE_STAIRS_TOP,
            "G": GLASS_PANE,
            "i": VILLAGE_IRON_BARS,
            "D": OAK_DOOR,
            "F": OAK_FENCE_POST,
            "f": OAK_FENCE_END,
            "|": OAK_FENCE_STRAIGHT,
            "v": COBBLESTONE_WALL,
            "w": COBBLESTONE_WALL_END,
            "E": VILLAGE_WHITE_BED,
            "e": VILLAGE_YELLOW_BED,
            "L": VILLAGE_TORCH,
            "=": VILLAGE_PRESSURE_PLATE,
            "l": VILLAGE_LADDER,
            "H": CHEST,
            "h": CHEST,
            "J": CRAFTING_TABLE,  # compatibility with occupancy-only maps
            "j": VILLAGE_GRINDSTONE,
            "k": VILLAGE_LECTERN,
            "q": VILLAGE_BREWING_STAND,
            "U": FURNACE,
            "K": BOOKSHELF,
            "V": LAVA,
            "S": SMOOTH_STONE_SLAB,
            "Z": COBBLESTONE_SLAB,
            "W": WOOL if style == "oak" else wall,  # white terracotta
            "d": ground,
            "p": PATH,
            "b": GRASS,
        }

    @staticmethod
    def _is_road_cell(plan: VillagePlan, world_x: int, world_z: int) -> bool:
        x = world_x - plan.center_x
        z = world_z - plan.center_z
        half = VILLAGE_PATH_HALF_WIDTH
        if abs(x) <= half and -28 <= z <= 27:
            return True
        if abs(z) <= half and -26 <= x <= 27:
            return True
        for anchor_x, anchor_z, _yaw, _kind in _VILLAGE_BUILDINGS:
            if abs(x - anchor_x) <= half and min(0, anchor_z) <= z <= max(0, anchor_z):
                return True
            if abs(z - anchor_z) <= half and min(0, anchor_x) <= x <= max(0, anchor_x):
                return True
        for anchor_x, anchor_z in (_FARM_ANCHOR, _MARKET_ANCHOR):
            if abs(x - anchor_x) <= half and min(0, anchor_z) <= z <= max(0, anchor_z):
                return True
            if abs(z - anchor_z) <= half and min(0, anchor_x) <= x <= max(0, anchor_x):
                return True
        return False

    # ------------------------------------------------------------------
    # Ruined portals
    # ------------------------------------------------------------------
    def _starter_ruined_portal(self) -> RuinedPortalPlan:
        x, z = RUINED_PORTAL_STARTER_CENTER
        samples = [
            self._base_surface_height(x + dx, z + dz)
            for dx, dz in ((0, 0), (-3, 0), (3, 0), (0, -3), (0, 3))
        ]
        return RuinedPortalPlan(
            int(x), int(z), max(samples) + 1, 0, self.seed ^ 0x504F5254414C, True
        )

    @lru_cache(maxsize=RUINED_PORTAL_CACHE_SIZE)
    def ruined_portal_plan_for_cell(
        self, cell_x: int, cell_z: int
    ) -> RuinedPortalPlan | None:
        if not RUINED_PORTALS_ENABLED:
            return None
        cx, cz = int(cell_x), int(cell_z)
        if coordinate_random(self.seed, cx, cz, 0xA117A1) >= RUINED_PORTAL_CHANCE:
            return None
        jitter = RUINED_PORTAL_GRID_SIZE // 3
        center_x = cx * RUINED_PORTAL_GRID_SIZE + RUINED_PORTAL_GRID_SIZE // 2
        center_z = cz * RUINED_PORTAL_GRID_SIZE + RUINED_PORTAL_GRID_SIZE // 2
        center_x += int(coordinate_hash(self.seed, cx, cz, 0x50A) % (2 * jitter + 1)) - jitter
        center_z += int(coordinate_hash(self.seed, cx, cz, 0x50B) % (2 * jitter + 1)) - jitter
        starter_x, starter_z = RUINED_PORTAL_STARTER_CENTER
        if (center_x - starter_x) ** 2 + (center_z - starter_z) ** 2 < (RUINED_PORTAL_RADIUS * 4) ** 2:
            return None
        # Keep procedurally scattered portals out of village centers.
        if self.is_village_zone(center_x, center_z, RUINED_PORTAL_RADIUS + 6):
            return None
        heights = [
            self._base_surface_height(center_x + dx, center_z + dz)
            for dx, dz in ((0, 0), (-3, 0), (3, 0), (0, -3), (0, 3))
        ]
        if max(heights) - min(heights) > 8:
            return None
        seed = coordinate_hash(self.seed, cx, cz, 0x504F52)
        return RuinedPortalPlan(
            center_x, center_z, max(heights) + 1, int(seed & 1), seed, False
        )

    def ruined_portal_plans_in_bounds(
        self, min_x: int, max_x: int, min_z: int, max_z: int
    ) -> tuple[RuinedPortalPlan, ...]:
        if not RUINED_PORTALS_ENABLED:
            return ()
        radius = RUINED_PORTAL_RADIUS
        plans: list[RuinedPortalPlan] = []
        starter = self._starter_ruined_portal()
        if (
            min_x - radius <= starter.center_x <= max_x + radius
            and min_z - radius <= starter.center_z <= max_z + radius
        ):
            plans.append(starter)
        cell_min_x = math.floor((min_x - radius) / RUINED_PORTAL_GRID_SIZE) - 1
        cell_max_x = math.floor((max_x + radius) / RUINED_PORTAL_GRID_SIZE) + 1
        cell_min_z = math.floor((min_z - radius) / RUINED_PORTAL_GRID_SIZE) - 1
        cell_max_z = math.floor((max_z + radius) / RUINED_PORTAL_GRID_SIZE) + 1
        for cell_x in range(cell_min_x, cell_max_x + 1):
            for cell_z in range(cell_min_z, cell_max_z + 1):
                plan = self.ruined_portal_plan_for_cell(cell_x, cell_z)
                if plan is None:
                    continue
                if (
                    min_x - radius <= plan.center_x <= max_x + radius
                    and min_z - radius <= plan.center_z <= max_z + radius
                ):
                    plans.append(plan)
        unique = {(plan.center_x, plan.center_z): plan for plan in plans}
        return tuple(sorted(unique.values(), key=lambda item: (item.center_x, item.center_z)))

    def nearest_ruined_portal_center(
        self, world_x: int, world_z: int, max_distance: int = 96
    ) -> tuple[int, int] | None:
        x, z = int(world_x), int(world_z)
        plans = self.ruined_portal_plans_in_bounds(
            x - max_distance, x + max_distance, z - max_distance, z + max_distance
        )
        if not plans:
            return None
        nearest = min(plans, key=lambda plan: (plan.center_x - x) ** 2 + (plan.center_z - z) ** 2)
        if (nearest.center_x - x) ** 2 + (nearest.center_z - z) ** 2 > max_distance * max_distance:
            return None
        return nearest.center_x, nearest.center_z

    def is_ruined_portal_chest(self, world_x: int, y: int, world_z: int) -> bool:
        x, z = int(world_x), int(world_z)
        for plan in self.ruined_portal_plans_in_bounds(x, x, z, z):
            if plan.chest_position == (x, int(y), z):
                return True
        return False

    # ------------------------------------------------------------------
    # Underground abandoned mineshafts
    # ------------------------------------------------------------------
    @lru_cache(maxsize=1024)
    def mineshaft_plan_for_cell(self, cell_x: int, cell_z: int) -> MineshaftPlan | None:
        cx, cz = int(cell_x), int(cell_z)
        if coordinate_random(self.seed, cx, cz, 0x4D494E45) >= MINESHAFT_CHANCE:
            return None
        # Each network stays inside its own cell with a solid gap to neighbors.
        margin = MINESHAFT_MAX_RADIUS + 2
        span = MINESHAFT_GRID_SIZE - 2 * margin
        x = cx * MINESHAFT_GRID_SIZE + margin + coordinate_hash(self.seed, cx, cz, 0x4D4901) % span
        z = cz * MINESHAFT_GRID_SIZE + margin + coordinate_hash(self.seed, cx, cz, 0x4D4902) % span
        if x * x + z * z < (MINESHAFT_MAX_RADIUS + 24) ** 2:
            return None
        seed = coordinate_hash(self.seed, cx, cz, 0x4D4903)
        yaw = int(seed & 3)
        provisional = MineshaftPlan(x, z, 0, yaw, seed)
        ceiling_limit = LEGACY_TERRAIN_HEIGHT - 10
        # Check EVERY occupied column, including ocean beds and branch corners.
        # The entire mine retains at least five untouched surface-cover blocks.
        for dx, dz, height in mineshaft_layout(seed).columns:
            wx, _, wz = provisional.position(dx, 0, dz)
            ceiling_limit = min(ceiling_limit, self._base_surface_height(wx, wz) - height - MINESHAFT_SURFACE_COVER)
            if ceiling_limit < 5:
                return None
        upper = min(24, ceiling_limit)
        floor_y = 5 + int((seed >> 40) % (upper - 4))
        return MineshaftPlan(x, z, floor_y, yaw, seed)

    def mineshaft_plans_in_bounds(
        self, min_x: int, max_x: int, min_z: int, max_z: int
    ) -> tuple[MineshaftPlan, ...]:
        plans = []
        radius = MINESHAFT_MAX_RADIUS
        for cx in range((min_x - radius) // MINESHAFT_GRID_SIZE,
                        (max_x + radius) // MINESHAFT_GRID_SIZE + 1):
            for cz in range((min_z - radius) // MINESHAFT_GRID_SIZE,
                            (max_z + radius) // MINESHAFT_GRID_SIZE + 1):
                plan = self.mineshaft_plan_for_cell(cx, cz)
                if plan is not None and (
                    min_x - radius <= plan.center_x <= max_x + radius
                    and min_z - radius <= plan.center_z <= max_z + radius
                ):
                    plans.append(plan)
        return tuple(plans)

    @staticmethod
    def mineshaft_chests_for_plan(plan: MineshaftPlan) -> tuple[MineshaftChestInfo, ...]:
        return tuple(
            MineshaftChestInfo(plan.position(*position), "mineshaft",
                               coordinate_hash(plan.seed, index, 0, 0x4348455354))
            for index, position in enumerate(mineshaft_layout(plan.seed).chests)
        )

    def mineshaft_chest_at(self, world_x: int, y: int, world_z: int) -> MineshaftChestInfo | None:
        x, y, z = int(world_x), int(y), int(world_z)
        # Fast reject for the frequent surface chest interaction path.
        if not 6 <= y <= 25:
            return None
        for plan in self.mineshaft_plans_in_bounds(x, x, z, z):
            for chest in self.mineshaft_chests_for_plan(plan):
                if chest.position == (x, y, z):
                    return chest
        return None

    # ------------------------------------------------------------------
    # Deep strongholds. Existing terrain, rivers and mine plans stay stable.
    # ------------------------------------------------------------------
    @lru_cache(maxsize=512)
    def stronghold_plan_for_cell(self, cell_x: int, cell_z: int) -> StrongholdPlan | None:
        cx, cz = int(cell_x), int(cell_z)
        starter = (cx, cz) == (-1, 0)
        seed = coordinate_hash(self.seed, cx, cz, 0x5354524F4E47)
        if not starter and seed % 100 >= 64:
            return None
        margin = STRONGHOLD_MAX_RADIUS + 8
        span = STRONGHOLD_GRID_SIZE - margin * 2
        target_x = -192 if starter else cx*STRONGHOLD_GRID_SIZE+margin+seed%span
        target_z = 192 if starter else cz*STRONGHOLD_GRID_SIZE+margin+(seed>>16)%span
        # A fixed order of nearby candidates finds buried land while avoiding
        # old mines and surface structures. Nothing depends on loaded chunks.
        offsets = [(0, 0)]
        for ring in range(1, 7 if starter else 4):
            for dx in range(-ring, ring+1):
                for dz in range(-ring, ring+1):
                    if max(abs(dx),abs(dz)) == ring:
                        offsets.append((dx*16,dz*16))
        layout = stronghold_layout(seed)
        floor_y = 4
        radius = STRONGHOLD_MAX_RADIUS
        for dx, dz in offsets:
            x,z = target_x+dx,target_z+dz
            if not (cx*STRONGHOLD_GRID_SIZE+margin <= x < (cx+1)*STRONGHOLD_GRID_SIZE-margin
                    and cz*STRONGHOLD_GRID_SIZE+margin <= z < (cz+1)*STRONGHOLD_GRID_SIZE-margin):
                continue
            if x*x+z*z < (radius+48)**2:
                continue
            bounds = (x-radius,x+radius,z-radius,z+radius)
            if any(math.hypot(plan.center_x-x,plan.center_z-z) < radius+VILLAGE_RADIUS+4
                   for plan in self.village_plans_in_bounds(*bounds)):
                continue
            if any(math.hypot(plan.center_x-x,plan.center_z-z) < radius+RUINED_PORTAL_RADIUS+4
                   for plan in self.ruined_portal_plans_in_bounds(*bounds)):
                continue
            if any(plan.floor_y <= floor_y+10 and
                   math.hypot(plan.center_x-x,plan.center_z-z) < radius+MINESHAFT_MAX_RADIUS+3
                   for plan in self.mineshaft_plans_in_bounds(*bounds)):
                continue
            plan = StrongholdPlan(x,z,floor_y,int(seed&3),seed,starter)
            # Roof never exceeds y12: even the lowest river bed retains its
            # original solid layer. Use uncarved heights to avoid river cycles.
            buried = True
            for local_x,local_z,height in layout.columns:
                wx,_,wz = plan.position(local_x,0,local_z)
                if self._base_surface_height(wx,wz) < floor_y+height+1+STRONGHOLD_SURFACE_COVER:
                    buried = False
                    break
            if buried:
                return plan
        return None

    def stronghold_plans_in_bounds(self, min_x: int, max_x: int, min_z: int, max_z: int) -> tuple[StrongholdPlan, ...]:
        radius = STRONGHOLD_MAX_RADIUS
        plans = []
        for cx in range((int(min_x)-radius)//STRONGHOLD_GRID_SIZE,
                        (int(max_x)+radius)//STRONGHOLD_GRID_SIZE+1):
            for cz in range((int(min_z)-radius)//STRONGHOLD_GRID_SIZE,
                            (int(max_z)+radius)//STRONGHOLD_GRID_SIZE+1):
                plan = self.stronghold_plan_for_cell(cx,cz)
                if plan and (min_x-radius <= plan.center_x <= max_x+radius
                             and min_z-radius <= plan.center_z <= max_z+radius):
                    plans.append(plan)
        return tuple(plans)

    def nearest_stronghold(self, world_x: int, world_z: int) -> StrongholdPlan | None:
        x,z = int(world_x),int(world_z)
        cell_x,cell_z = x//STRONGHOLD_GRID_SIZE,z//STRONGHOLD_GRID_SIZE
        candidates = []
        for ring in range(5):
            for cx in range(cell_x-ring,cell_x+ring+1):
                for cz in range(cell_z-ring,cell_z+ring+1):
                    if ring and max(abs(cx-cell_x),abs(cz-cell_z)) != ring:
                        continue
                    plan = self.stronghold_plan_for_cell(cx,cz)
                    if plan:
                        candidates.append(plan)
            if candidates and ring >= 1:
                best = min(candidates,key=lambda p:(p.center_x-x)**2+(p.center_z-z)**2)
                # Search another ring only when its cells could be closer.
                distance = math.hypot(best.center_x-x,best.center_z-z)
                edge = min(x-(cell_x-ring)*STRONGHOLD_GRID_SIZE,
                           (cell_x+ring+1)*STRONGHOLD_GRID_SIZE-x,
                           z-(cell_z-ring)*STRONGHOLD_GRID_SIZE,
                           (cell_z+ring+1)*STRONGHOLD_GRID_SIZE-z)
                if distance <= edge:
                    return best
        return min(candidates,key=lambda p:(p.center_x-x)**2+(p.center_z-z)**2) if candidates else None

    nextstronghold = nearest_stronghold

    def structure_spawners_in_bounds(
        self, min_x: int, max_x: int, min_z: int, max_z: int,
    ) -> tuple[dict[str, object], ...]:
        """Describe natural silverfish cages without touching saved blocks.

        Runtime consumers must verify that the loaded cell is still SPAWNER;
        removing or replacing a cage through player edits disables it.
        """

        spawners = []
        for plan in self.stronghold_plans_in_bounds(min_x, max_x, min_z, max_z):
            x, y, z = plan.spawner_position
            if min_x <= x <= max_x and min_z <= z <= max_z:
                spawners.append({
                    "position": (x, y, z),
                    "mob_type": "silverfish",
                    "seed": coordinate_hash(plan.seed, x, z, 0x51F15),
                })
        return tuple(sorted(spawners, key=lambda item: item["position"]))

    @staticmethod
    def stronghold_chests_for_plan(plan: StrongholdPlan) -> tuple[StrongholdChestInfo, ...]:
        return tuple(StrongholdChestInfo(plan.position(*position),"stronghold",
                     coordinate_hash(plan.seed,index,0,0x4348455354))
                     for index,position in enumerate(stronghold_layout(plan.seed).chests))

    def stronghold_chest_at(self, world_x: int, y: int, world_z: int) -> StrongholdChestInfo | None:
        x,y,z = int(world_x),int(y),int(world_z)
        if not 4 <= y <= 12:
            return None
        for plan in self.stronghold_plans_in_bounds(x,x,z,z):
            for chest in self.stronghold_chests_for_plan(plan):
                if chest.position == (x,y,z):
                    return chest
        return None

    def end_portal_frame_at(self, world_x: int, y: int, world_z: int) -> StrongholdPlan | None:
        position = int(world_x),int(y),int(world_z)
        for plan in self.stronghold_plans_in_bounds(position[0],position[0],position[2],position[2]):
            if any(frame == position for frame,_yaw in plan.frame_positions):
                return plan
        return None

    # ------------------------------------------------------------------
    # Surface lava lakes
    # ------------------------------------------------------------------
    @lru_cache(maxsize=2048)
    def lava_lake_plan_for_cell(self, cell_x: int, cell_z: int) -> LavaLakePlan | None:
        cx, cz = int(cell_x), int(cell_z)
        if coordinate_random(self.seed, cx, cz, 0x1A7A01) >= _LAVA_LAKE_CHANCE:
            return None
        # A margin around each grid cell keeps separate basins from touching.
        margin = _LAVA_LAKE_MAX_RADIUS + 3
        span = _LAVA_LAKE_GRID_SIZE - 2 * margin
        center_x = cx * _LAVA_LAKE_GRID_SIZE + margin + int(
            coordinate_hash(self.seed, cx, cz, 0x1A7A02) % span
        )
        center_z = cz * _LAVA_LAKE_GRID_SIZE + margin + int(
            coordinate_hash(self.seed, cx, cz, 0x1A7A03) % span
        )
        protected_radius = _LAVA_LAKE_SPAWN_CLEAR_RADIUS + _LAVA_LAKE_MAX_RADIUS
        if center_x * center_x + center_z * center_z <= protected_radius**2:
            return None
        if self.is_village_zone(center_x, center_z, _LAVA_LAKE_MAX_RADIUS + 8):
            return None
        if self.ruined_portal_plans_in_bounds(
            center_x - _LAVA_LAKE_MAX_RADIUS - 4,
            center_x + _LAVA_LAKE_MAX_RADIUS + 4,
            center_z - _LAVA_LAKE_MAX_RADIUS - 4,
            center_z + _LAVA_LAKE_MAX_RADIUS + 4,
        ):
            return None
        seed = coordinate_hash(self.seed, cx, cz, 0x1A7A04)
        radius_x = 3 + int(seed % 3)
        radius_z = 3 + int((seed >> 8) % 3)
        heights = []
        # Inspect the full possible rim, not just the centre: a coastline or
        # steep corner must not open the lake into water or leave a lava ledge.
        for dx in range(-radius_x - 1, radius_x + 2):
            for dz in range(-radius_z - 1, radius_z + 2):
                x, z = center_x + dx, center_z + dz
                height = self._base_surface_height(x, z)
                if self.biome_at(x, z) == Biome.OCEAN or height <= SAND_LEVEL + 2:
                    return None
                heights.append(height)
        if max(heights) - min(heights) > 3:
            return None
        return LavaLakePlan(center_x, center_z, min(heights) - 1, radius_x, radius_z, seed)

    def lava_lake_plans_in_bounds(
        self, min_x: int, max_x: int, min_z: int, max_z: int
    ) -> tuple[LavaLakePlan, ...]:
        """Return complete plans whose basin can touch the requested columns."""

        radius = _LAVA_LAKE_MAX_RADIUS
        plans = []
        for cell_x in range((min_x - radius) // _LAVA_LAKE_GRID_SIZE,
                            (max_x + radius) // _LAVA_LAKE_GRID_SIZE + 1):
            for cell_z in range((min_z - radius) // _LAVA_LAKE_GRID_SIZE,
                                (max_z + radius) // _LAVA_LAKE_GRID_SIZE + 1):
                plan = self.lava_lake_plan_for_cell(cell_x, cell_z)
                if plan is not None and (
                    min_x - plan.radius_x - 1 <= plan.center_x <= max_x + plan.radius_x + 1
                    and min_z - plan.radius_z - 1 <= plan.center_z <= max_z + plan.radius_z + 1
                ):
                    plans.append(plan)
        return tuple(plans)

    @staticmethod
    @lru_cache(maxsize=2048)
    def _lava_lake_columns(
        plan: LavaLakePlan,
    ) -> tuple[tuple[tuple[int, int, int], ...], frozenset[tuple[int, int]]]:
        """Pool offsets carry a one/two-block depth; the outer ring seals it."""

        pool = []
        for dx in range(-plan.radius_x, plan.radius_x + 1):
            for dz in range(-plan.radius_z, plan.radius_z + 1):
                distance = (dx / plan.radius_x) ** 2 + (dz / plan.radius_z) ** 2
                edge = 0.92 + coordinate_random(plan.seed, dx, dz, 0x1A7A05) * 0.16
                if distance <= edge:
                    pool.append((dx, dz, 2 if distance < 0.36 else 1))
        interior = {(dx, dz) for dx, dz, _depth in pool}
        rim = {
            (x + dx, z + dz)
            for x, z in interior
            for dx in (-1, 0, 1)
            for dz in (-1, 0, 1)
        } - interior
        return tuple(pool), frozenset(rim)

    def is_lava_lake_zone(self, world_x: int, world_z: int) -> bool:
        x, z = int(world_x), int(world_z)
        for plan in self.lava_lake_plans_in_bounds(x, x, z, z):
            pool, rim = self._lava_lake_columns(plan)
            offset = x - plan.center_x, z - plan.center_z
            if offset in rim or any((dx, dz) == offset for dx, dz, _depth in pool):
                return True
        return False

    # ------------------------------------------------------------------
    # Vegetation
    # ------------------------------------------------------------------
    @lru_cache(maxsize=TREE_CACHE_SIZE)
    def tree_info(self, world_x: int, world_z: int) -> TreeInfo | None:
        x, z = int(world_x), int(world_z)
        if abs(x) <= TREE_SPAWN_CLEAR_RADIUS and abs(z) <= TREE_SPAWN_CLEAR_RADIUS:
            return None
        if self.is_village_zone(x, z, TREE_CANOPY_RADIUS + 1):
            return None
        biome = self.biome_at(x, z)
        chance = TREE_CHANCE
        kind = "oak"
        if biome == Biome.PLAINS:
            chance *= 0.40
        elif biome == Biome.MEADOW:
            # Vanilla meadows are largely open, with only an occasional tree.
            chance *= 0.12
        elif biome == Biome.FOREST:
            chance *= 2.2
        elif biome == Biome.TAIGA:
            chance *= 1.75
            kind = "spruce"
        elif biome == Biome.SNOWY:
            chance *= 0.75
            kind = "spruce"
        elif biome == Biome.DARK_FOREST:
            chance *= 2.75
            kind = "dark"
        elif biome in (Biome.DESERT, Biome.BADLANDS, Biome.OCEAN):
            return None
        if coordinate_random(self.seed, x, z, 101) >= chance:
            return None
        surface = self.surface_height(x, z)
        if surface <= SAND_LEVEL + 1:
            return None
        neighbors = (
            self.surface_height(x - 1, z), self.surface_height(x + 1, z),
            self.surface_height(x, z - 1), self.surface_height(x, z + 1),
        )
        if max(abs(surface - value) for value in neighbors) > TREE_MAX_SLOPE:
            return None
        # Suppress roots inside the basin before cross-chunk crowns are built.
        if self.is_lava_lake_zone(x, z):
            return None
        span = TREE_MAX_HEIGHT - TREE_MIN_HEIGHT + 1
        trunk_height = TREE_MIN_HEIGHT + coordinate_hash(self.seed, x, z, 202) % span
        if kind == "spruce":
            trunk_height += 1
        elif kind == "dark":
            trunk_height += 2
        return TreeInfo(surface, int(trunk_height), kind)

    def cactus_height(self, world_x: int, world_z: int) -> int:
        x, z = int(world_x), int(world_z)
        if self.biome_at(x, z) not in (Biome.DESERT, Biome.BADLANDS):
            return 0
        if self.is_village_zone(x, z, 2):
            return 0
        if coordinate_random(self.seed, x, z, 0xCA7) >= CACTUS_CHANCE:
            return 0
        if self.surface_height(x, z) <= SAND_LEVEL:
            return 0
        if self.is_lava_lake_zone(x, z):
            return 0
        return 2 + int(coordinate_hash(self.seed, x, z, 0xCA8) % 3)

    # ------------------------------------------------------------------
    # Chunk generation
    # ------------------------------------------------------------------
    def generate_chunk_job(self, chunk_x: int, chunk_z: int, modifications: EditMapping | None = None) -> Generator[None, None, Chunk]:
        cx, cz = int(chunk_x), int(chunk_z)
        blocks = bytearray(CHUNK_SIZE_X * CHUNK_HEIGHT * CHUNK_SIZE_Z)
        rotations = bytearray(len(blocks))
        origin_x = cx * CHUNK_SIZE_X
        origin_z = cz * CHUNK_SIZE_Z

        def index_for(lx: int, y: int, lz: int) -> int:
            return local_index(lx, y, lz)

        # Base columns, caves and ores.
        for local_x in range(CHUNK_SIZE_X):
            world_x = origin_x + local_x
            for local_z in range(CHUNK_SIZE_Z):
                world_z = origin_z + local_z
                surface = self.surface_height(world_x, world_z)
                base_surface = self._base_surface_height(world_x, world_z)
                biome = self.biome_at(world_x, world_z)
                column_start = index_for(local_x, 0, local_z)
                if GENERATE_BEDROCK:
                    blocks[column_start] = BEDROCK

                if biome == Biome.DESERT:
                    top_block, filler, deep_filler = SAND, SAND, SANDSTONE
                elif biome == Biome.OCEAN:
                    top_block, filler, deep_filler = SAND, SAND, STONE
                elif biome == Biome.SNOWY:
                    top_block, filler, deep_filler = SNOW, DIRT, STONE
                elif biome == Biome.BADLANDS:
                    top_block, filler, deep_filler = TERRACOTTA, PACKED_MUD, TERRACOTTA
                else:
                    top_block, filler, deep_filler = GRASS, DIRT, STONE

                stone_top = max(1, surface - DIRT_DEPTH)
                for y in range(1, surface):
                    if y <= stone_top:
                        block_id = STONE
                        if self.is_cave(world_x, y, world_z, base_surface):
                            block_id = AIR
                        elif y < base_surface - CAVE_SURFACE_MARGIN:
                            block_id = self._ore_for(world_x, y, world_z)
                    else:
                        block_id = deep_filler if y == stone_top + 1 and deep_filler != STONE else filler
                    blocks[column_start + y] = block_id

                # Shores gain occasional gravel/clay bands.
                if surface <= SAND_LEVEL + 1 and biome not in (Biome.DESERT, Biome.BADLANDS):
                    shore_roll = coordinate_random(self.seed, world_x, world_z, 0x5A0E)
                    if shore_roll < 0.15:
                        top_block = GRAVEL
                    elif shore_roll < 0.23:
                        top_block = CLAY
                    else:
                        top_block = SAND
                blocks[column_start + surface] = top_block
                if top_block in (GRASS, SNOW, TERRACOTTA) and NATURAL_SURFACE_ROTATION:
                    rotations[column_start + surface] = coordinate_hash(self.seed, world_x, world_z, 303) & 3
                if surface < SAND_LEVEL:
                    for y in range(surface + 1, SAND_LEVEL + 1):
                        blocks[column_start + y] = WATER
            yield

        def in_chunk(world_x: int, world_z: int) -> tuple[int, int] | None:
            local_x = int(world_x) - origin_x
            local_z = int(world_z) - origin_z
            if 0 <= local_x < CHUNK_SIZE_X and 0 <= local_z < CHUNK_SIZE_Z:
                return local_x, local_z
            return None

        # Procedural features retain the original world extent; player edits
        # below are applied separately across the complete storage height.
        def get_piece(world_x: int, y: int, world_z: int) -> int:
            local = in_chunk(world_x, world_z)
            if local is None or not 0 <= y < LEGACY_TERRAIN_HEIGHT:
                return AIR
            return blocks[index_for(local[0], y, local[1])]

        def set_piece(world_x: int, y: int, world_z: int, block_id: int, rotation: int = 0, *, replace: bool = True) -> None:
            local = in_chunk(world_x, world_z)
            if local is None or not 0 <= int(y) < LEGACY_TERRAIN_HEIGHT:
                return
            index = index_for(local[0], int(y), local[1])
            if not replace and blocks[index] != AIR:
                return
            blocks[index] = int(block_id) & 0xFF
            rotations[index] = int(rotation) & 3

        def clear_piece(world_x: int, y: int, world_z: int) -> None:
            if y > 0:
                set_piece(world_x, y, world_z, AIR, 0)

        def prepare_foundation(world_x: int, world_z: int, floor_y: int, foundation: int, floor: int) -> None:
            terrain_y = self.surface_height(world_x, world_z)
            # Clear enough headroom even where the original terrain rises.
            for y in range(floor_y, min(LEGACY_TERRAIN_HEIGHT, max(terrain_y + 2, floor_y + 9))):
                clear_piece(world_x, y, world_z)
            support_bottom = min(terrain_y + 1, floor_y - 1)
            for y in range(max(1, support_bottom), floor_y):
                set_piece(world_x, y, world_z, foundation)
            set_piece(world_x, floor_y, world_z, floor)

        emerald = self._emerald_ore_candidate(cx, cz)
        if emerald is not None and get_piece(*emerald) == STONE:
            set_piece(*emerald, EMERALD_ORE)

        # Slice immutable underground layouts into this chunk.  Existing caves
        # remain open beside the galleries; oak decking bridges missing floors.
        for plan in self.mineshaft_plans_in_bounds(
            origin_x, origin_x + CHUNK_SIZE_X - 1,
            origin_z, origin_z + CHUNK_SIZE_Z - 1,
        ):
            layout = mineshaft_layout(plan.seed)
            for dx, dz, height in layout.columns:
                x, floor_y, z = plan.position(dx, 0, dz)
                if in_chunk(x, z) is None:
                    continue
                if get_piece(x, floor_y, z) in (AIR, WATER, LAVA):
                    set_piece(x, floor_y, z, PLANKS)
                for y in range(floor_y + 1, floor_y + height + 1):
                    clear_piece(x, y, z)
            for dx, dy, dz, block_id, yaw in layout.decorations:
                set_piece(*plan.position(dx, dy, dz), block_id, (yaw + plan.yaw) & 3)
            yield

        # Strongholds replace only their deep, prevalidated volume. Solid
        # masonry seals pre-existing cave openings around rooms and ceilings.
        for plan in self.stronghold_plans_in_bounds(
            origin_x,origin_x+CHUNK_SIZE_X-1,origin_z,origin_z+CHUNK_SIZE_Z-1,
        ):
            layout = stronghold_layout(plan.seed)
            columns = {(x,z):height for x,z,height in layout.columns}
            for (dx,dz),height in columns.items():
                x,floor_y,z = plan.position(dx,0,dz)
                set_piece(x,floor_y,z,STONE_BRICKS)
                for y in range(floor_y+1,floor_y+height+1):
                    clear_piece(x,y,z)
                set_piece(x,floor_y+height+1,z,STONE_BRICKS)
                for nx,nz in ((dx-1,dz),(dx+1,dz),(dx,dz-1),(dx,dz+1)):
                    if (nx,nz) in columns:
                        continue
                    wx,_,wz = plan.position(nx,0,nz)
                    for y in range(floor_y,floor_y+height+2):
                        set_piece(wx,y,wz,MOSSY_STONE_BRICKS if (wx+wz+y)%13==0 else STONE_BRICKS)
            for dx,dy,dz,block_id,yaw in layout.decorations:
                set_piece(*plan.position(dx,dy,dz),block_id,(yaw+plan.yaw)&3)
            yield

        # Village roads are adapted to each underlying terrain column.
        plans = self.village_plans_in_bounds(origin_x, origin_x + CHUNK_SIZE_X - 1, origin_z, origin_z + CHUNK_SIZE_Z - 1)
        for plan in plans:
            for local_x in range(CHUNK_SIZE_X):
                world_x = origin_x + local_x
                for local_z in range(CHUNK_SIZE_Z):
                    world_z = origin_z + local_z
                    if not self._is_road_cell(plan, world_x, world_z):
                        continue
                    surface = self.surface_height(world_x, world_z)
                    if surface < SAND_LEVEL:
                        continue
                    set_piece(world_x, surface, world_z, PATH)
                    for y in range(surface + 1, min(LEGACY_TERRAIN_HEIGHT, surface + 4)):
                        clear_piece(world_x, y, world_z)
            yield

            foundation, wall, beam, floor, roof = self._building_palette(plan.style)

            def place_house(anchor_x: int, anchor_z: int, yaw: int, kind: str) -> None:
                layout = self._building_layout(
                    plan, anchor_x, anchor_z, yaw, kind
                )
                center_x = layout.center_x
                center_z = layout.center_z
                base_y = layout.base_y
                template_key = (
                    _VILLAGE_HOUSE_TEMPLATE_BY_ANCHOR.get(
                        (int(anchor_x), int(anchor_z)), "house"
                    )
                    if kind == "house"
                    else kind
                )
                template = _VILLAGE_TEMPLATES.get(
                    template_key, _VILLAGE_TEMPLATES["house"]
                )
                template_rotations = _VILLAGE_TEMPLATE_ROTATIONS.get(
                    template_key, _VILLAGE_TEMPLATE_ROTATIONS["house"]
                )
                palette = self._village_template_palette(plan.style)
                source_depth = len(template[0])
                source_width = len(template[0][0])
                source_center_x = (source_width - 1) // 2
                source_center_z = (source_depth - 1) // 2

                def template_world(source_x: int, source_z: int) -> tuple[int, int]:
                    # Our building entrances face west.  Normalize west to the
                    # local +Z entrance used by the existing road anchors.
                    local_x, local_z = self._rotate(
                        source_x - source_center_x,
                        source_z - source_center_z,
                        1,
                    )
                    rx, rz = self._rotate(local_x, local_z, yaw)
                    return center_x + rx, center_z + rz

                # Fill the ground under occupied cells on sloping terrain.
                for source_z in range(source_depth):
                    for source_x in range(source_width):
                        wx, wz = template_world(source_x, source_z)
                        terrain_y = self.surface_height(wx, wz)
                        if template[0][source_z][source_x] in (" ", "."):
                            continue
                        support_bottom = min(terrain_y + 1, base_y - 1)
                        for y in range(max(1, support_bottom), base_y):
                            set_piece(wx, y, wz, foundation)

                for level, layer in enumerate(template):
                    for source_z, row in enumerate(layer):
                        for source_x, role in enumerate(row):
                            if role == ".":
                                continue
                            wx, wz = template_world(source_x, source_z)
                            target_y = base_y + level
                            if role == " ":
                                clear_piece(wx, target_y, wz)
                                continue
                            state_rotation = template_rotations[level][source_z][source_x]
                            block_id = palette[role]
                            # Doors retain their two independently textured
                            # halves.  Existing edit coordinates remain
                            # authoritative because only generated state IDs
                            # change here, never structure positions.
                            if (
                                role == "D"
                                and level > 0
                                and template[level - 1][source_z][source_x] == "D"
                            ):
                                block_id = OAK_DOOR_TOP
                            # A bed state's facing points from foot to head.
                            # The source rotation encoding is documented in
                            # village_templates.py as south/east/north/west.
                            if role in ("E", "e") and state_rotation != ".":
                                direction = (
                                    (0, 1),
                                    (1, 0),
                                    (0, -1),
                                    (-1, 0),
                                )[int(state_rotation) & 3]
                                previous_x = source_x - direction[0]
                                previous_z = source_z - direction[1]
                                is_head = (
                                    0 <= previous_x < source_width
                                    and 0 <= previous_z < source_depth
                                    and layer[previous_z][previous_x] == role
                                )
                                if is_head:
                                    block_id = (
                                        VILLAGE_WHITE_BED_HEAD
                                        if role == "E"
                                        else VILLAGE_YELLOW_BED_HEAD
                                    )
                            # Torches with a facing attach to the adjoining wall.
                            if role == "L" and state_rotation != ".":
                                block_id = VILLAGE_WALL_TORCH
                            if (
                                role == "c"
                                and foundation == COBBLESTONE
                                and coordinate_random3(
                                    plan.seed,
                                    wx,
                                    target_y,
                                    wz,
                                    0x10551F,
                                ) < 0.10
                            ):
                                block_id = MOSSY_COBBLE
                            block_yaw = (
                                (int(state_rotation) + 1 + yaw) & 3
                                if state_rotation != "."
                                else yaw
                            )
                            set_piece(
                                wx,
                                target_y,
                                wz,
                                block_id,
                                block_yaw,
                            )

                # Place the workshop chest at the position used by its loot lookup.
                chest_position = layout.chest_position
                if chest_position is not None:
                    set_piece(*chest_position, CHEST, yaw)

            for anchor_x, anchor_z, yaw, kind in _VILLAGE_BUILDINGS:
                place_house(anchor_x, anchor_z, yaw, kind)
                yield

            # Central well.
            well_y = max(plan.base_y, self.surface_height(plan.center_x, plan.center_z) + 1)
            for dx in range(-2, 3):
                for dz in range(-2, 3):
                    wx, wz = plan.center_x + dx, plan.center_z + dz
                    prepare_foundation(wx, wz, well_y, COBBLESTONE, COBBLESTONE)
                    if abs(dx) <= 1 and abs(dz) <= 1:
                        set_piece(wx, well_y, wz, WATER)
                    elif abs(dx) == 2 or abs(dz) == 2:
                        set_piece(wx, well_y + 1, wz, MOSSY_COBBLE if (dx + dz) % 3 == 0 else COBBLESTONE)
            for dx, dz in ((-2, -2), (-2, 2), (2, -2), (2, 2)):
                for y in range(well_y + 1, well_y + 5):
                    set_piece(plan.center_x + dx, y, plan.center_z + dz, LOG if plan.style == "oak" else beam)
            for dx in range(-3, 4):
                for dz in range(-3, 4):
                    set_piece(plan.center_x + dx, well_y + 5, plan.center_z + dz, roof)
            set_piece(plan.center_x, well_y + 4, plan.center_z, LAMP_BLOCK)
            yield

            # Farm with irrigation, pumpkins and hay.
            farm_x = plan.center_x + _FARM_ANCHOR[0]
            farm_z = plan.center_z + _FARM_ANCHOR[1]
            farm_y = max(plan.base_y, self.surface_height(farm_x, farm_z) + 1)
            for dx in range(-5, 6):
                for dz in range(-4, 5):
                    wx, wz = farm_x + dx, farm_z + dz
                    prepare_foundation(wx, wz, farm_y, DIRT, FARMLAND)
                    if dx == 0:
                        set_piece(wx, farm_y, wz, WATER)
                    elif abs(dx) == 5 or abs(dz) == 4:
                        set_piece(wx, farm_y + 1, wz, LOG if (dx + dz) % 2 == 0 else PLANKS)
                    elif (dx * 3 + dz * 5 + plan.seed) % 11 == 0:
                        set_piece(wx, farm_y + 1, wz, PUMPKIN)
            for y in range(farm_y + 1, farm_y + 4):
                set_piece(farm_x - 7, y, farm_z - 3, HAY_BALE)
            set_piece(farm_x - 6, farm_y + 1, farm_z - 3, HAY_BALE)
            yield

            # Market stall with striped wool canopy.
            market_x = plan.center_x + _MARKET_ANCHOR[0]
            market_z = plan.center_z + _MARKET_ANCHOR[1]
            market_y = max(plan.base_y, self.surface_height(market_x, market_z) + 1)
            for dx in range(-4, 5):
                for dz in range(-3, 4):
                    prepare_foundation(market_x + dx, market_z + dz, market_y, foundation, PLANKS if plan.style != "desert" else SANDSTONE)
            for dx, dz in ((-4, -3), (-4, 3), (4, -3), (4, 3)):
                for y in range(market_y + 1, market_y + 5):
                    set_piece(market_x + dx, y, market_z + dz, beam)
            for dx in range(-5, 6):
                for dz in range(-4, 5):
                    canopy = RED_WOOL if (dx & 1) == 0 else WOOL
                    set_piece(market_x + dx, market_y + 5, market_z + dz, canopy)
            for dx, block_id in ((-2, HAY_BALE), (0, PUMPKIN), (2, CRAFTING_TABLE)):
                set_piece(market_x + dx, market_y + 1, market_z, block_id)
            yield

            # Lamp posts around the road network.
            for offset_x, offset_z in ((-6, -2), (6, -2), (-2, 9), (2, -10), (-18, 0), (19, 0)):
                wx, wz = plan.center_x + offset_x, plan.center_z + offset_z
                base = self.surface_height(wx, wz) + 1
                for y in range(base, base + 4):
                    set_piece(wx, y, wz, beam)
                set_piece(wx, base + 4, wz, LAMP_BLOCK)
            yield

        # Trees.  Each chunk writes only the parts that land inside itself.
        radius = TREE_CANOPY_RADIUS
        min_origin_x = origin_x - radius
        max_origin_x = origin_x + CHUNK_SIZE_X - 1 + radius
        min_origin_z = origin_z - radius
        max_origin_z = origin_z + CHUNK_SIZE_Z - 1 + radius
        for tree_x in range(min_origin_x, max_origin_x + 1):
            for tree_z in range(min_origin_z, max_origin_z + 1):
                info = self.tree_info(tree_x, tree_z)
                if info is None:
                    continue
                crown_y = info.surface_y + info.trunk_height
                if info.kind == "spruce":
                    log_block, leaf_block = SPRUCE_LOG, SPRUCE_LEAVES
                    for dy in range(-3, 2):
                        layer_radius = max(1, 3 - ((dy + 3) // 2))
                        for dx in range(-layer_radius, layer_radius + 1):
                            for dz in range(-layer_radius, layer_radius + 1):
                                if abs(dx) + abs(dz) > layer_radius + 1:
                                    continue
                                set_piece(tree_x + dx, crown_y + dy, tree_z + dz, leaf_block, replace=False)
                elif info.kind == "dark":
                    log_block, leaf_block = DARK_LOG, DARK_LEAVES
                    for dy in range(-2, 3):
                        layer_radius = 3 if dy <= 0 else 2
                        for dx in range(-layer_radius, layer_radius + 1):
                            for dz in range(-layer_radius, layer_radius + 1):
                                if abs(dx) == layer_radius and abs(dz) == layer_radius and (coordinate_hash(self.seed, tree_x + dx, tree_z + dz, crown_y + dy) & 1):
                                    continue
                                set_piece(tree_x + dx, crown_y + dy, tree_z + dz, leaf_block, replace=False)
                else:
                    log_block, leaf_block = LOG, LEAVES
                    for dy in range(-2, 2):
                        layer_radius = radius if dy <= 0 else max(1, radius - 1)
                        for dx in range(-layer_radius, layer_radius + 1):
                            for dz in range(-layer_radius, layer_radius + 1):
                                if abs(dx) == layer_radius and abs(dz) == layer_radius and (coordinate_hash(self.seed, tree_x + dx, tree_z + dz, crown_y + dy) & 1):
                                    continue
                                set_piece(tree_x + dx, crown_y + dy, tree_z + dz, leaf_block, replace=False)
                for y in range(info.surface_y + 1, crown_y + 1):
                    set_piece(tree_x, y, tree_z, log_block)
            yield

        # Cacti and occasional pumpkins.
        for local_x in range(CHUNK_SIZE_X):
            world_x = origin_x + local_x
            for local_z in range(CHUNK_SIZE_Z):
                world_z = origin_z + local_z
                surface = self.surface_height(world_x, world_z)
                cactus_height = self.cactus_height(world_x, world_z)
                if cactus_height:
                    for dy in range(1, cactus_height + 1):
                        set_piece(world_x, surface + dy, world_z, CACTUS)
                elif (
                    self.biome_at(world_x, world_z)
                    in (Biome.PLAINS, Biome.FOREST, Biome.MEADOW)
                    and surface > SAND_LEVEL
                    and not self.is_village_zone(world_x, world_z, 1)
                    and coordinate_random(self.seed, world_x, world_z, 0xB00) < PUMPKIN_CHANCE
                ):
                    set_piece(world_x, surface + 1, world_z, PUMPKIN, coordinate_hash(self.seed, world_x, world_z, 0xB01) & 3)
            yield

        # Carve level, open-air lava pools after vegetation.  Every chunk writes
        # its own slice of the same complete plan, including floors/rims.  The
        # stone lining closes cave openings and prevents fluid updates from
        # draining a fresh pool or flooding the surrounding terrain.
        lake_plans = self.lava_lake_plans_in_bounds(
            origin_x, origin_x + CHUNK_SIZE_X - 1,
            origin_z, origin_z + CHUNK_SIZE_Z - 1,
        )
        for plan in lake_plans:
            pool, rim = self._lava_lake_columns(plan)
            for dx, dz, depth in pool:
                wx, wz = plan.center_x + dx, plan.center_z + dz
                set_piece(wx, plan.lava_y - 2, wz, STONE)
                set_piece(wx, plan.lava_y - 1, wz, LAVA if depth == 2 else STONE)
                set_piece(wx, plan.lava_y, wz, LAVA)
                for y in range(plan.lava_y + 1, LEGACY_TERRAIN_HEIGHT):
                    clear_piece(wx, y, wz)
            for dx, dz in rim:
                wx, wz = plan.center_x + dx, plan.center_z + dz
                surface = self.surface_height(wx, wz)
                for y in range(plan.lava_y - 2, surface + 1):
                    set_piece(wx, y, wz, STONE)
                for y in range(surface + 1, LEGACY_TERRAIN_HEIGHT):
                    clear_piece(wx, y, wz)
            yield

        # Ruined portals are written last among procedural features so their
        # clearing volume removes trees and keeps the frame/chest accessible.
        portal_plans = self.ruined_portal_plans_in_bounds(
            origin_x, origin_x + CHUNK_SIZE_X - 1,
            origin_z, origin_z + CHUNK_SIZE_Z - 1,
        )
        for plan in portal_plans:
            # Flatten a compact scorched platform and clear five blocks of air.
            for dx in range(-6, 7):
                for dz in range(-5, 6):
                    if dx * dx + dz * dz > 38:
                        continue
                    rx, rz = plan.rotate(dx, dz)
                    wx, wz = plan.center_x + rx, plan.center_z + rz
                    ground = NETHERRACK
                    roll = coordinate_hash(plan.seed, dx, dz, 0xA55) % 17
                    if roll == 0:
                        ground = SOUL_SAND
                    elif roll == 1:
                        ground = NETHER_BRICKS
                    for yy in range(plan.base_y + 1, min(LEGACY_TERRAIN_HEIGHT, plan.base_y + 8)):
                        clear_piece(wx, yy, wz)
                    terrain_y = self.surface_height(wx, wz)
                    for yy in range(max(1, terrain_y + 1), plan.base_y):
                        set_piece(wx, yy, wz, NETHERRACK)
                    set_piece(wx, plan.base_y, wz, ground)
            # Four-wide, five-high obsidian frame.  The starter omits one of
            # Vanilla's four optional corners; other portals omit one seeded
            # frame position, which may require repair when it is structural.
            frame: list[tuple[int, int]] = []
            for fy in range(0, 5):
                frame.extend(((-2, fy), (1, fy)))
            frame.extend(((-1, 0), (0, 0), (-1, 4), (0, 4)))
            missing_index = 9 if plan.starter else int(plan.seed % len(frame))
            for index, (fx, fy) in enumerate(frame):
                if index == missing_index:
                    continue
                rx, rz = plan.rotate(fx, 0)
                set_piece(plan.center_x + rx, plan.base_y + 1 + fy, plan.center_z + rz, OBSIDIAN)
            # Decorative fragments, small lava pocket and guaranteed loot chest.
            for dx, dz, block_id in (
                ((-4), -2, NETHER_BRICKS), ((3), -3, NETHERRACK),
                ((-3), 3, SOUL_SAND), ((5), 0, NETHER_BRICKS),
            ):
                rx, rz = plan.rotate(dx, dz)
                set_piece(plan.center_x + rx, plan.base_y + 1, plan.center_z + rz, block_id)
            lava_dx, lava_dz = plan.rotate(-5, 2)
            set_piece(plan.center_x + lava_dx, plan.base_y + 1, plan.center_z + lava_dz, LAVA)
            chest_x, chest_y, chest_z = plan.chest_position
            set_piece(chest_x, chest_y, chest_z, CHEST, plan.yaw)
            yield

        # Player edits always win over procedural content.
        if modifications:
            for (world_x, y, world_z), (block_id, rotation) in modifications.items():
                local_x = int(world_x) - origin_x
                local_z = int(world_z) - origin_z
                if 0 <= local_x < CHUNK_SIZE_X and 0 <= int(y) < CHUNK_HEIGHT and 0 <= local_z < CHUNK_SIZE_Z:
                    index = local_index(local_x, int(y), local_z)
                    blocks[index] = int(block_id) & 0xFF
                    rotations[index] = int(rotation) & 3
            yield

        return Chunk(cx, cz, blocks=blocks, rotations=rotations)

    def generate_chunk(self, chunk_x: int, chunk_z: int, modifications: EditMapping | None = None) -> Chunk:
        job = self.generate_chunk_job(chunk_x, chunk_z, modifications)
        while True:
            try:
                next(job)
            except StopIteration as finished:
                return finished.value
